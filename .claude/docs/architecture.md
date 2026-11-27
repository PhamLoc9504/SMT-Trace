# Architecture

Status: planned design. No code yet.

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
                             Airflow DAG smt_pipeline: load_bronze ─> dbt silver ─> dbt gold
                                                                  │
                                            postgres-dwh (bronze, silver, gold)
                                                                  │
                                          Streamlit ──> template report or OpenAI-compatible LLM
```

## Services

| Service | Role | Memory limit |
|---|---|---|
| `postgres-oltp` | 5 source tables, `wal_level=logical` | 0.5 GB |
| `postgres-dwh` | Warehouse; also hosts Airflow metadata in a separate database | 1.5 GB |
| `kafka` | Single broker, KRaft | 1.2 GB |
| `connect` | Debezium PostgreSQL connector | 1.0 GB |
| `rustfs` | S3-compatible storage | 0.5 GB |
| `airflow` | All Airflow processes, LocalExecutor | 2.5 GB |
| `lake-sink` + `simulator` | Python containers | 0.5 GB total |
| `dashboard` | Streamlit | 0.5 GB |

Total is about 8.2 GB. JVM services (`kafka`, `connect`) also need explicit heap settings below their limits. Every service needs a health check so `docker compose up -d --wait` is meaningful.

Image versions are chosen and pinned in Phase 1. RustFS is the least proven component: verify bucket creation, put, list and get with `boto3` before building on it. Use only plain S3 API calls so the storage stays replaceable.

## Kafka topics

| Topic | Producer | Key |
|---|---|---|
| `smt.public.<table>` (5 topics) | Debezium, `topic.prefix=smt` | `id` |
| `smt.telemetry.reflow` | simulator | `line_code` (keeps per-line order) |

## Debezium settings that matter

- `plugin.name=pgoutput`, and each source table has `REPLICA IDENTITY FULL`.
- `decimal.handling.mode=double`. The default encodes `NUMERIC` as base64 bytes.
- JSON converter with `schemas.enable=false`.
- `UUID` arrives as a string; `TIMESTAMPTZ` as an ISO 8601 string.
- `TIMESTAMP` without time zone arrives as epoch **microseconds**, computed as if the value were UTC. Decode first, then apply the real time zone (see [data-model.md](data-model.md#time)).
- `source.lsn` is kept; Silver uses it to order and deduplicate changes.
- A stopped connector keeps its replication slot, so OLTP WAL grows until it restarts.

## Lake sink

A small Python consumer, not a Kafka Connect S3 sink.

- Buffers per source and flushes on row count or age.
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

- A flush spanning two hours writes two files.
- Offsets are committed **only after** the upload succeeds. Delivery is at-least-once, so duplicates are possible and Silver removes them.

## Orchestration

DAG `smt_pipeline`: `schedule` every 5 minutes, `catchup=False`, `max_active_runs=1`.

1. `load_bronze`: list lake objects, load those missing from the manifest.
2. `dbt_build_silver`
3. `dbt_build_gold`

- Scheduling is by wall clock and independent of simulated time. Each run processes whatever is new.
- No Airflow backfill. To reprocess, delete manifest rows and run again (command arrives in Phase 4).
- `max_active_runs=1` keeps a single writer for the loader and incremental models.
- dbt runs from its own virtual environment inside the Airflow image to avoid dependency conflicts.
- The run's dbt test outcome is recorded so the report can warn about unvalidated data.

## Repository layout

```
CLAUDE.md
.claude/docs/
docker-compose.yml   .env.example
docker/              Dockerfiles, init SQL, connector config
src/smt_trace/
  common/            config, UnitOfWork, ResultObject
  simulator/         sink/   loader/   services/   report/
dbt/                 models/silver, models/gold, seeds, tests
airflow/dags/
dashboard/
scenarios/           smoke.yaml, full.yaml, ground_truth.yaml
tests/
scripts/             smoke_e2e.py and other helpers
```

## Decisions and reasons

| Decision | Reason |
|---|---|
| Python sink instead of S3 sink connector | Less memory, no schema registry or plugin to manage |
| Manifest-driven micro-batches instead of data-interval runs | Simulated time is accelerated, so wall-clock intervals do not match data time |
| SCD2 from CDC history instead of `dbt snapshot` | A snapshot sees only the state at run time and would lose versions changed between runs |
| Airflow metadata on `postgres-dwh` | Saves one PostgreSQL container |
