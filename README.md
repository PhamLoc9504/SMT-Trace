# SMT-Trace

**SMT reflow deviation investigation platform**: a local, event-driven data engineering MVP that
traces a PCB quality deviation back to its root cause, and keeps the plausible-looking confounders
apart from it.

Two simulated SMT lines (`SMT-02`, `SMT-03`) build the same board (`PCB-X72`, SAC305 paste). Over a
simulated week, three things go wrong, and each one comes with a believable distractor:

- a **recipe change** raises the peak setpoint on one line;
- a **solder paste batch** with a latent defect runs on both lines;
- an **oven blower wears** slowly until a repair.

The platform captures every source change with CDC and lands it in a lake. It builds a
Bronze/Silver/Gold warehouse with SCD2 and frozen SPC limits, detects the incidents from the data
alone, and assembles baseline-versus-incident evidence on the affected and the control line. A
report has to cite that evidence for every claim it makes.

## Architecture

```mermaid
flowchart LR
    SIM["Simulator<br/>seeded, 2 lines, 3 scenarios"]
    OLTP[("PostgreSQL 16<br/>OLTP, 5 tables, no FKs")]
    DBZ["Debezium 3.7<br/>CDC, pgoutput"]
    KAFKA{{"Kafka 4.3<br/>KRaft"}}
    SINK["lake-sink<br/>Python, at-least-once"]
    LAKE[("RustFS S3<br/>Parquet, hourly partitions")]

    subgraph AF ["Airflow 3.3, DAG smt_pipeline, every 5 min"]
        direction LR
        LOAD["load_bronze<br/>idempotent COPY"] --> DBT["dbt build<br/>Silver, Gold, tests"]
    end

    subgraph DWH ["PostgreSQL 16 DWH"]
        direction LR
        BRZ["bronze<br/>raw JSONB"] --> SLV["silver<br/>typed, deduped, UTC"] --> GLD["gold<br/>SCD2, facts, SPC, incidents"]
        AUD["audit<br/>dbt test runs"]
    end

    PBI["Power BI Desktop<br/>Import gold.bi_*"]
    ST["Streamlit dev-ui<br/>evidence + grounded report"]

    SIM -->|INSERT / UPDATE| OLTP
    OLTP -->|logical replication| DBZ --> KAFKA
    SIM -->|oven telemetry| KAFKA
    KAFKA --> SINK --> LAKE
    LAKE --> LOAD
    LOAD --> BRZ
    DBT --> SLV
    DBT --> GLD
    DBT --> AUD
    GLD --> PBI
    GLD --> ST
```

Every claim in the report must cite a Gold evidence row, and a validator checks it before it is shown.

<!-- TODO demo video and screenshots: see docs/demo-video-script.md
[![Demo video](docs/images/demo-thumbnail.png)](PASTE_VIDEO_URL_HERE)
![SPC chart](docs/images/powerbi-spc.png)
![Incident evidence](docs/images/powerbi-incident-evidence.png)
![Data quality](docs/images/powerbi-data-quality.png)
-->

| Layer | Choice |
|---|---|
| Runtime | Docker Compose on Windows 11 (16 GB host), every service memory-limited |
| Language | Python 3.12, `uv`, `psycopg` 3, `confluent-kafka`, `boto3`, PyArrow |
| Source and CDC | PostgreSQL 16.16, Debezium 3.7.1 (Kafka Connect), Kafka 4.3.2 in KRaft mode |
| Lake | RustFS 1.0.6 (S3 API), Parquet with zstd |
| Warehouse | PostgreSQL 16.16, dbt Core 1.12.7 (`dbt-postgres` 1.11.0), no dbt packages |
| Orchestration | Apache Airflow 3.3.2, LocalExecutor, one container |
| BI | Power BI Desktop (primary), Streamlit and Plotly (optional Compose profile `dev-ui`) |
| Quality | `pytest`, `ruff`, dbt data and unit tests, GitHub Actions |

Design choices worth knowing:
- **No foreign keys** anywhere. Integrity lives in Python and in dbt tests.
- **Two clocks.** Simulated business time drives every result; wall-clock load time drives only incremental processing.
- **SCD2 from CDC history**, not snapshots. **SPC limits are frozen** from a baseline window, so a bad recipe cannot become its own "normal".
- **Incremental facts** (`delete+insert` on a `_loaded_at` watermark) absorb late records of any delay. `smoke_e2e` proves they equal a full rebuild.

