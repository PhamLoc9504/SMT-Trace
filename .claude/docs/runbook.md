# Runbook

Status: setup, stack start, the checks below, the simulator, CDC, the lake sink, the Bronze loader, dbt, the Airflow DAG, the optional Streamlit dev UI (profile `dev-ui`, including the Incident evidence tab and report), the Power BI tables `gold.bi_*`, `smoke_e2e.py` and the CI steps are verified (Phases 1-3 and the Power BI step complete). Commands marked **planned** do not work yet.

## Machine facts (checked 2026-11-27)

Windows 11, 15.7 GB RAM, 16 logical CPUs, Docker 29.9.2, Compose 5.6.1, Python 3.12.0, `uv` 0.13.10, git. No `make`. Docker has 7.6 GiB of memory; its disk image is on `E:`.

## One-time setup

1. Docker Desktop → Settings → Resources → Advanced → disk image location on `E:`.
2. Install `uv`: `winget install --id astral-sh.uv -e`, then open a new shell.
3. Install dependencies and create local secrets:
   ```powershell
   uv sync
   uv run python scripts/generate_env.py
   ```
4. Optional, only if containers run out of memory: raise the WSL limit in `%UserProfile%\.wslconfig`, then `wsl --shutdown` (stops every WSL distribution) and restart Docker Desktop.
   ```ini
   [wsl2]
   memory=10GB
   ```

`generate_env.py` will not replace an existing `.env` without `--force`. New passwords do not apply to initialized volumes, so reset the volumes after forcing.

## Run

```powershell
docker compose up -d --wait
docker compose ps
```

`lake-sink` starts with the stack. Register the Debezium connector **before** the simulator (a rerun is safe; it creates or updates and waits for `RUNNING`):

```powershell
uv run --env-file .env python scripts/register_connector.py
```

