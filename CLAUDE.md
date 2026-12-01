# CLAUDE.md

> **Status: Phase 1, Steps 1-8 done** (scaffold, `common/`, infrastructure in Compose, OLTP schema, FK schema check, seeded simulator with S1, Debezium CDC, `lake-sink` to Parquet, idempotent Bronze loader, dbt Silver and Gold with SCD2 and frozen SPC limits, Airflow DAG `smt_pipeline` with an offset-proof baseline freeze, `mart_capability` per recipe window, Streamlit dashboard at http://127.0.0.1:8501, end-to-end check `scripts/smoke_e2e.py`, GitHub Actions CI `.github/workflows/ci.yml`). **Phase 1 is complete. Phase 2 Step 1 is done** (telemetry duplicates 2 % and nulls 1 % injected by the presets, counts in ground truth, `smoke_e2e.py` 9/9 on `smoke` and `full`). Next is Step 2 (late QC + incremental facts), only after the user approves. Everything else is the planned contract. Update the docs when reality differs.

## 1. Project Overview

SMT-Trace (SMT Reflow Production Deviation Investigation Platform) is a local, event-driven data engineering MVP.

- Simulates two PCB reflow lines, `SMT-02` and `SMT-03`, both building product `PCB-X72` with SAC305 solder paste.
- Produces 5 OLTP tables plus oven telemetry, with seeded data faults and 3 deviation scenarios with known root causes.
- Moves data: PostgreSQL → Debezium → Kafka → Parquet on RustFS → PostgreSQL warehouse (Bronze, Silver, Gold).
- Serves SPC charts, baseline-vs-incident evidence, data quality, and an AI summary that may only cite Gold data.

Phases (one at a time, each verified before the next):

| Phase | Content |
|---|---|
| 0 | These docs |
| 1 | End-to-end slice: all services, scenario S1 only, no injected faults, SPC page, light CI |
| 2 | Duplicates, late QC, nulls; scenarios S2 and S3; incremental late handling; data quality page |
| 3 | Incident detection, `mart_incident_evidence`, evidence page, AI report |
| 4 | Backfill command, tuning, README and demo walkthrough |

Phase 2 steps (one per approval):
1. Telemetry duplicates and nulls (done).
2. Late QC (5 %, 2-12 sim-h, `--hold-late` / `--release-late`) and incremental facts (`delete+insert` by the `_loaded_at` watermark), with `completeness_pct`.
3. `mart_data_quality`, the dbt test outcome, and the dashboard data quality tab.
4. S2: a defective paste batch on both lines (`full`).
5. S3: the SMT-02 fan degrades, then a repair (`full`).
6. Threshold tuning, and `smoke_e2e` for S2/S3.

## 2. Tech Stack

| Layer | Choice |
|---|---|
| Runtime | Docker Compose on Windows 11, 16 GB host |
| Language | Python 3.12, dependencies via `uv` |
| Source DB | PostgreSQL 16 (OLTP) |
| CDC | Debezium, `pgoutput`, `REPLICA IDENTITY FULL` |
| Broker | Apache Kafka, KRaft mode (no ZooKeeper) |
| Data lake | RustFS (S3-compatible), Parquet via PyArrow |
| Warehouse | PostgreSQL 16 (DWH), dbt Core |
| Orchestration | Apache Airflow, LocalExecutor |
| Dashboard | Streamlit + Plotly |
| Libraries | `confluent-kafka`, `boto3`, `psycopg` 3 |
| LLM | Template mode, or any OpenAI-compatible endpoint |
| Quality | `pytest`, `ruff`, dbt tests, GitHub Actions |

Do not swap a stack item without asking the user.

## 3. Dev Commands

Shell is PowerShell. There is no `make`. Lines marked "planned" do not work yet.

```powershell
uv sync                                     # install dependencies (dev includes the dashboard group)
uv run python scripts/generate_env.py       # create .env (first time only)
uv run ruff check .                         # lint
uv run --env-file .env pytest               # tests (database tests need the stack)
docker compose up -d --wait                 # start the stack
uv run --env-file .env python scripts/check_rustfs.py   # S3 check
uv run --env-file .env python scripts/check_kafka.py    # host-to-Kafka check
uv run --env-file .env python scripts/check_schema.py   # fails only on FOREIGN KEYs
uv run --env-file .env python scripts/register_connector.py   # Debezium; BEFORE the simulator
docker compose build airflow lake-sink simulator   # after src/, preset or docker/ changes
docker compose run --rm simulator --preset smoke   # 24 sim-hours
docker compose run --rm simulator --preset full    # 5 sim-days
uv run --env-file .env python scripts/check_lake.py   # lake complete after a replay
docker compose exec airflow airflow dags unpause smt_pipeline   # paused at creation; then every 5 min
docker compose exec airflow airflow dags trigger smt_pipeline   # one run now (returns before it ends)
uv run --env-file .env python -m smt_trace.loader     # by hand: lake -> bronze (pause the DAG first)
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build   # by hand: silver + gold + tests
uv run python scripts/build_dbt_docs.py   # dbt-docs.html from dbt/target (copy steps: walkthrough A8); exit 1 on gaps
docker compose build dashboard              # after src/ or dashboard/ changes; then up -d --wait dashboard
start http://127.0.0.1:8501                 # dashboard (starts with the stack; reads gold only)
uv run --env-file .env streamlit run dashboard/app.py --server.address 127.0.0.1 --server.port 8502   # from the host
uv run --env-file .env python scripts/smoke_e2e.py           # end-to-end check of the running stack (8 checks)
uv run --env-file .env python scripts/smoke_e2e.py --reset   # DELETES all local data, replays smoke, runs the DAG, checks
uv run pytest -m "not integration"          # the unit tests CI runs (no stack)
docker compose down -v                      # reset: DELETES all local data
```

CI (`.github/workflows/ci.yml`, every push and PR) runs ruff, the non-integration tests, and `dbt build` on empty Postgres service containers. It then runs `build_dbt_docs.py` and `check_schema.py`. A replay needs empty volumes. Ports, setup and troubleshooting: [runbook](.claude/docs/runbook.md).

## 4. Core Logic Summary

```
simulator ─> OLTP ─ Debezium ─> Kafka <─ simulator (telemetry)
                                  └─> sink ─> Parquet (RustFS)
        Airflow (every 5 min): load Bronze ─> dbt build Silver, Gold
                                  Gold ─> Streamlit ─> report (template | LLM)
```

- **Keys.** Every OLTP table has `id UUID PRIMARY KEY` (deterministic from the seed) and a readable code (`board_code`, `recipe_code`, `batch_code`, ...). Join on ids; display codes.
- **Two clocks.** Business columns hold simulated time. Audit columns (`create_date`, `update_date`) and `_loaded_at` hold wall-clock time. Business logic uses simulated time only.
- **Time zones.** MES and QC store naive UTC+8 (`*_local`). Telemetry and other business times are UTC (`*_utc`). Silver converts to UTC.
- **Soft delete.** `is_delete` flags rows. Silver exposes `is_deleted` and excludes those rows from current state and facts.
- **Bronze** is raw JSONB, loaded with `COPY`, made idempotent by a file manifest.
- **SCD2** (`dim_recipe`, `dim_material_batch`) is built from Silver CDC history with `lead()`. No `dbt snapshot`.
- **Facts** join the dimension version valid at the board's reflow time.
- **SPC** is one point per board (I-MR). Limits are frozen from a baseline window and stay in force across recipe changes.
- **Evidence** is long format with a stable `evidence_id`. The AI report cites those ids and is validated.

## 5. Key Constraints

Mandatory. Ask the user before breaking any of them.

1. **No `FOREIGN KEY` constraints** in OLTP or DWH. Enforce referential integrity in Python and dbt tests. `PRIMARY KEY`, `NOT NULL`, `DEFAULT` and `UNIQUE` are allowed where appropriate.
2. **OLTP table convention:** `id UUID PRIMARY KEY`, a unique business code, and 5 audit columns: `create_date TIMESTAMPTZ NOT NULL DEFAULT now()`, `create_by TEXT`, `update_date TIMESTAMPTZ`, `update_by TEXT`, `is_delete BOOLEAN DEFAULT false`.
3. **The repository layer** sets `create_by` on insert and `update_date`, `update_by` on update. Never issue a hard `DELETE` on OLTP tables.
4. **DWH tables** use warehouse metadata columns (`_loaded_at`, `_source_lsn`, ...), not copies of the audit columns.
5. **Simple code.** No speculative abstractions, layers or config options.
6. **`UnitOfWork` + `ResultObject(success, data, message, error)`** for Python DB and service code. dbt SQL and Airflow DAGs stay idiomatic. A DAG task must raise when `success` is false.
7. **Determinism:** same seed and preset give the same ids, codes and business values.
8. **Ground truth** (`scenarios/ground_truth.yaml`) never enters a database, the dashboard or an LLM prompt.
9. **Resources:** the stack stays within 8-10 GB RAM; every service has a limit. Repo and Docker data live on `E:`.
10. **Pin versions** of images and packages. **Secrets** go in `.env`, never committed.
11. **Honest standards claims:** spec limits are illustrative, not values mandated by IPC-7530.
12. After completing any coding task, briefly explain what was built, how the files and data flow connect, and why key design choices were made in Vietnamese.
## 6. Additional Documentation

| File | Read it when |
|---|---|
| [.claude/docs/architecture.md](.claude/docs/architecture.md) | Adding or changing a service, topic, file layout, DAG or memory limit. |
| [.claude/docs/data-model.md](.claude/docs/data-model.md) | Touching any table, dbt model, key, timestamp, dedup rule or SCD2 logic. |
| [.claude/docs/simulator-and-scenarios.md](.claude/docs/simulator-and-scenarios.md) | Working on data generation, ids, presets, injected faults or scenarios S1-S3. |
| [.claude/docs/spc-and-evidence.md](.claude/docs/spc-and-evidence.md) | Working on metrics, control limits, incidents, the evidence mart, dashboard or AI report. |
| [.claude/docs/coding-conventions.md](.claude/docs/coding-conventions.md) | Before writing any Python, SQL, DAG or test. |
| [.claude/docs/runbook.md](.claude/docs/runbook.md) | Setting up the machine, running the stack or debugging a failure. |
| [.claude/docs/walkthrough.md](.claude/docs/walkthrough.md) | Showing the user how to trace data through every layer by hand (Vietnamese). |