Details: [architecture](.claude/docs/architecture.md), [data model](.claude/docs/data-model.md), [SPC, incidents and evidence](.claude/docs/spc-and-evidence.md).

## Scenarios and injected faults

The simulator is seeded and deterministic: the same seed gives the same ids, codes and values. The root causes live in `scenarios/ground_truth.yaml`. Only tests and `smoke_e2e.py` read that file. It never enters a database, Power BI, the dashboard or an LLM prompt.

| Scenario | Window (sim h) | True cause | Distractor | How the platform separates them |
|---|---|---|---|---|
| **S1** (both presets) | `full` h30-38 (`smoke` h12-18) | Recipe peak setpoint on SMT-03 raised 245 → 252 °C, then reverted | A new paste batch starts on **both** lines 15 min before | Peak and TAL fire SPC rule 1 on SMT-03 only. The control line ran the same batch and stayed normal, so the batch is ruled out |
| **S2** (`full`) | h54-62 | Paste batch `SP-0008` with a latent defect (more voids, solder balls) on both lines, QUARANTINED at h62 | Preventive maintenance on SMT-02 at h57 | The QC p-chart fires on both lines while thermal SPC stays flat. The batch is shared and QUARANTINED. The maintenance starts +180 min after the onset, on one line only |
| **S3** (`full`) | h78-110 | The SMT-02 oven blower wears (fan −20 %), and a CORRECTIVE repair at h110 restores it | A routine batch rollover on SMT-02 at h88 | Trend rules 2/3 come before rule 1, the fan drops on SMT-02 only, and the signals stop after the repair. The rollover starts +212 min after the onset |

| Injected data fault | Rate | `smoke` | `full` | Handling |
|---|---|---|---|---|
| Duplicate telemetry messages | 2 % | 4,844 | 23,913 | dropped in Silver by event id |
| Null temperature / fan / void / supplier | 1 % | 2,428 / 2,396 / 12 / 0 | 12,075 / 11,841 / 66 / 0 | kept as null, never filled. A board with more than 5 % missing temperatures is excluded from SPC |
| Late QC records (2-12 sim h) | 5 % | 69 | 348 | incremental facts pick them up; `completeness_pct` shows the gap until they arrive |

Results on `full`:
- detection finds exactly 4 incidents, 1 per affected line and scenario, with 0 false positives;
- the citation-checked template report ranks the true cause category first (recipe, material, equipment) and rules out every distractor.

Spec limits (peak 235-250 °C, TAL 45-90 s, ...) are illustrative SAC305 values. They are **not** values mandated by IPC-7530, which is profiling guidance.

## Quickstart (Windows 11, PowerShell)

