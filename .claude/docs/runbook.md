# Runbook

Status: **planned**. Only the machine setup applies today. Verify each command when Phase 1 builds it and correct this file.

## Machine facts (checked 2026-11-27)

Windows 11, 15.7 GB RAM, 16 logical CPUs, Docker 29.9.2, Compose 5.6.1, Python 3.12.0, git. Not installed: `uv`, `make`. The Docker daemon was stopped. Free space: `C:` 15.4 GB, `E:` 48.2 GB.

## One-time setup (before Phase 1)

1. Docker Desktop → Settings → Resources → Advanced → move the disk image location to `E:`.
2. Create or edit `%UserProfile%\.wslconfig`, then run `wsl --shutdown` and restart Docker Desktop:
   ```ini
   [wsl2]
   memory=10GB
   ```
   `wsl --shutdown` stops every running WSL distribution.
3. Install `uv` (ask the user before installing anything).
4. Copy `.env.example` to `.env`.

## Run

```powershell
uv sync
docker compose up -d --wait
docker compose run --rm simulator --preset smoke
docker compose exec airflow airflow dags unpause smt_pipeline
docker compose exec airflow airflow dags trigger smt_pipeline
```

`trigger` returns before the run finishes. Check the run state in the Airflow UI before judging results.

## Planned ports

| Service | Host address |
|---|---|
| Dashboard | http://localhost:8501 |
| Airflow UI | http://localhost:8080 |
| RustFS API / console | localhost:9000 / localhost:9001 |
| OLTP PostgreSQL | localhost:5433 |
| DWH PostgreSQL | localhost:5434 |
| Kafka | localhost:9092 |
| Kafka Connect REST | http://localhost:8083 |

## dbt

Run inside the Airflow container, where dbt has its own virtual environment. The exact commands are recorded here in Phase 1.

## Reset

```powershell
docker compose down -v
```

This **deletes** all databases, topics and lake files. It is required before a new replay.

## Troubleshooting

| Symptom | Check |
|---|---|
| `failed to connect to the docker API` | Docker Desktop is not running |
| A container restarts or exits with code 137 | out of memory: `docker stats`, then the service limit and JVM heap |
| No CDC messages | `GET http://localhost:8083/connectors/<name>/status`; `wal_level=logical`; publication and replication slot exist |
| OLTP disk keeps growing | stopped connector with an active replication slot (`pg_replication_slots`) |
| Files in the lake but Bronze is empty | DAG paused or failing; inspect `bronze.load_manifest` and task logs |
| Timestamps off by 8 or 16 hours | time zone conversion, see [data-model.md](data-model.md#time) |
| SCD2 versions dated today instead of simulated time | an audit column was used instead of the business time column |
| No control limits | data has not passed the baseline end, or the `spc_baseline` seed does not match the preset |
| Replay fails on duplicate keys | volumes were not reset (ids are deterministic) |
| Disk full | `docker system df`; confirm the disk image is on `E:` |