Order for a clean replay: `--profile dev-ui down -v` → `build airflow lake-sink simulator` → `up -d --wait` → register → unpause the DAG → simulator → `check_lake.py` → wait for a green DAG run after the sink caught up (or trigger one). `scripts/smoke_e2e.py --reset` runs exactly this order, then checks the result ([Smoke e2e](#smoke-e2e-scriptssmoke_e2epy)).

Pipeline (Airflow DAG `smt_pipeline`: `load_bronze` then `run_dbt`, every 5 minutes; paused at creation, so unpause it once per fresh volume):

```powershell
docker compose exec airflow airflow dags unpause smt_pipeline
docker compose exec airflow airflow dags trigger smt_pipeline      # one run now
docker compose exec airflow airflow dags list-runs smt_pipeline    # state of recent runs
docker compose exec airflow airflow dags list-import-errors        # must say "No data found"
```

`trigger` returns before the run finishes. Check the run state (UI or `list-runs`) before judging results. Task logs: UI → DAG → run → task → Logs.

Bronze loader by hand (safe to rerun, loads only files missing from `bronze.load_manifest`; pause the DAG first so there is one writer):

```powershell
uv run --env-file .env python -m smt_trace.loader
```

Simulator (a one-shot container in the `tools` profile, so `up` does not start it):

```powershell
docker compose build simulator                     # after code or preset changes
docker compose run --rm simulator --preset smoke   # about 10 s at speed max
docker compose run --rm simulator --preset full
docker compose run --rm simulator --preset smoke --speed 60   # 1 sim-hour per wall minute
docker compose run --rm simulator --preset smoke --hold-late     # everything except the late QC records
docker compose run --rm simulator --preset smoke --release-late  # later: only the held late QC records
```

It refuses to start when any OLTP table already has rows; reset first. From the host instead: `uv run --env-file .env python -m smt_trace.simulator --preset smoke`.

**Late QC (Phase 2 Step 2).** Without a flag the late records (5 %, `late_qc_pct`) are written when they reach the system, 2-12 simulated hours after the inspection. At `--speed max` that is seconds later, before the first DAG run, so the gap is invisible. Instead:
1. `--hold-late` replays everything except them (stats: `late_qc_held`);
2. run the DAG: `gold.mart_qc_completeness` shows hours below 100 %;
3. `--release-late` writes only them, at maximum speed, without telemetry (stats: `late_qc_written`). It refuses when OLTP has no boards or when any of them is already there;
4. run the DAG again: the incremental facts pick them up and every hour is back to 100 %.

## Verify

```powershell
uv run --env-file .env python scripts/smoke_e2e.py   # end-to-end: S1-S3, faults, late QC, data quality, incidents, report in 17 checks
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select incident_id, window_start_utc, window_end_utc, triggers, signal_metrics, status from gold.mart_incident order by 2"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select finished_at, dag_run_id, status, tests_total, tests_fail, failed_tests from gold.mart_dbt_test_run order by finished_at desc limit 5"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select source, check_name, observed_n, total_n, pct from gold.mart_data_quality order by 1, 2"
uv run ruff check .
uv run --env-file .env pytest                        # includes database tests
uv run --env-file .env python scripts/check_rustfs.py
uv run --env-file .env python scripts/check_kafka.py
uv run --env-file .env python scripts/check_schema.py
uv run --env-file .env python scripts/check_lake.py  # after a replay; waits up to 180 s for the sink
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select source, count(*), sum(row_count) from bronze.load_manifest group by 1"
docker compose exec kafka /opt/kafka/bin/kafka-get-offsets.sh --bootstrap-server localhost:19092 --topic smt.telemetry.reflow
docker stats --no-stream
```

Without `--env-file .env`, database tests are skipped.

### Smoke e2e (`scripts/smoke_e2e.py`)

Read-only by default; 18 checks. The S2 and S3 checks apply to `full` only and report `SKIP` on `smoke`. A skip is not a failure, so smoke ends with `PASSED 16/16 (2 skipped)` and full with `PASSED 18/18`. The default stack has no dashboard container; the checks do not need it. It checks the running stack against the preset (`--preset smoke`, the default, or `full`; the numbers in brackets below are for `smoke`, and `full` has 240 points in its h30-38 window) and against `scenarios/ground_truth.yaml`, which a verification script may read. Nothing is hard-coded except the thresholds below. Takes about 30 s on smoke and about a minute on full (the incremental comparison compiles dbt).

| Check | Passes when |
|---|---|
| pipeline complete | every lake file is in `bronze.load_manifest` (a loader rerun would load 0 files), and `fct_board_reflow` has the preset's board count (1440) |
| spc_limits frozen | 2 lines × 4 metrics, every `baseline_n` = 240 |
| S1 window, affected line | every SMT-03 `peak_temp_c` point in the ground-truth window (h12-18) is recipe v2 and flags rule 1 (180/180) |
| S1 window, control line | SMT-02 has 0 rule-1 points in the same window (0/180) |
| capability (Cpk) | a `mart_capability` window equals the S1 window exactly; SMT-03 Cpk < 0 and SMT-02 Cpk > 1.0 there |
| shared batch ruled out | exactly one batch starts on both lines in the 30 min before the window (`SP-0003` on smoke, `SP-0005` on full), and SMT-02 has 0 % rule 1 with it |
| S2 shared paste batch (`full`) | exactly one batch starts on both lines at h54 (± 5 min) and is last used just before h62 (`SP-0008`); its `dim_material_batch` history is `RELEASED → IN_USE → QUARANTINED`, current and quarantined at h62; on each line its defect % is ≥ 4 and above every other batch (9.58 / 5.83 %), its mean void is ≥ 4 points above every other batch (15.0 / 15.1 %), and paste defects are more than half of its failures; peak SPC in the window is within 1 °C of the frozen center with rule 1 on ≤ 1 % of points; maintenance in the window is on fewer lines than the affected ones (only SMT-02) |
| S3 fan drift and repair (`full`) | SMT-02 hourly fan (`fetch_fan_hourly`): within 1 % of baseline in the first window hour and in the 4 h after h110, ≥ 15 % below it in the last 2 window hours (2400 → 1935 rpm), falling in every 4 h block; SMT-03 within 1 % all window. SPC peak: the first hour with ≥ 30 % rule 2/3 points (h84) is ≥ 3 h before the first with ≥ 30 % rule 1 (h90), and later points average below center; SMT-03 rule 1 ≤ 1 %. QC fail % < 3 in the first quarter (1.7) and after the repair, ≥ 4 in the last quarter (5.8). Maintenance: one `CORRECTIVE` on SMT-02 starting at h110, an `INSPECTION` inside the window, nothing unplanned on SMT-03. Distractor: exactly one batch start on SMT-02 in the window (`SP-0012`, h88), none within 30 min of h110, and the peak was already ≥ 1 °C below center in the hour before it |
| incidents match scenarios | every ground-truth scenario of the preset has exactly one `mart_incident` row on each affected line that overlaps its window, starting within 30 min (S1), 2 h (S2) or 8 h (S3, a gradual drift) of the window start and ending within 1 h of the window end or inside it; no incident on a control line in the window; no incident anywhere else (the baseline included); each incident has evidence rows for every line, with unique `evidence_id`s. Smoke: 1 incident (S1 SMT-03 h12-18); full: 4 (S1 SMT-03 h30-38; S2 SMT-02 h54-62 and SMT-03 h54-58; S3 SMT-02 h84.5-110) |
| incident report grounded | for every matched incident, the template report (`smt_trace.report.template.build_report`) has 0 validator problems, its leading hypothesis has the scenario's `true_cause_category` (S1 recipe, S2 material, S3 equipment) and its `distractor_category` is among the ruled-out factors (S1 material, S2 maintenance, S3 material) |
| injected faults handled | Silver telemetry = boards × 165 samples. Distinct Bronze `(_kafka_partition, _kafka_offset)` minus Silver samples = `injected_faults.<preset>.duplicate_telemetry`. Null counts (`board_temp_c`, `fan_rpm`, `void_pct`, `supplier`) equal ground truth, so nulls are kept, never filled |
| late QC and completeness | `fct_qc_inspection` has one inspection per board (1440); `is_late` rows = `injected_faults.<preset>.late_qc` (69; 348 on full), all 120-720 min late; `mart_qc_completeness` covers every board and no hour is below 100 % |
| incremental = full rebuild | `dbt compile --full-refresh` of `fct_board_reflow` and `fct_qc_inspection` (own target path `/tmp/dbt/e2e-compare`), then `EXCEPT ALL` both ways against the tables in a read-only transaction: 0 rows differ |
| data quality mart | `gold.mart_data_quality` equals ground truth. `duplicate_rows` = injected telemetry duplicates (4844) + sink redeliveries (Bronze rows − distinct offsets, per source; CDC sources expect only redeliveries). Null counts, `late_records` (69) and completeness (1440/1440) match. All 6 sources have both freshness timestamps |
| dbt test results recorded | in `gold.mart_dbt_test_run`, the newest `build` and the newest run with a `dag_run_id` both have status `pass`, `tests_total` > 0, and pass + warn + fail + error + skipped = total |
| Power BI tables (gold.bi_*) | the 6 `bi_*` tables exist; none has a `uuid` or `timestamp with time zone` column; rows reconcile: `bi_spc_series` = `spc_points` (5760; 28800 on full), Σ boards of `bi_timeline_hourly` and of `bi_batch_qc_summary` = the board total, Σ inspected = `mart_qc_completeness`, `bi_capability_windows` = `mart_capability`, `bi_incident_evidence` = `mart_incident_evidence`, `bi_data_quality_summary` = `mart_data_quality` (19) |
| no foreign keys | OLTP and DWH |
| dashboard | `AppTest` on the host renders 5 tabs without an error (no container needed). Only when the optional `dashboard` container runs (profile `dev-ui`): `/_stcore/health` is `ok`, `/` returns 200, and the deployed `dashboard/*.py`, `services/gold.py`, `common/config.py` and `report/*.py` match the repo (SHA-256 inside the container); otherwise the detail says the HTTP checks were skipped |

Exit codes: 0 means all pass, 1 means a check failed (the table says why), 2 means a setup error (`.env` not loaded, or a `--reset` step failed).

`--reset` **deletes all local data**, then runs the clean replay order:
1. `--profile dev-ui down -v` (also removes a running dev UI), then build airflow, lake-sink and simulator;
2. `up -d --wait`, then register the connector and unpause the DAG;
3. replay the preset with `--hold-late`, then `check_lake.py`;
4. trigger the run `smoke_e2e__<utc>` and wait until it is `success` (up to 20 min; it may queue behind a scheduled run);
5. assert the held state: `fct_qc_inspection` has boards − `late_qc` rows, none late, and completeness is below 100 % (it prints the percentage);
6. `--release-late`, `check_lake.py`, then the run `smoke_e2e__<utc>_late` (the incremental path);
7. run the checks.

Measured: `smoke` 5.5-6 min in total (4.8-5.5 min reset, hold, two DAG runs and release, then about 30 s of checks), `full` 8.3-11 min (the DAG runs vary with the schedule) (the replay, sink and DAG runs dominate). Results are identical on every rerun of the same code.

## CI (`.github/workflows/ci.yml`)

Runs on every push and pull request: one `ubuntu-24.04` job with two `postgres:16.16-alpine` service containers (OLTP on 5433, DWH on 5434, throwaway password `ci`). There is no Kafka, RustFS, Airflow or simulator; the full pipeline is the job of `smoke_e2e.py`. The actions are pinned by commit SHA (checkout v7.0.1, setup-uv v10.4.0); uv 0.13.10.

1. `uv sync --frozen`, then `ruff check .`, then `pytest -m "not integration"` (every DB or stack test is marked `integration`).
2. Apply `docker/postgres-oltp/init.sql`, then create the Bronze tables with the loader's own `ensure_schema`.
3. dbt in `.dbt-venv` from `docker/airflow/dbt-requirements.txt` (the same pins as the Airflow image). Then `dbt build` on empty Bronze: seeds, models, data tests and all 14 unit tests (Phase 3 added 2 incident unit tests and the incident marts with their tests). The incremental unit tests give `this` as a `format: sql` fixture, because a dict fixture would read its columns from a table that does not exist yet.
4. `dbt docs generate`, then `build_dbt_docs.py`, which exits 1 on any documentation gap. Then `check_schema.py` (no FK in the real OLTP DDL or the dbt-built DWH).

Reproduce the database part locally against a throwaway Postgres (it must not be the stack's DWH):

```powershell
docker run --rm -d --name smt-ci-pg -p 127.0.0.1:55432:5432 --memory 256m -e POSTGRES_USER=dwh -e POSTGRES_PASSWORD=ci -e POSTGRES_DB=dwh postgres:16.16-alpine
docker exec smt-ci-pg psql -U dwh -d dwh -c "create role oltp login password 'ci'" -c "create database oltp owner oltp"
Get-Content docker/postgres-oltp/init.sql -Raw | docker exec -i smt-ci-pg psql -U oltp -d oltp -v ON_ERROR_STOP=1 -q
# dbt from the Airflow image, with its own target and log paths so the DAG's files are untouched:
docker compose exec -e POSTGRES_DWH_HOST=host.docker.internal -e POSTGRES_DWH_PORT=55432 -e POSTGRES_DWH_PASSWORD=ci -e DBT_TARGET_PATH=/tmp/dbt-ci/target -e DBT_LOG_PATH=/tmp/dbt-ci/logs airflow /home/airflow/dbt-venv/bin/dbt build
docker rm -f smt-ci-pg
```

The Bronze tables must exist before `dbt build`. Create them with `ensure_schema`, run with `POSTGRES_DWH_PORT=55432` and `POSTGRES_DWH_PASSWORD=ci`.

## Ports

All bound to `127.0.0.1`. Use that address, not `localhost`.

| Service | Host address |
|---|---|
| Airflow UI | http://127.0.0.1:8080 |
| RustFS API / console | 127.0.0.1:9000 / http://127.0.0.1:9001 |
| OLTP PostgreSQL | 127.0.0.1:5433 |
| DWH PostgreSQL | 127.0.0.1:5434 |
| Kafka | 127.0.0.1:9092 |
| Kafka Connect REST | http://127.0.0.1:8083 |
| Dashboard (optional, profile `dev-ui`) | http://127.0.0.1:8501 |
| Power BI → DWH | `127.0.0.1:5434`, database `dwh` |

## dbt

Runs inside the Airflow container from its own virtual environment; the DAG task `run_dbt` runs `dbt build`. By hand: load Bronze first and pause the DAG (`airflow dags pause smt_pipeline`), because both use `/tmp/dbt/target` and the incremental models (`spc_limits`, `fct_board_reflow`, `fct_qc_inspection`) need a single writer. Rebuild the image after changing `docker/airflow/` or `src/`: `docker compose build airflow`, then `docker compose up -d --wait airflow`. Model and DAG edits need no rebuild (`dbt/` and `airflow/dags/` are mounted).

**Incremental facts (Phase 2 Step 2).** `fct_board_reflow` and `fct_qc_inspection` are `delete+insert` incremental models with `on_schema_change='fail'`. A stack built before Step 2 has them as plain tables without `is_late`, so its first build fails with a schema-change error. Migrate once (DAG paused): `dbt build --full-refresh -s fct_board_reflow fct_qc_inspection+`. The same command rebuilds them after any later column change: Step 5 added `fct_board_reflow.mean_fan_rpm`, so a stack built before Step 5 needs it once (a `--reset` replay does not). A plain `dbt build --full-refresh` would also rebuild the frozen `spc_limits`; select the facts instead.

```powershell
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt debug
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build        # seeds, models, data and unit tests
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build -s gold
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build --full-refresh -s spc_limits+   # re-baseline only
```

**Docs page.** `dbt docs generate`, copy `manifest.json` and `catalog.json` from `/tmp/dbt/target` to `dbt/target/`, then `uv run python scripts/build_dbt_docs.py` writes `dbt-docs.html` (offline, gitignored; template `scripts/dbt_docs_template.html`). It lists every model, source, seed or column without a description and then exits 1 (CI fails on it); keep that list empty. Commands: [walkthrough A8](walkthrough.md#a8-sơ-đồ-lineage-bronze--silver--gold).

Run these from PowerShell. Git Bash rewrites `/home/...` into a Windows path (`exec: "E:/git/Git/home/...": no such file`); there, prefix the command with `MSYS_NO_PATHCONV=1`.

## Backfill

Reload chosen lake files into Bronze, then let the incremental facts recompute. It is idempotent: twice is the same as once.

```powershell
docker compose exec airflow airflow dags pause smt_pipeline        # one writer; let a running DAG run finish
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14 --dry-run
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14
uv run --env-file .env python -m smt_trace.backfill --source telemetry --from 2026-01-06T06 --to 2026-01-06T08
docker compose exec airflow airflow dags unpause smt_pipeline      # a run triggered while paused stays queued
docker compose exec airflow airflow dags trigger smt_pipeline
```

**Selecting files:**
- `--from` and `--to` are lake partition hours, in simulated UTC (`2026-01-06T06` or `2026-01-06`). `--from` is inclusive and `--to` exclusive.
- `--source` is repeatable: `telemetry`, `mes_production`, `qc_inspection`, `recipe`, `erp_material_batch`, `maintenance_log`.
- QC files are partitioned by `received_at`, and the other sources by their business time ([lake sink](architecture.md#lake-sink)).
- Without a filter, the command refuses unless `--all` is given. A full reload of `full` rewrites about 1.2 M Bronze rows.

**What happens:**
- Each file is reloaded in one transaction: its manifest row and Bronze rows are deleted and written again, with a new `_loaded_at`. It is never duplicated.
- The next `dbt build` recomputes the boards and inspections touched by those rows (`delete+insert`), and rebuilds the full-table marts and the `bi_*` tables.

**Measured on `full`, S1 window:**
- 42 files and 82,154 rows in about 7 s; the DAG run that followed took 93 s and recomputed 485 boards.
- After two backfills, Bronze counts, the manifest and the Gold and `bi_*` fingerprints are unchanged.
- `smoke_e2e --preset full` passes 18/18.

Exit codes: 0 done, 1 a file failed (files reloaded before it stay committed, each one complete), 2 usage or configuration error.

## Power BI Desktop (primary BI)

Power BI Desktop runs on the Windows host and imports the flat `gold.bi_*` tables. Full setup, model and pages: [bi/README.md](../../bi/README.md).
1. Get Data → PostgreSQL database.
2. Server `127.0.0.1:5434`, database `dwh`, **Import**.
3. Credentials: Database, with user `dwh` and the password from `.env`.
4. Connect unencrypted. The local Postgres has no SSL.
5. Select `gold.bi_spc_series`, `bi_timeline_hourly`, `bi_batch_qc_summary`, `bi_capability_windows`, `bi_incident_evidence`, `bi_data_quality_summary` and `gold.dim_line`. Relate `dim_line[line_code]` to each `line_code` (1:*).
6. Refresh after a green DAG run. Save `bi/smt-trace.pbix` and export `bi/smt-trace.pdf`.

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select 'bi_spc_series', count(*) from gold.bi_spc_series union all select 'bi_timeline_hourly', count(*) from gold.bi_timeline_hourly union all select 'bi_incident_evidence', count(*) from gold.bi_incident_evidence"
```

## Dashboard (optional Streamlit dev UI)

Not part of the default stack (Compose profile `dev-ui`, about 70-130 MiB when running). Start it with `docker compose --profile dev-ui up -d --wait dashboard`, then open http://127.0.0.1:8501 (five tabs: SPC charts, root cause timeline, capability, data quality, incident evidence; metric selector and "Refresh data" in the sidebar). Data is cached for 60 s.

**Optional LLM report.** Template mode needs nothing. To also offer "Ask the LLM" on the Incident evidence tab, set the following in `.env`, then run `docker compose --profile dev-ui up -d --wait dashboard`:
- `LLM_BASE_URL`: the OpenAI-compatible base URL, ending in `/v1`;
- `LLM_MODEL`;
- `LLM_API_KEY`, if the server needs one.

A server on the host is `http://host.docker.internal:<port>/v1` from inside the container. Only the selected incident's Gold rows are sent. An answer that fails to parse or validate is replaced by the template report, with the reason shown.

```powershell
docker compose --profile dev-ui build dashboard              # after changing src/, dashboard/ or the lock file
docker compose --profile dev-ui up -d --wait dashboard
docker compose logs dashboard --tail 20     # prints "URL: http://127.0.0.1:8501"
docker stats --no-stream smt-trace-dashboard-1
docker compose exec dashboard cat /sys/fs/cgroup/memory.peak   # peak bytes since the container started
# From the host instead (port 8502, so it does not clash with the container):
uv run --env-file .env streamlit run dashboard/app.py --server.address 127.0.0.1 --server.port 8502
```

## Stop and reset

```powershell
docker compose stop        # keep data
docker compose --profile dev-ui down -v     # DELETES all databases, topics and lake files (the profile also stops a running dev UI)
```

A reset is required before a new replay.

## Troubleshooting

| Symptom | Check |
|---|---|
| `failed to connect to the docker API` | Docker Desktop is not running |
| Each connection from the host takes about 10 s | the client uses `localhost`; use `127.0.0.1` |
| `required variable ... is missing a value` | `.env` is missing or incomplete: `scripts/generate_env.py` |
| Password authentication failed after regenerating `.env` | volumes still hold the old passwords: `docker compose down -v` |
| A container restarts or exits with code 137 | out of memory: `docker stats`, then the service limit and JVM heap |
| No CDC messages | `GET http://127.0.0.1:8083/connectors/<name>/status`; `wal_level=logical`; publication and replication slot exist |
| OLTP disk keeps growing | stopped connector with an active replication slot (`pg_replication_slots`) |
| Lake has only one recipe event per line | the simulator ran before the connector was registered; reset and follow the order above |
| `check_lake.py`: sink has not caught up | `docker compose logs lake-sink`; a failed flush exits and restarts the container |
| `lake-sink` logs "no matching topic yet" | normal until Debezium or the simulator creates the first topic |
| Files in the lake but Bronze is empty | DAG paused or failing: `airflow dags list-runs smt_pipeline`, `load_bronze` log; inspect `bronze.load_manifest` |
| `load_bronze` red | its log has the loader's `message: error`; S3 or DWH unreachable, or one file failed (earlier files stay loaded). The next run retries |
| `load_bronze` log starts with `No module named 'pendulum'` | harmless: `external_python` probes the venv first; the task state and the loader line after it are what count |
| `run_dbt` red | its log shows the failing model or test; run `dbt build -s <node>` by hand with the DAG paused |
| DAG missing in the UI or `list-import-errors` not empty | syntax or import error in `airflow/dags/`; the file is re-parsed automatically after a fix |
| `load_bronze`: `No module named smt_trace` or old behavior | the Airflow image predates the `src/` change: `docker compose build airflow` |
| `run_dbt` fails in `hook: smt_trace.on-run-end.0` | the audit insert failed (for example `audit.dbt_test_run` was altered or dropped by hand). The run's results are in the task log; drop the table (`drop table audit.dbt_test_run`) to let `on-run-start` recreate it, losing the history |
| Data quality tab says "No dbt run recorded yet" | no `dbt build` / `dbt test` has finished since the audit was added (`compile` and `docs generate` record nothing); trigger the DAG |
| Loader prints `load failed: <key>` | that file rolled back completely and the run stopped; earlier files stay loaded. Fix the cause and rerun |
| Need to reload one or more files | `DELETE FROM bronze.load_manifest WHERE file_key ...`, then rerun the loader; it deletes that file's rows first, so no duplicates |
| Timestamps off by 8 or 16 hours | time zone conversion, see [data-model.md](data-model.md#time) |
| SCD2 versions dated today instead of simulated time | an audit column was used instead of the business time column |
| No control limits | the gate is not met yet: `select * from silver.int_lake_offset_prefix`. If `last_contiguous_offset < max_loaded_offset` for a long time, a lake file is missing from Bronze (gap); if a partition has no row, its lowest loaded offset is not 0. Also check that the `spc_baseline` seed matches the preset |
| Control limits did not change after editing `spc_baseline` | by design (frozen); `dbt build --full-refresh -s spc_limits+` |
| dbt `Env var required but not provided: 'POSTGRES_DWH_PASSWORD'` | dbt was run outside the Airflow container, or `.env` was not loaded |
| `fct_board_reflow` key tests fail (`not_null` / `unique` on a version key) | a board matched no or two SCD2 versions; the failing `assert_board_matches_one_*_version` test lists the boards |
| Replay fails on duplicate keys, or the simulator says "OLTP tables are not empty" | volumes were not reset (ids are deterministic): `docker compose down -v` |
| OLTP tables missing after changing `docker/postgres-oltp/init.sql` | the init script runs only on an empty volume: `docker compose down -v` |
| Simulator runs old code or presets | rebuild: `docker compose build simulator` |
| Disk full | `docker system df`; confirm the disk image is on `E:` |
| Dashboard shows a red "query failed: ..." box | the DWH is down or a Gold table is missing (no `dbt build` yet on a fresh volume): `docker compose ps postgres-dwh`, run the DAG |
| Dashboard shows "No ... yet: run the pipeline" | Gold is empty; finish a replay and a green DAG run. No control limits means the baseline gate is not met yet (see "No control limits") |
| Dashboard shows old numbers | cache of 60 s: press "Refresh data" in the sidebar |
| Dashboard runs old code | `docker compose --profile dev-ui build dashboard`, then `docker compose --profile dev-ui up -d --wait dashboard` |
| Capability card shows "–" | fewer than 25 points in that window (`capability_min_n`) |
| `smoke_e2e`: "dashboard image is stale" | the container runs older `dashboard/` or `services/gold.py` than the repo: `docker compose --profile dev-ui build dashboard`, `docker compose --profile dev-ui up -d --wait dashboard` |
| `smoke_e2e`: "lake file(s) not in Bronze yet" or wrong board count | the pipeline has not caught up: wait for (or trigger) a green DAG run; after a partial replay, use `--reset` |
| `smoke_e2e`: setup error, variable not set | run it with `uv run --env-file .env ...` |
| `smoke_e2e --reset`: DAG run failed or timed out | Airflow UI → run `smoke_e2e__<utc>` → task logs; then `airflow dags list-runs smt_pipeline` |
| CI red on "documented" | a new model, column or source has no description; `build_dbt_docs.py` lists it |
| `smoke_e2e`: "incidents match scenarios" fails | read the detail: an incident split in two or an incident outside a scenario means a trigger threshold no longer fits the data. Query `gold.mart_incident`, retune the `incident_*` var in `dbt_project.yml` with data, and document it in spc-and-evidence.md; never loosen the check |
| Incident tab: "LLM output discarded" | the answer did not parse or cited numbers or ids that are not in the evidence; the page shows the template report. Check the model follows JSON instructions; `URLError` means the URL is unreachable from the container (use `host.docker.internal`, not `127.0.0.1`) |
| Incident tab has no "Ask the LLM" button | `LLM_BASE_URL` or `LLM_MODEL` is blank in the container: set them in `.env`, then `docker compose --profile dev-ui up -d --wait dashboard` |
| Backfill: "choose --source, --from/--to, or --all" | no filter was given: add a window or a source; `--all` reloads the whole lake on purpose |
| Backfill finished but Gold did not change load times | the DAG is still paused, or the triggered run is queued: `airflow dags unpause smt_pipeline`, then wait for the run |
| Power BI: "The remote certificate is invalid" or an SSL / encryption error | the local Postgres has no SSL: connect unencrypted, or clear Encrypt connection in Data source settings |
| Power BI: the connection to `localhost` hangs or times out | use `127.0.0.1:5434`; `localhost` tries IPv6 first |
| Power BI: a `gold.bi_*` table is missing | no green `dbt build` since the reset: wait for or trigger a DAG run. A failed run keeps the previous copy, because the tables are swapped atomically |
| Power BI shows times shifted by hours | the column was changed to "Date/Time/Timezone" in Power Query: keep the `*_utc` columns as Date/Time (they hold UTC without time zone) |
| `docker compose up -d` did not start the dashboard | expected: it is in profile `dev-ui`. Run `docker compose --profile dev-ui up -d --wait dashboard` |
| `dashboard` unhealthy or restarting (exit 137) | memory: `docker stats`; the limit is 256 MiB, a browser session uses about 131 MiB |