Prerequisites: Docker Desktop (about 8 GB for Docker), [`uv`](https://docs.astral.sh/uv/), Power BI Desktop. The repository and Docker data belong on a drive with room for the lake (`E:` here).

```powershell
uv sync                                         # Python 3.12 environment (dev includes the dashboard group)
uv run python scripts/generate_env.py           # .env with random local secrets (first time only)

# One command: reset, replay smoke (24 sim-h), run the DAG twice, then the 18 checks.
# WARNING: --reset DELETES all local data (docker compose down -v).
uv run --env-file .env python scripts/smoke_e2e.py --reset                 # PASSED 16/16 (2 skipped)
uv run --env-file .env python scripts/smoke_e2e.py --reset --preset full   # 5 sim-days, PASSED 18/18
```

The same flow by hand:

```powershell
docker compose up -d --wait                                     # headless data platform
uv run --env-file .env python scripts/register_connector.py     # Debezium, before the simulator
docker compose exec airflow airflow dags unpause smt_pipeline   # then every 5 minutes
docker compose run --rm simulator --preset full                 # or --preset smoke
uv run --env-file .env python scripts/check_lake.py             # lake complete
uv run --env-file .env python scripts/smoke_e2e.py --preset full
```

**Power BI Desktop.**
1. Get Data → PostgreSQL database.
2. Server `127.0.0.1:5434`, database `dwh`, Import mode.
3. Credentials: user `dwh` and the password from `.env`.
4. Connect unencrypted.
5. Load `gold.bi_spc_series`, `bi_timeline_hourly`, `bi_batch_qc_summary`, `bi_capability_windows`, `bi_incident_evidence`, `bi_data_quality_summary` and `gold.dim_line`.

Model, pages and refresh rules: [bi/README.md](bi/README.md).

**Optional Streamlit dev UI.** It shows the incident evidence and the citation-checked report. Set `LLM_BASE_URL` and `LLM_MODEL` in `.env` to also ask any OpenAI-compatible LLM; its output is kept only if it validates.

```powershell
docker compose --profile dev-ui up -d --wait dashboard; start http://127.0.0.1:8501
```

**Backfill.** Reload lake files into Bronze idempotently, then let the incremental facts recompute:

```powershell
docker compose exec airflow airflow dags pause smt_pipeline
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14 --dry-run
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14   # add --source telemetry to narrow
docker compose exec airflow airflow dags unpause smt_pipeline
docker compose exec airflow airflow dags trigger smt_pipeline
```

A demo script of about 20 minutes: [docs/demo-walkthrough.md](docs/demo-walkthrough.md). Operations and troubleshooting: [runbook](.claude/docs/runbook.md).

## Verification

| Check | Result (Phase 4) |
|---|---|
| `uv run ruff check .`, `uv run ruff format --check .` | clean |
| `uv run pytest -m "not integration"` (what CI runs) | 168 passed |
| `uv run --env-file .env pytest` (with the running stack, `full`) | 205 passed |
| `dbt build` | 321 nodes pass: 4 seeds, 32 models, 269 data tests, 14 unit tests |
| `scripts/build_dbt_docs.py` | every model, source, seed and column documented |
| `scripts/check_schema.py` | no FOREIGN KEY in `public`, `bronze`, `silver`, `gold`, `audit` |
| `scripts/smoke_e2e.py --reset` | `smoke` 16/16 (2 skipped), `full` 18/18, without the dashboard container |
| Backfill of the S1 window, twice, then one DAG run | Bronze counts, the manifest and the fingerprints of every Gold fact, mart and `bi_*` table identical; incident ids unchanged |

The 18 end-to-end checks cover:
- the pipeline end to end;
- the frozen limits;
- the S1, S2 and S3 stories, the incidents and the grounded report;
- the injected faults, late QC, and incremental facts equal to a full rebuild;
- the data quality mart and the dbt audit;
- the reconciliation of the Power BI tables;
- no FKs, and the Streamlit app.

**Footprint.** The default stack has memory limits totalling 7040 MiB (`postgres-oltp` 384, `postgres-dwh` 1024, `kafka` 1024, `connect` 1024, `rustfs` 512, `airflow` 2560, plus 256 each for the one-shot simulator and `lake-sink`). The optional dashboard adds 256 MiB.

Measured on `full` right after a manual `dbt build` (`docker stats`): about 3.1 GiB in use.

| Service | Memory |
|---|---|
| `airflow` | 1.26 GiB |
| `connect` | 634 MiB |
| `kafka` | 528 MiB |
| `postgres-dwh` | 464 MiB |
| `lake-sink` | 145 MiB |
| `rustfs` | 105 MiB |
| `postgres-oltp` | 46 MiB |
| dashboard, when started | 66 MiB, peak 83 MiB |

Timings on `full`:
- a scheduled DAG run takes 2-5 min;
- a full `dbt build` takes about 4 min;
- the S1-window backfill reloads 42 files in about 7 s.

## Repository layout

```
README.md            this file
CLAUDE.md            project rules and status (for the coding agent)
.claude/docs/        architecture, data model, SPC and evidence, simulator, runbook, walkthrough (Vietnamese)
docs/                demo-walkthrough.md
docker-compose.yml   all services, pinned images, memory limits (dashboard in profile dev-ui)
docker/              Dockerfiles and init scripts
src/smt_trace/       common/ (UnitOfWork, ResultObject, config), simulator/, sink/, loader/ (Bronze),
                     backfill.py, services/gold.py, report/ (template, validator, LLM)
dbt/                 Silver and Gold models, seeds, macros, data and unit tests
airflow/dags/        smt_pipeline
dashboard/           optional Streamlit dev UI
bi/                  Power BI setup; smt-trace.pbix and its PDF export are saved here
scenarios/           smoke.yaml, full.yaml, ground_truth.yaml
scripts/             smoke_e2e.py, check_*.py, register_connector.py, build_dbt_docs.py
tests/               pytest unit and integration tests
```
