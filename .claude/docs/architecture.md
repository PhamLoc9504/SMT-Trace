# Architecture

Status: infrastructure services, the simulator, Debezium CDC and `lake-sink` run (`docker-compose.yml`), verified on a clean `smoke` replay. The Airflow DAG `smt_pipeline` (Step 7) runs the Bronze loader and `dbt build` every 5 minutes, verified on a `smoke` replay at `--speed 60`. **Power BI Desktop** on the Windows host is the primary BI layer: it imports the flat dbt tables `gold.bi_*` ([bi/README.md](../../bi/README.md)). The Streamlit dashboard (Step 8) is the optional service `dashboard` (Compose profile `dev-ui`) and reads Gold only; Phase 2 Step 3 added its Data quality tab and the dbt test run audit (schema `audit`). Phase 3 added the Incident evidence tab and the grounded report (`src/smt_trace/report/`: template, validator, optional OpenAI-compatible LLM).

## Domain in one minute

- **SMT** (surface-mount technology): components are placed on a PCB covered with solder paste.
- **Reflow oven:** the board rides a conveyor through heated zones. The paste melts and forms joints.
- **Thermal profile:** board temperature over time (preheat, soak, reflow peak, cooling).
- **SAC305:** a lead-free solder alloy that melts at about 217-220 °C.
- **MES** tracks production, **ERP** tracks material batches, **QC** records inspection results.

The product question: when quality or process behavior deviates, what changed, and what can be ruled out?

## Data flow

```
simulator ── INSERT/UPDATE ──> postgres-oltp ── logical replication ──> Debezium (Kafka Connect)
    │                                                                        │
    └────────────── telemetry (JSON) ──────────> Kafka (KRaft) <─────────────┘
                                                      │
                                                 lake-sink ──> RustFS  s3://smt-lake/  (Parquet)
                                                                  │
                             Airflow DAG smt_pipeline: load_bronze ─> run_dbt
                                                                  │
                                            postgres-dwh (bronze, silver, gold)
                                                                  │
                       gold.bi_* (flat tables) ──> Power BI Desktop on the host (Import, 127.0.0.1:5434)
                                                                  │
                         Streamlit, optional profile dev-ui ──> template report or OpenAI-compatible LLM
                                                       (gold.mart_incident_evidence rows only,
                                                        every claim validated before it is shown)
```

## Services

| Service | Role | Image | Limit (MiB) |
|---|---|---|---|
| `postgres-oltp` | 5 source tables (`docker/postgres-oltp/init.sql`), `wal_level=logical` | `postgres:16.16-alpine` | 384 |
| `postgres-dwh` | Warehouse; Airflow metadata in database `airflow` | `postgres:16.16-alpine` | 1024 |
| `kafka` | Single broker, KRaft, heap 512 MiB | `apache/kafka:4.3.2` | 1024 |
| `connect` | Debezium, heap 512 MiB | `quay.io/debezium/connect:3.7.1.Final` | 1024 |
| `rustfs` | S3-compatible storage | `rustfs/rustfs:1.0.6` | 512 |
| `airflow` | One container (`standalone`), LocalExecutor; dbt Core and the project code each in their own venv | `smt-trace/airflow:0.1.0` (`docker/airflow/Dockerfile`, `FROM apache/airflow:3.3.2-python3.12`) | 2560 |
| `simulator` | One-shot replay, Compose profile `tools` (`docker compose run`) | `smt-trace/simulator:0.1.0` (`docker/simulator/Dockerfile`, `python:3.12.12-slim-bookworm`) | 256 |
| `lake-sink` | Kafka → Parquet on RustFS (`src/smt_trace/sink/`) | `smt-trace/lake-sink:0.1.0` (`docker/lake-sink/Dockerfile`) | 256 |
| `dashboard` | Optional (profile `dev-ui`): Streamlit + Plotly (`dashboard/`), reads `gold` through `smt_trace.services.gold` | `smt-trace/dashboard:0.1.0` (`docker/dashboard/Dockerfile`, `python:3.12.12-slim-bookworm`) | 256 |

