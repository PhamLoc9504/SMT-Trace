# Runbook

Status: setup, stack start, the checks below, the simulator, CDC, the lake sink, the Bronze loader, dbt and the Airflow DAG are verified (Phase 1 Step 7). Commands marked **planned** do not work yet.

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

Order for a clean replay: `down -v` → `build airflow lake-sink simulator` → `up -d --wait` → register → unpause the DAG → simulator → `check_lake.py` → wait for a green DAG run after the sink caught up (or trigger one).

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
```

It refuses to start when any OLTP table already has rows; reset first. From the host instead: `uv run --env-file .env python -m smt_trace.simulator --preset smoke`.

## Verify

```powershell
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
| Dashboard (planned) | http://127.0.0.1:8501 |

## dbt

Runs inside the Airflow container from its own virtual environment; the DAG task `run_dbt` runs `dbt build`. By hand: load Bronze first and pause the DAG (`airflow dags pause smt_pipeline`), because both use `/tmp/dbt/target` and the incremental `spc_limits` needs a single writer. Rebuild the image after changing `docker/airflow/` or `src/`: `docker compose build airflow`, then `docker compose up -d --wait airflow`. Model and DAG edits need no rebuild (`dbt/` and `airflow/dags/` are mounted).

```powershell
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt debug
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build        # seeds, models, data and unit tests
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build -s gold
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build --full-refresh -s spc_limits+   # re-baseline only
```

**Docs page.** `dbt docs generate`, copy `manifest.json` and `catalog.json` from `/tmp/dbt/target` to `dbt/target/`, then `uv run python scripts/build_dbt_docs.py` writes `dbt-docs.html` (offline, gitignored; template `scripts/dbt_docs_template.html`). It lists every model, source, seed or column without a description; keep that list empty. Commands: [walkthrough A8](walkthrough.md#a8-sơ-đồ-lineage-bronze--silver--gold).

Run these from PowerShell. Git Bash rewrites `/home/...` into a Windows path (`exec: "E:/git/Git/home/...": no such file`); there, prefix the command with `MSYS_NO_PATHCONV=1`.

## Stop and reset

```powershell
docker compose stop        # keep data
docker compose down -v     # DELETES all databases, topics and lake files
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
