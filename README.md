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

**What this project demonstrates**
- Change data capture end to end: PostgreSQL → Debezium → Kafka → Parquet lake → Bronze/Silver/Gold warehouse.
- Warehouse modelling with dbt: SCD2 built from CDC history, incremental facts that absorb late data, 269 data tests.
- Manufacturing analytics: I-MR charts with limits frozen from a baseline, Western Electric rules, Cp/Cpk, a QC p-chart.
- Incident detection from data alone, with evidence on the affected and the control line, and a report whose every
  claim is checked against that evidence.
- Engineering hygiene: deterministic seeded data, idempotent loads and backfill, CI, memory-limited Docker stack.

[Power BI walkthrough](#visual-walkthrough-power-bi-desktop) · [Quickstart](#quickstart-windows-11-powershell) ·
[Guardrails](#guardrails) · [Verification](#verification)

## Architecture

Data moves left to right through five stages. Each stage is one or two tools:

<table>
  <tr>
    <th>① Generate</th><th></th><th>② Capture</th><th></th><th>③ Land</th><th></th><th>④ Transform</th><th></th><th>⑤ Serve</th>
  </tr>
  <tr align="center">
    <td>
      <img src="https://cdn.simpleicons.org/python" height="36" alt="Python"><br><b>Simulator</b><br><sub>Python 3.12</sub><br><br>
      <img src="https://cdn.simpleicons.org/postgresql" height="36" alt="PostgreSQL"><br><b>OLTP</b><br><sub>PostgreSQL 16</sub>
    </td>
    <td>➜</td>
    <td>
      <img src="https://debezium.io/assets/images/color_black_debezium_type_600px.svg" height="22" alt="Debezium"><br><b>CDC</b><br><sub>Debezium 3.7</sub><br><br>
      <img src="https://cdn.simpleicons.org/apachekafka" height="36" alt="Apache Kafka"><br><b>Broker</b><br><sub>Kafka 4.3, KRaft</sub>
    </td>
    <td>➜</td>
    <td>
      <img src="https://cdn.simpleicons.org/rust" height="36" alt="RustFS"><br><b>Data lake</b><br><sub>RustFS (S3 API)</sub><br><br>
      <img src="https://cdn.simpleicons.org/apacheparquet" height="36" alt="Apache Parquet"><br><b>Files</b><br><sub>Parquet, hourly</sub>
    </td>
    <td>➜</td>
    <td>
      <img src="https://cdn.simpleicons.org/apacheairflow" height="36" alt="Apache Airflow"><br><b>Orchestration</b><br><sub>Airflow 3.3, every 5 min</sub><br><br>
      <img src="https://docs.getdbt.com/img/dbt-logo.svg" height="28" alt="dbt"><br><b>Warehouse models</b><br><sub>dbt Core on PostgreSQL 16</sub>
    </td>
    <td>➜</td>
    <td>
      <img src="https://raw.githubusercontent.com/microsoft/PowerBI-Icons/main/SVG/Power-BI.svg" height="36" alt="Power BI"><br><b>Primary BI</b><br><sub>Power BI Desktop</sub><br><br>
      <img src="https://cdn.simpleicons.org/streamlit" height="36" alt="Streamlit"><br><b>Optional dev UI</b><br><sub>Streamlit, grounded report</sub>
    </td>
  </tr>
  <tr>
    <td colspan="9" align="center">
      <img src="https://cdn.simpleicons.org/docker" height="20" alt="Docker"> Everything runs in Docker Compose, memory-limited ·
      <img src="https://cdn.simpleicons.org/githubactions" height="20" alt="GitHub Actions"> CI on GitHub Actions ·
      <img src="https://cdn.simpleicons.org/uv" height="20" alt="uv"> Python dependencies via uv
    </td>
  </tr>
</table>

**How one record travels**
1. **Generate.** The simulator writes boards, recipes, paste batches, maintenance and QC results into the OLTP
   database (INSERT / UPDATE only, never DELETE). It streams oven telemetry straight to Kafka.
2. **Capture.** Debezium reads the PostgreSQL write-ahead log (logical replication) and publishes every row change
   to a Kafka topic, with its before and after image.
3. **Land.** `lake-sink` consumes the topics and writes Parquet files to RustFS, partitioned by hour. This is the raw
   history that can be replayed or backfilled.
4. **Transform.** Every 5 minutes, Airflow copies new lake files into **Bronze** (raw JSON). dbt then builds
   **Silver** (typed, deduplicated, UTC) and **Gold** (SCD2 dimensions, facts, SPC limits, incidents, evidence), and
   runs the tests.
5. **Serve.** Power BI imports the flat `gold.bi_*` tables. The optional Streamlit app shows the evidence and a report
   that may cite only Gold rows.

The same flow, with the components inside each stage:

```mermaid
flowchart LR
    subgraph S1 ["① Generate"]
        SIM["🏭 Simulator<br/>seeded, 2 lines, 3 scenarios"]
        OLTP[("🐘 PostgreSQL 16 OLTP<br/>5 tables, no FKs")]
    end

    subgraph S2 ["② Capture"]
        DBZ["🔄 Debezium 3.7<br/>CDC, pgoutput"]
        KAFKA{{"📨 Kafka 4.3<br/>KRaft topics"}}
    end

    subgraph S3 ["③ Land"]
        SINK["📥 lake-sink<br/>at-least-once"]
        LAKE[("🪣 RustFS S3<br/>Parquet, hourly partitions")]
    end

    subgraph S4 ["④ Transform: Airflow DAG smt_pipeline, every 5 min"]
        LOAD["⏱️ load_bronze<br/>idempotent COPY"]
        BRZ["🥉 bronze<br/>raw JSONB"]
        SLV["🥈 silver<br/>typed, deduped, UTC"]
        GLD["🥇 gold<br/>SCD2, facts, SPC, incidents"]
        AUD["🧪 audit<br/>dbt test runs"]
    end

    subgraph S5 ["⑤ Serve"]
        PBI["📊 Power BI Desktop<br/>Import gold.bi_*"]
        ST["🖥️ Streamlit dev-ui<br/>evidence + grounded report"]
    end

    SIM -->|INSERT / UPDATE| OLTP
    OLTP -->|logical replication| DBZ --> KAFKA
    SIM -->|oven telemetry| KAFKA
    KAFKA --> SINK --> LAKE
    LAKE --> LOAD --> BRZ
    BRZ -->|dbt build| SLV -->|dbt build| GLD
    GLD -.->|on-run-end hook| AUD
    GLD --> PBI
    GLD --> ST

    classDef gen fill:#EFF6FF,stroke:#2563EB,color:#0F172A
    classDef cap fill:#FFF7ED,stroke:#EA580C,color:#0F172A
    classDef land fill:#F5F3FF,stroke:#7C3AED,color:#0F172A
    classDef xform fill:#F0FDFA,stroke:#0D9488,color:#0F172A
    classDef serve fill:#FEFCE8,stroke:#CA8A04,color:#0F172A
    class SIM,OLTP gen
    class DBZ,KAFKA cap
    class SINK,LAKE land
    class LOAD,BRZ,SLV,GLD,AUD xform
    class PBI,ST serve
```

Every claim in the report must cite a Gold evidence row, and a validator checks it before it is shown.

<!-- TODO demo video: see docs/demo-video-script.md
[![Demo video](docs/images/demo-thumbnail.png)](PASTE_VIDEO_URL_HERE)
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

## Visual walkthrough (Power BI Desktop)

The primary BI layer is a 4-page Power BI report (`bi/smt-trace.pbip`) that imports the flat `gold.bi_*` tables.
Each page has a left rail for navigation and filters, a KPI strip, and a grid of charts and tables. The screenshots
below come from the `full` preset (5 simulated days).

These captures were taken with the slicers on **All**, so charts that mix metrics average across them. To read
real units, pick one metric on pages 1 and 3 and one incident on page 4, as the
[build guide](bi/build-guide.md) explains. Every page states observations, not verdicts.

### 1. SPC Monitoring: is the reflow process stable?

![Power BI page 1, SPC Monitoring: I-MR charts per line with frozen control limits and signal points](image/Screenshot%202026-12-07%20101048.png)

- One point per board: 28,800 SPC points (card: 29K), 1,466 rule-1 points, 8.98 % of points with a signal.
- **S1:** `SMT-03` steps above its upper control limit around h30-38, then returns. `SMT-02` stays flat in that window.
- **S3:** `SMT-02` drifts down slowly from about h80 until about h110, and its moving range widens.
- Control limits (dashed) are frozen from the baseline window. Spec limits (dotted) are illustrative SAC305 values.

### 2. Root Cause & Batches: what changed at the same time as the defects?

![Power BI page 2, Root Cause & Batches: hourly defect rate, fan speed, signal rate, maintenance and batch tables](image/Screenshot%202026-12-07%20101056.png)

- **S2:** paste batch `SP-0008` shows 23 fails out of 240 boards inspected on `SMT-02` (9.58 %, 21 paste defects).
  It is flagged in the hourly table at h57, where `has_quarantined_batch` is `True`. The card counts 2 quarantined
  line-batch rows.
- **S3:** the `SMT-02` mean fan speed falls from about 2,400 rpm to below 2,000 rpm, then returns after the repair.
  The `SMT-03` fan stays flat.
- The peak-temperature signal rate is near 100 % on `SMT-03` around h30-38 (S1) and on `SMT-02` around h85-110 (S3).
- Overall defect rate 1.88 % and QC completeness 100 % (late QC records have arrived). Both are summed counts,
  never averages of hourly percentages.

### 3. Process Capability: does the process meet its spec?

![Power BI page 3, Process Capability: Cpk by recipe window and line with 1.00 and 1.33 reference lines](image/Screenshot%202026-12-07%20101126.png)

- Cpk per line, metric and recipe window (W1-W3), with reference lines at 1.00 and 1.33.
- One window falls below 1.00: `SMT-03` in the S1 recipe window, with Cpk −0.690 (its mean is outside the spec).
- S3 does not show here: it stays inside one recipe window, and Cpk uses within-window short-term sigma. Pages 1
  and 2 show that drift.
- The 1.00 / 1.33 targets and the spec limits are illustrative, not values mandated by IPC-7530.

### 4. Incident Evidence & Data Quality: what evidence surrounds each incident, and can the data be trusted?

![Power BI page 4, Incident Evidence and Data Quality: incident KPIs, metric and factor evidence, data quality checks](image/Screenshot%202026-12-07%20101136.png)

- Four incidents, detected from Gold data alone. The factor table lists each factor with its minutes to onset:
  paste batches, the recipe change to `v2 · 252 °C`, and maintenance events.
- 9 factor rows start before the onset or up to 30 minutes after it. A factor that starts later cannot be where the
  incident began. A factor also present on the control line (which had no incident) is weak evidence.
- The data quality table is system-level: duplicates, freshness, null suppliers and unreliable boards per source.
  It is not filtered by line or incident. The latest recorded dbt run passed with 0 failed tests.
- The ranked, citation-checked incident report is **not** in Power BI. It lives in the optional Streamlit
  `dev-ui` profile.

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

Or open the generated Power BI project directly:
1. Let the DAG finish one green run.
2. Open `bi/smt-trace.pbip` and click Home → Refresh.
3. Enter the same credentials when asked.
4. Pick one metric (pages 1 and 3) and one incident (page 4).

Model, pages and refresh rules: [bi/README.md](bi/README.md). Step-by-step tutorial (Vietnamese): [bi/build-guide.md](bi/build-guide.md).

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

## Guardrails

- **Ground truth stays out of the product.** The scenario answers in `scenarios/ground_truth.yaml` are read only by
  tests and `smoke_e2e.py`. They never enter a database, Power BI, the dashboard or an LLM prompt. Incidents are
  found from Gold data alone.
- **Observations, not verdicts.** Power BI pages and evidence rows describe what changed and when. They do not name
  a cause.
- **AI reporting.** The ranked incident report is built in Python (deterministic template, or an optional
  OpenAI-compatible LLM) and shown only in the optional Streamlit `dev-ui` profile. A validator checks every cited
  evidence id, number and time before anything is shown, and LLM output that fails is dropped.
- **Honest standards.** Spec limits and Cpk targets are illustrative SAC305 values. They are not mandated by IPC-7530.
- **Data integrity.** No foreign keys: integrity is enforced in Python and dbt tests. Soft deletes only. The simulator
  is deterministic for a given seed.
- **Operations.** Image and package versions are pinned, every service has a memory limit, and secrets stay in
  `.env`, which is never committed.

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
docs/                demo-walkthrough.md, demo-video-script.md
image/               Power BI screenshots used in this README
docker-compose.yml   all services, pinned images, memory limits (dashboard in profile dev-ui)
docker/              Dockerfiles and init scripts
src/smt_trace/       common/ (UnitOfWork, ResultObject, config), simulator/, sink/, loader/ (Bronze),
                     backfill.py, services/gold.py, report/ (template, validator, LLM)
dbt/                 Silver and Gold models, seeds, macros, data and unit tests
airflow/dags/        smt_pipeline
dashboard/           optional Streamlit dev UI
bi/                  Power BI project smt-trace.pbip (TMDL model, PBIR report), measures, guides
scenarios/           smoke.yaml, full.yaml, ground_truth.yaml
scripts/             smoke_e2e.py, check_*.py, register_connector.py, build_dbt_docs.py
tests/               pytest unit and integration tests
```