Infrastructure limits total 6528 MiB; with the simulator and `lake-sink`, 7040 MiB (the default stack). The optional dashboard adds 256 MiB (7296 MiB); it is off by default since the Power BI step, which saves its measured 67-83 MiB idle (about 131 MiB with a browser session). Power BI Desktop runs on the host, outside Docker. Dashboard measured on `smoke` (Step 8): 65 MiB idle, about 131 MiB steady with a browser session open across all three tabs, cgroup peak (`/sys/fs/cgroup/memory.peak`) 144 MiB. The worst case seen was 202 MiB, while a second Python process ran `AppTest` inside the same container next to the server. Measured idle after a `smoke` replay: `lake-sink` 56 MiB, `connect` 590 MiB, `kafka` 460 MiB. Docker had 7.6 GiB when this was set, shared with any other running containers. Do not raise a limit without checking the total.

Every service has a health check, so `docker compose up -d --wait` is meaningful. Host ports bind to `127.0.0.1` only. Host code must connect to `127.0.0.1`, not `localhost`: `localhost` tries IPv6 first and each connection stalls about 10 s. Containers use service names (`kafka:19092`, `rustfs:9000`).

Airflow has no login screen (local use only). The DWH roles and schemas come from `docker/postgres-dwh/init.sh`, which runs only on an empty volume.

RustFS passed `scripts/check_rustfs.py` (create bucket, put, list, get Parquet, delete) with path-style addressing and default `boto3` checksums. Use only plain S3 API calls so the storage stays replaceable.

## Kafka topics

| Topic | Producer | Key |
|---|---|---|
| `smt.public.<table>` (5 topics) | Debezium, `topic.prefix=smt` | `id` |
| `smt.telemetry.reflow` | simulator | `line_code` (keeps per-line order) |

The simulator creates `smt.telemetry.reflow` with 2 partitions if it is missing. With the default partitioner both keys (`SMT-02`, `SMT-03`) hash to partition 1, so partition 0 stays empty. That is harmless; consumers must not assume one line per partition.

## Debezium settings that matter

Connector `smt-oltp`, registered by `scripts/register_connector.py` (config in `src/smt_trace/cdc.py`; `PUT /connectors/smt-oltp/config`, so a rerun is safe). Replication slot and publication are both `smt_oltp` (`publication.autocreate.mode=filtered`). Register it **before** the simulator: `snapshot.mode=initial` on non-empty tables captures only their final state, so the recipe history would be lost. CDC topics are created by Connect with 1 partition. `tombstones.on.delete=false`.

