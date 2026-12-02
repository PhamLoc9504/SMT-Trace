# CLAUDE.md

> **Status: Phases 1-4 complete.** Phase 1, Steps 1-8 (scaffold, `common/`, infrastructure in Compose, OLTP schema, FK schema check, seeded simulator with S1, Debezium CDC, `lake-sink` to Parquet, idempotent Bronze loader, dbt Silver and Gold with SCD2 and frozen SPC limits, Airflow DAG `smt_pipeline` with an offset-proof baseline freeze, `mart_capability` per recipe window, Streamlit dashboard at http://127.0.0.1:8501 (optional `dev-ui` profile since the Power BI step), end-to-end check `scripts/smoke_e2e.py`, GitHub Actions CI `.github/workflows/ci.yml`). **Phases 1, 2, 3 and 4 are complete.**
> - Step 1: telemetry duplicates 2 % and nulls 1 %.
> - Step 2: late QC 5 % at 2-12 sim-h with `--hold-late` / `--release-late`, incremental `delete+insert` facts by the `_loaded_at` watermark, and `mart_qc_completeness`.
> - Step 3: `mart_data_quality`, the dbt test run audit (`audit.dbt_test_run` via on-run-end hook, view `mart_dbt_test_run`), and the dashboard Data quality tab.
> - Step 4: S2 on `full`: paste batch `SP-0008` with a latent defect on both lines h54-62, `QUARANTINED` at h62, maintenance distractor on `SMT-02`. It is surfaced in the Timeline tab (QC by line and batch, QUARANTINED batch label) and proven by generator and Gold tests.
> - Step 5: S3 on `full`: the `SMT-02` oven fan wears from h78 (latent preset `fan_wear`, -20 % by h110), so the peak drifts down and spreads (WE rules 2-4 before rule 1) and cold-joint defects rise late. An `INSPECTION` alarm at h100 is only reset; a `CORRECTIVE` repair at h110 restores it. The distractor is the SMT-02 batch rollover at h88. Gold gets `fct_board_reflow.mean_fan_rpm`, and the Timeline tab an hourly fan speed row. Proven by generator and Gold tests.
> - Step 6: tuning review (no constant changed; margins are in simulator-and-scenarios.md), and `smoke_e2e` checks `S2 shared paste batch` and `S3 fan drift and repair`. They run on `full` and report SKIP on `smoke`.
>
> - Phase 3 Step 1: `gold.mart_incident`, detected from Gold only. Process trigger: ≥ 3 rule-1 or ≥ 8 rule-2/3 points in 30 min. Quality trigger: a QC p-chart in 2 h bins with a pooled baseline p, 2 bins in a row. Merge gap 120 min, retuned from 60 because S3 split. Vars are in `dbt_project.yml`. Result: 4 incidents on `full`, 1 on `smoke`.
> - Phase 3 Step 2: `gold.mart_incident_evidence` (long format, every line of the product), with metric rows (process, equipment, quality) and factor rows (recipe, material, maintenance) with minutes to onset. Gold services `fetch_incidents`, `fetch_incident_evidence`, `fetch_latest_dbt_run`.
> - Phase 3 Step 3: the dashboard tab "Incident evidence" (tables only).
> - Phase 3 Step 4: `src/smt_trace/report/`. A deterministic template ranks hypotheses and rules out confounders. A validator checks ids, numbers and times. An optional OpenAI-compatible LLM goes through stdlib `urllib` and is used only when its output validates.
>
> - Power BI step: Power BI Desktop (host, Import) is the primary BI layer. It reads 6 flat dbt tables `gold.bi_*` (no UUIDs, timestamps without time zone in UTC; tables, not views, so a dbt run never leaves them missing). Setup is in `bi/README.md`. Streamlit moved to the Compose profile `dev-ui`.
>
> Fault counts are in ground truth. `smoke_e2e.py` passes 16/16 with 2 skipped on `smoke`, and 18/18 on `full`, without the dashboard container. Update the docs when reality differs.
> - Phase 4:
>   - Backfill CLI `python -m smt_trace.backfill`, idempotent: it reloads the lake files of a partition-hour window and sources with `load_file(replace=True)`, then the next DAG run recomputes the facts. Proven twice on `full` with identical Gold fingerprints.
>   - Tuning review: no var changed. The QC trigger has the thinnest margin (1 bin).
>   - Root `README.md` and `docs/demo-walkthrough.md`.
>
> The project is complete. New work starts only on the user's request.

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
| 4 | Backfill command, tuning, README and demo walkthrough (done) |

Phase 2 steps (one per approval):
1. Telemetry duplicates and nulls (done).
2. Late QC (5 %, 2-12 sim-h, `--hold-late` / `--release-late`) and incremental facts (`delete+insert` by the `_loaded_at` watermark), with `completeness_pct` (done).
3. `mart_data_quality`, the dbt test outcome, and the dashboard data quality tab (done).
4. S2: a defective paste batch on both lines (`full`) (done).
5. S3: the SMT-02 fan degrades, then a repair (`full`) (done).
6. Threshold tuning, and `smoke_e2e` for S2/S3 (done).

Phase 3 steps (all built together, as the user decided):
1. Incident detection, `gold.mart_incident`, with the triggers tuned on data (done).
2. Evidence mart, `gold.mart_incident_evidence`, and its Gold services (done).
3. Dashboard tab "Incident evidence" (done).
4. Report: template, validator and optional LLM (`src/smt_trace/report/`), plus 2 `smoke_e2e` checks (done).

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
| BI | Power BI Desktop on the Windows host (Import from `gold.bi_*`, files in `bi/`); Streamlit + Plotly as the optional `dev-ui` profile |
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
docker compose up -d --wait                 # start the stack (headless data platform; no dashboard)
uv run --env-file .env python scripts/check_rustfs.py   # S3 check
uv run --env-file .env python scripts/check_kafka.py    # host-to-Kafka check
uv run --env-file .env python scripts/check_schema.py   # fails only on FOREIGN KEYs
uv run --env-file .env python scripts/register_connector.py   # Debezium; BEFORE the simulator
docker compose build airflow lake-sink simulator   # after src/, preset or docker/ changes
docker compose run --rm simulator --preset smoke   # 24 sim-hours
docker compose run --rm simulator --preset full    # 5 sim-days
docker compose run --rm simulator --preset smoke --hold-late      # without the late QC records...
docker compose run --rm simulator --preset smoke --release-late   # ...then only those (after a DAG run)
uv run --env-file .env python scripts/check_lake.py   # lake complete after a replay
docker compose exec airflow airflow dags unpause smt_pipeline   # paused at creation; then every 5 min
docker compose exec airflow airflow dags trigger smt_pipeline   # one run now (returns before it ends)
uv run --env-file .env python -m smt_trace.loader     # by hand: lake -> bronze (pause the DAG first)
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14 [--source telemetry] [--dry-run]   # reload lake files into bronze (pause the DAG; then unpause + trigger)
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build   # by hand: silver + gold + tests
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build --full-refresh -s fct_board_reflow fct_qc_inspection+   # once on a pre-Step-2 stack, or after a fact column change
uv run python scripts/build_dbt_docs.py   # dbt-docs.html from dbt/target (copy steps: walkthrough A8); exit 1 on gaps
# Power BI Desktop: PostgreSQL 127.0.0.1:5434, database dwh, Import, select gold.bi_* + gold.dim_line (bi/README.md)
docker compose --profile dev-ui build dashboard              # optional Streamlit dev UI: after src/ or dashboard/ changes
docker compose --profile dev-ui up -d --wait dashboard       # start it (not part of the default stack)
start http://127.0.0.1:8501                 # dev UI (reads gold only; tab 5 = incident evidence and the grounded report)
# optional LLM report: set LLM_BASE_URL (OpenAI-compatible, .../v1), LLM_MODEL, LLM_API_KEY in .env, then start the dev UI
uv run --env-file .env streamlit run dashboard/app.py --server.address 127.0.0.1 --server.port 8502   # from the host
uv run --env-file .env python scripts/smoke_e2e.py           # end-to-end check of the running stack (18 checks; S2/S3 SKIP on smoke; dashboard HTTP only if dev-ui runs)
uv run --env-file .env python scripts/smoke_e2e.py --reset   # DELETES all local data, replays smoke (late QC held, then released), runs the DAG twice, checks
uv run pytest -m "not integration"          # the unit tests CI runs (no stack)
docker compose --profile dev-ui down -v     # reset: DELETES all local data (the profile also removes a running dev UI)
```

CI (`.github/workflows/ci.yml`, every push and PR) runs ruff, the non-integration tests, and `dbt build` on empty Postgres service containers. It then runs `build_dbt_docs.py` and `check_schema.py`. A replay needs empty volumes. Ports, setup and troubleshooting: [runbook](.claude/docs/runbook.md).

## 4. Core Logic Summary

```
simulator ─> OLTP ─ Debezium ─> Kafka <─ simulator (telemetry)
                                  └─> sink ─> Parquet (RustFS)
        Airflow (every 5 min): load Bronze ─> dbt build Silver, Gold
                                  Gold ─> gold.bi_* ─> Power BI Desktop (host, Import)
                                  Gold ─> Streamlit dev-ui (optional) ─> report (template | LLM)
```

- **Keys.** Every OLTP table has `id UUID PRIMARY KEY` (deterministic from the seed) and a readable code (`board_code`, `recipe_code`, `batch_code`, ...). Join on ids; display codes.
- **Two clocks.** Business columns hold simulated time. Audit columns (`create_date`, `update_date`) and `_loaded_at` hold wall-clock time. Business logic uses simulated time only.
- **Time zones.** MES and QC store naive UTC+8 (`*_local`). Telemetry and other business times are UTC (`*_utc`). Silver converts to UTC.
- **Soft delete.** `is_delete` flags rows. Silver exposes `is_deleted` and excludes those rows from current state and facts.
- **Bronze** is raw JSONB, loaded with `COPY`, made idempotent by a file manifest.
- **SCD2** (`dim_recipe`, `dim_material_batch`) is built from Silver CDC history with `lead()`. No `dbt snapshot`.
- **Facts** join the dimension version valid at the board's reflow time. They are incremental (`delete+insert`): each run recomputes the rows touched by Silver rows loaded after the `_loaded_at` watermark, so late records of any delay are picked up.
- **SPC** is one point per board (I-MR). Limits are frozen from a baseline window and stay in force across recipe changes.
- **Data quality** per source and check is in `gold.mart_data_quality`. Every `dbt build`/`test` is recorded by an on-run-end hook in `audit.dbt_test_run`, which is read through `gold.mart_dbt_test_run`.
- **Power BI tables** (`gold.bi_*`) flatten Gold for Import: labels joined in, flags as labels and severities, UTC timestamps without time zone, codes only. They are dbt tables rebuilt every run.
- **Incidents** (`gold.mart_incident`) come from Gold only: SPC rule clusters or a QC p-chart. Thresholds are dbt vars `incident_*`.
- **Evidence** (`gold.mart_incident_evidence`) is long format with a stable `evidence_id`. The report (template by default, optional LLM) cites those ids, and every claim is validated before it is shown.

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
| [README.md](README.md), [docs/demo-walkthrough.md](docs/demo-walkthrough.md) | Presenting the project, or running the end-to-end demo. |
| [bi/README.md](bi/README.md) | Connecting Power BI Desktop, the model and the suggested pages. |
| [.claude/docs/walkthrough.md](.claude/docs/walkthrough.md) | Showing the user how to trace data through every layer by hand (Vietnamese). |