- `plugin.name=pgoutput`, and each source table has `REPLICA IDENTITY FULL`.
- `decimal.handling.mode=double`. The default encodes `NUMERIC` as base64 bytes.
- JSON converter with `schemas.enable=false`.
- `UUID` arrives as a string; `TIMESTAMPTZ` as an ISO 8601 string.
- `TIMESTAMP` without time zone arrives as epoch **microseconds**, computed as if the value were UTC. Decode first, then apply the real time zone (see [data-model.md](data-model.md#time)).
- `source.lsn` is kept; Silver uses it to order and deduplicate changes.
- A stopped connector keeps its replication slot, so OLTP WAL grows until it restarts.

## Lake sink

A small Python consumer, not a Kafka Connect S3 sink. Consumer group `smt-lake-sink`.

- Subscribes by regex to the 6 topics, so it can start before they exist (metadata refresh 10 s, `auto.offset.reset=earliest`).
- One buffer for all sources; flushes at 20,000 rows or 30 s age, and on SIGTERM.
- Files hold the raw messages. Columns: `kafka_topic`, `kafka_partition`, `kafka_offset`, `kafka_timestamp_ms`, `key`, `value` (the JSON as received). zstd compression.
- Object key: `<source>/dt=YYYY-MM-DD/hour=HH/<topic>-<partition>-<first_offset>-<last_offset>.parquet`.
- `dt` and `hour` come from **simulated business time** converted to UTC, never from audit columns:

| Source | Partition column |
|---|---|
| telemetry | `sample_ts_utc` |
| `mes_production` | `reflow_start_local` |
| `qc_inspection` | `received_at_local` |
| `recipe` | `effective_at_utc` |
| `erp_material_batch` | `status_changed_at_utc` |
| `maintenance_log` | `recorded_at_utc` |

- `*_local` columns arrive as epoch micros of plant time; the sink subtracts 8 h (Asia/Singapore, no DST). A delete event (`op='d'`) uses `before`.
- A flush spanning two hours writes two files (one file per topic, partition and hour of a flush).
- Offsets are committed **only after** every upload of a flush succeeds (synchronous commit of `last + 1`). A failed flush exits non-zero; the container restarts and re-reads. On partition revoke the buffer for those partitions is dropped and re-read. Delivery is at-least-once, so duplicates are possible and Silver removes them.
- Health check: the loop touches `/tmp/lake-sink.alive`; Compose requires it to be under a minute old.
- `scripts/check_lake.py` verifies a replay: sink caught up, no missing offsets, file names match contents, CDC ids match OLTP, SMT-03 recipe `v1 → v2 → v3`.

## Orchestration

DAG `smt_pipeline` (`airflow/dags/smt_pipeline.py`, wiring only): `schedule` every 5 minutes, `catchup=False`, `max_active_runs=1`, no retries (the next run is the retry, and a failure stays visible), `execution_timeout` 30 min. Paused at creation; unpause it once (runbook).

1. `load_bronze`: `@task.external_python` in `/home/airflow/smt-venv`. Calls `smt_trace.loader.load_from_env()`, which wraps `load_new_files`: it lists lake objects and loads those missing from the manifest ([data-model.md](data-model.md#bronze-schema-bronze)). It raises when `success` is false; otherwise it returns the counts (XCom).
   - Its log starts with an ERROR-level `ModuleNotFoundError: No module named 'pendulum'`. That is harmless: `external_python` probes the target venv for `pendulum` before running, and the venv deliberately does not have it. The loader output follows it.
2. `run_dbt`: `BashOperator` running `/home/airflow/dbt-venv/bin/dbt build` (seeds, Silver, Gold, data and unit tests). A non-zero exit fails the task. `dbt build` already skips models downstream of a failed test, so a single task is enough.

- **Two venvs in the Airflow image**, so Airflow's own packages are never touched. `smt-venv` is built by `uv sync --frozen --no-dev --no-editable` from `uv.lock`. The code is copied in, not mounted, so rebuild the image after changing `src/` (`docker compose build airflow`). The image build context is the repository root. The container gets the RustFS settings (`S3_ENDPOINT_URL=http://rustfs:9000`, keys) and depends on `rustfs` being healthy.
- **Baseline freeze is race-free.** `spc_limits` freezes only once the gap-free Kafka offset prefix (`silver.int_lake_offset_prefix`) of both MES and telemetry contains a board that started after the baseline end. Lake files can arrive out of order (MES before telemetry, several files per flush), so "one board past h8" is not enough ([spc-and-evidence.md](spc-and-evidence.md#control-limits-individuals-and-moving-range)).
- Scheduling is by wall clock and independent of simulated time. Each run processes whatever is new.
- **No Airflow backfill.** Reprocess with the backfill command (Phase 4): `python -m smt_trace.backfill --from <hour> --to <hour> [--source <s>] [--dry-run]`.
  - It reloads the selected lake files into Bronze, one transaction per file. Each file is replaced exactly, with a new `_loaded_at`.
  - The next DAG run then recomputes the touched facts incrementally.
  - Pause the DAG while it runs (one writer).
  - See the [runbook](runbook.md#backfill).
- `max_active_runs=1` keeps a single writer for the loader and the incremental models (`spc_limits`, and since Phase 2 Step 2 `fct_board_reflow` and `fct_qc_inspection`). The facts' `_loaded_at` watermark is safe because `load_bronze` finishes before `run_dbt` starts ([data-model.md](data-model.md#incremental-and-late-data)).
- dbt runs from its own virtual environment inside the Airflow image to avoid dependency conflicts: `/home/airflow/dbt-venv/bin/dbt` (not on PATH). `dbt-core 1.12.7`, `dbt-postgres 1.11.0`, with every transitive dependency pinned in `docker/airflow/dbt-requirements.txt` (compiled by `uv pip compile` from `dbt-requirements.in`). No dbt packages.
- The project `dbt/` is mounted read-only at `/opt/airflow/dbt`. `DBT_PROJECT_DIR` and `DBT_PROFILES_DIR` point there; artifacts go to `/tmp/dbt/target` and `/tmp/dbt/logs`. `dbt/profiles.yml` reads the `POSTGRES_DWH_*` variables (Compose sets them to `postgres-dwh:5432`).
- Models go to schemas exactly `silver` and `gold` (`generate_schema_name` override); seeds go to `gold`.
- Measured: container peak 1258 MiB during a manual `dbt build` on `smoke` (Step 6); 1.69 GiB during a full DAG run on `smoke` (Step 7, scheduler, API server and task processes included; limit 2560 MiB).
- A manual `dbt build` or loader run while the DAG is active is a second writer (and shares `/tmp/dbt/target`). Pause the DAG first.
- **dbt test outcome per run** (Phase 2 Step 3): project hooks in `dbt/dbt_project.yml` (macros in `dbt/macros/dbt_test_audit.sql`).
  - `on-run-start` creates schema `audit` and table `audit.dbt_test_run` if missing.
  - `on-run-end` inserts one row per `dbt build` / `dbt test`: counts per status, overall status, the failing test names, and `dag_run_id` from `AIRFLOW_CTX_DAG_RUN_ID`, which BashOperator exports.
  - It records DAG runs, runs by hand and CI alike, red ones included. The DAG still turns red on a failing build, as before.
  - Read through the Gold view `mart_dbt_test_run` ([data-model.md](data-model.md#dbt-test-run-audit-auditdbt_test_run-mart_dbt_test_run)).

## Dashboard

- Service `dashboard` is in the Compose profile `dev-ui`: `docker compose up -d` does not start it, `docker compose --profile dev-ui up -d --wait dashboard` does (`restart: unless-stopped` once started). It depends on a healthy `postgres-dwh`, publishes `127.0.0.1:8501`. Health check: `GET /_stcore/health` with Python's `urllib` (the slim image has no curl).
- Streamlit flags (Dockerfile entrypoint): `server.headless`, `server.fileWatcherType=none` (no watcher thread), `browser.gatherUsageStats=false`, `client.toolbarMode=viewer` (no Deploy button). `browser.serverAddress=127.0.0.1` prints the right URL and also skips Streamlit's public-IP lookup, which it otherwise makes in headless mode.
- Dependencies: the uv group `dashboard` (`streamlit`, `plotly`, locked in `uv.lock`). `dev` includes it, so the host `uv sync` installs it. The image runs `uv sync --frozen --no-dev --group dashboard`. Every other image uses `--no-dev`, so streamlit, pandas and plotly never reach Airflow, `lake-sink` or the simulator.
- Data access: every query is a function in `src/smt_trace/services/gold.py`. Each one runs `UnitOfWork`, then `SET TRANSACTION READ ONLY`, then one parameterized query, and returns `ResultObject(data=list[dict])`. The page caches results for 60 s (`st.cache_data`) and does not cache failures. The sidebar has a "Refresh data" button.
- It connects as the DWH owner role (there is no read-only role yet; the read-only transaction is the guard).
- Tabs: SPC charts, Root cause timeline (Step 4 added the "QC by line and batch" table and the QUARANTINED batch label; Step 5 added the hourly oven fan speed row), Capability, **Data quality** (Step 3).
  - The Data quality tab shows a banner with the latest recorded dbt run (green, amber or red, the failing tests, its age and Airflow run id).
  - Below it: 4 metric tiles, the checks table and the freshness table from `mart_data_quality`, and the recent runs.
  - Tables only (`st.dataframe`), no new chart.
  - Measured with the Data quality tab added: 67 MiB after a `smoke` replay, 83 MiB after a `full` replay (limit 256).
- **Incident evidence** (Phase 3), tab 5. Tables only, no chart:
  - an incident selector (`mart_incident`) and the dbt status warning;
  - QC completeness per line;
  - the evidence per category (affected and control lines side by side) and the factor table with minutes to onset;
  - the report section.
- **Report** (`src/smt_trace/report/`, pure Python, no new dependency):
  - `template.py` builds the claims, and `validator.py` checks their grounding.
  - `llm.py` posts the incident's Gold evidence rows with stdlib `urllib` to `{LLM_BASE_URL}/chat/completions`. The timeout is 60 s, and the call happens only on a button press.
  - LLM output is shown only when it parses and validates. Otherwise the page shows the template report and the reason.
- **LLM environment.** Compose passes `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY` to the dashboard (`${LLM_*:-}`, blank by default = template mode only). From inside the container, a server on the host is `http://host.docker.internal:<port>/v1`. Ground truth is never sent.

## Repository layout

```
CLAUDE.md
.claude/docs/
docker-compose.yml   .env.example
docker/              Dockerfiles, init SQL, connector config
src/smt_trace/
  common/            config, UnitOfWork, ResultObject
  cdc.py             Debezium connector config and registration
  simulator/         sink/   loader/ (Bronze)
  backfill.py        idempotent reload of chosen lake files into Bronze (CLI)
  services/gold.py   read-only Gold queries for the dashboard (ResultObject, list of dicts)
  report/            template.py (claims), validator.py (grounding), llm.py (optional, urllib)
dbt/                 models/silver, models/gold, seeds, tests
dbt/macros/dbt_test_audit.sql   on-run-start/end hooks: audit.dbt_test_run
airflow/dags/
dashboard/           app.py (Streamlit pages, no SQL), charts.py (Plotly figures); optional dev UI
bi/                  README.md (Power BI connection, model, pages); smt-trace.pbix and .pdf saved here
README.md            project overview, quickstart, verification (portfolio entry point)
docs/                demo-walkthrough.md (end-to-end demo script, English with Vietnamese notes)
scenarios/           smoke.yaml, full.yaml, ground_truth.yaml
tests/
scripts/             smoke_e2e.py (end-to-end check, --reset replay), check_*.py, build_dbt_docs.py
.github/workflows/   ci.yml (ruff, unit tests, dbt build on empty Postgres, docs and FK gates)
```

## Decisions and reasons

| Decision | Reason |
|---|---|
| Python sink instead of S3 sink connector | Less memory, no schema registry or plugin to manage |
| Manifest-driven micro-batches instead of data-interval runs | Simulated time is accelerated, so wall-clock intervals do not match data time |
| SCD2 from CDC history instead of `dbt snapshot` | A snapshot sees only the state at run time and would lose versions changed between runs |
| Airflow metadata on `postgres-dwh` | Saves one PostgreSQL container |
| Incident triggers tuned on data (rule 1 or rules 2-3 clusters, 2 h QC bins, pooled baseline p) | The proposed "3 flagged points in 30 min" with rules 1-4 fires all week, and hourly QC bins give a false positive ([spc-and-evidence.md](spc-and-evidence.md#incident-detection-phase-3)) |
| Power BI Desktop as the primary BI layer, Streamlit as profile `dev-ui` | Asked for by the user. The default stack is a headless data platform, and the Python tests and the AppTest still guard Gold and the Streamlit code |
| `gold.bi_*` as dbt tables, not views | dbt-postgres drops dependent views with `CASCADE` whenever it swaps a rebuilt parent table, so a view would be missing during a run, and after a failed test until the next green run. A table is swapped atomically and keeps its last good copy |
| LLM through stdlib `urllib`, no SDK | Any OpenAI-compatible server works, nothing new to pin, and the template stays the default |
