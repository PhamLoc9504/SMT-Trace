# Data model

Status: built through Phase 1 Step 8 (OLTP, Bronze, Silver, Gold incl. `mart_capability`). Rows marked Phase 2/3 are planned design; update this file when column lists change.

## Constraint policy

- **Forbidden:** `FOREIGN KEY`, in both OLTP and DWH. Relationships are logical, enforced by Python validation and dbt tests.
- **Allowed where appropriate:** `PRIMARY KEY`, `NOT NULL`, `DEFAULT`, `UNIQUE`.
- Columns that receive injected nulls (see [simulator-and-scenarios.md](simulator-and-scenarios.md#injected-data-faults-phase-2)) must stay nullable.

## Time

| Kind | Columns | Clock | Used by |
|---|---|---|---|
| Business | `*_local`, `*_utc` | simulated | SPC, SCD2, lateness, lake partitions, charts |
| Audit | `create_date`, `update_date` | wall clock | tracing who wrote what, when |
| Pipeline | `_loaded_at` | wall clock | incremental watermark, freshness |

Never compare or subtract across clocks. Audit columns must not drive business logic.

| Source | Business time stored as | Suffix |
|---|---|---|
| `mes_production`, `qc_inspection` | `TIMESTAMP` without time zone, UTC+8 plant time | `_local` |
| `recipe`, `erp_material_batch`, `maintenance_log` | `TIMESTAMP` without time zone, UTC | `_utc` |
| Telemetry | ISO 8601 with `Z` | `_utc` |

Silver outputs business times as `timestamptz` columns named `*_utc`. The conversion lives in one dbt macro.

**Pitfall:** in PostgreSQL, `AT TIME ZONE 'UTC+8'` means UTC**-**8 (POSIX sign convention). Use the IANA name `'Asia/Singapore'` (UTC+8, no daylight saving).

## OLTP (`postgres-oltp`, schema `public`)

Every table has these columns, plus `REPLICA IDENTITY FULL`:

```sql
id           UUID PRIMARY KEY,           -- supplied by the application, no DB default
<x>_code     TEXT NOT NULL UNIQUE,       -- readable business code for reports and UI
-- business columns
create_date  TIMESTAMPTZ NOT NULL DEFAULT now(),
create_by    TEXT,
update_date  TIMESTAMPTZ,
update_by    TEXT,
is_delete    BOOLEAN DEFAULT false
```

- `id` is a deterministic UUIDv5 (see [simulator-and-scenarios.md](simulator-and-scenarios.md#identifiers)).
- Insert: the repository sets `create_by`; `create_date` and `is_delete` take defaults; `update_date` and `update_by` stay null.
- Update: the repository sets `update_date` and `update_by`.
- Delete: soft only (`is_delete = true`, with `update_date`, `update_by` and the table's business time column).
- No triggers.

| Table | Business code (example) | Business columns |
|---|---|---|
| `mes_production` | `board_code` (`X72-SMT03-000001`) | `work_order_code`, `line_code`, `product_code`, `recipe_id`, `material_batch_id`, `reflow_start_local` |
| `erp_material_batch` | `batch_code` (`SP-0001`) | `material_type`, `supplier`, `status`, `received_at_utc`, `status_changed_at_utc` |
| `qc_inspection` | `inspection_code` (`QC-X72-SMT03-000001-1`) | `board_id`, `result`, `defect_code`, `void_pct`, `inspected_at_local`, `received_at_local` |
| `recipe` | `recipe_code` (`RCP-X72-SMT03`) | `line_code`, `product_code`, `recipe_version`, `peak_setpoint_c`, `soak_setpoint_c`, `conveyor_speed_cm_min`, `changed_by`, `effective_at_utc` |
| `maintenance_log` | `maintenance_code` (`MNT-SMT02-0001`) | `line_code`, `equipment_code`, `event_type`, `description`, `started_at_utc`, `ended_at_utc`, `recorded_at_utc` |

- DDL lives in `docker/postgres-oltp/init.sql` (runs on an empty volume only). Column types: business times `TIMESTAMP` (no time zone), setpoints and speed `NUMERIC(6,2)`, `void_pct NUMERIC(5,2)`, `recipe_version INT`, `recipe_id`/`material_batch_id`/`board_id` `UUID`, everything else `TEXT`. Nullable business columns: `supplier`, `defect_code`, `void_pct`, `changed_by`, `description`, `ended_at_utc`.
- Repository: `src/smt_trace/simulator/repository.py` (`insert_row`, `update_row`, `soft_delete`, `check_references`). It rejects audit columns supplied by the caller.
- Logical references (no FK): `mes_production.recipe_id` → `recipe.id`, `mes_production.material_batch_id` → `erp_material_batch.id`, `qc_inspection.board_id` → `mes_production.id`.
- Lines (`SMT-02`, `SMT-03`) and the product (`PCB-X72`) have no OLTP table; they are referenced by code.
- `recipe` holds one current row per line and product. A change updates it in place, increments `recipe_version` and sets `effective_at_utc`.
- `mes_production` deliberately has no `recipe_version`; the warehouse resolves it by time.
- `erp_material_batch.status`: `RELEASED`, `IN_USE`, `CONSUMED`, `QUARANTINED`.
- `qc_inspection.result`: `PASS`, `FAIL`.
- `received_at_local` is when the QC record reached the system; `maintenance_log.recorded_at_utc` is the simulated time of its latest write.

## Telemetry message (`smt.telemetry.reflow`)

`event_id`, `board_id`, `board_code`, `line_code`, `sample_seq`, `elapsed_s`, `sample_ts_utc`, `board_temp_c`, `zone_no`, `zone_setpoint_c`, `zone_actual_c`, `fan_rpm`.

`event_id` is `<board_code>-<sample_seq>`, so a duplicate is identical. One sample every 2 simulated seconds. Telemetry is not an OLTP table and has no audit columns.

## Lake files (`s3://smt-lake/`)

Parquet with the raw messages, one row per Kafka message: `kafka_topic`, `kafka_partition`, `kafka_offset`, `kafka_timestamp_ms`, `key`, `value`. `value` is the JSON string as received: a Debezium envelope (`before`, `after`, `op`, `source.lsn`, ...) for CDC, the telemetry message otherwise. Bronze loads `value` into `payload` and the Kafka columns into `_kafka_*`. Key layout and partition columns: [architecture.md](architecture.md#lake-sink).

## Bronze (schema `bronze`)

Built (Step 5): `src/smt_trace/loader/bronze.py`, run with `python -m smt_trace.loader`.

One table per lake source, named like the lake prefix: `mes_production`, `qc_inspection`, `recipe`, `erp_material_batch`, `maintenance_log`, `telemetry`. The loader owns the DDL and runs `CREATE ... IF NOT EXISTS` at the start of every run, so no init script or volume reset is needed. The schema name is a parameter (default `bronze`); integration tests use a throwaway `bronze_it_<hex>` schema.

| Column | Type | Meaning |
|---|---|---|
| `payload` | `jsonb NOT NULL` | the message as received (includes the source audit fields, unparsed) |
| `_file_key` | `text NOT NULL` | lake object it came from; btree index `<table>_file_key_idx` |
| `_kafka_topic`, `_kafka_partition`, `_kafka_offset` | `text`, `int`, `bigint`, `NOT NULL` | origin |
| `_loaded_at` | `timestamptz NOT NULL DEFAULT now()` | load time |

- No primary or unique key on the Kafka origin: at-least-once delivery can put the same offset into two files; Silver deduplicates. No foreign keys.
- The lake's `key` and `kafka_timestamp_ms` columns are not loaded; the lake keeps them.

`bronze.load_manifest`: `file_key text PRIMARY KEY`, `source text NOT NULL`, `row_count int NOT NULL`, `loaded_at timestamptz NOT NULL DEFAULT now()`.

**Idempotent load.** List the bucket under the 6 source prefixes only, subtract the manifest, load the rest in sorted key order. One transaction per file (`UnitOfWork`), after downloading and reading the Parquet outside it:

1. Skip the file if it is in the manifest (re-checked inside the transaction).
2. `DELETE` bronze rows with this `_file_key`.
3. `COPY ... FROM STDIN` with psycopg 3 (`cursor.copy`, `write_row`).
4. Insert the manifest row. A concurrent second loader would hit its primary key and roll back.

- A failed file returns `success=False` and stops the run; files loaded before it stay committed.
- **Reprocess** a file by deleting its manifest row and running again. Step 2 makes the reload exact, with no duplicates.
- Verified on the `smoke` lake: 99 files, `mes_production` 1440, `qc_inspection` 1440, `recipe` 4, `erp_material_batch` 13, `maintenance_log` 4, `telemetry` 237,600 rows (manifest sum 240,501); a rerun loads 0 files.

## Silver (schema `silver`)

Built (Step 6) in `dbt/models/silver/`, all materialized as tables:

| Model | Grain |
|---|---|
| `stg_<table>_history` (5: `mes_production`, `qc_inspection`, `recipe`, `erp_material_batch`, `maintenance_log`) | one distinct change (`id`, `_source_lsn`) |
| `stg_<table>` (5) | current state: latest change per `id`, deleted excluded |
| `stg_telemetry` | one sample (`event_id`) |
| `int_board_thermal_metrics` | one board with telemetry ([metrics](spc-and-evidence.md#board-metrics-fct_board_reflow)) |
| `int_lake_offset_prefix` | one Bronze source (`mes_production`, `telemetry`) and Kafka partition: `last_contiguous_offset` (every offset from 0 to it is loaded), `max_loaded_offset`, `loaded_offsets`. Computed from Bronze, because Silver dedup removes offsets. Gates the `spc_limits` freeze |

- Typed columns; business times converted to UTC by the one macro `dbt/macros/business_time.sql` (`business_ts(expr, 'utc' | 'local')`, integer-microsecond arithmetic, `Asia/Singapore` for `local`). Telemetry casts `sample_ts_utc` directly.
- Warehouse metadata: `_source_lsn` (CDC) and `_loaded_at`. `stg_mes_production_history` and `stg_telemetry` also keep `_kafka_partition` and `_kafka_offset` of the kept copy, for the offset-prefix gate. Source audit columns are **not** carried over.
- **CDC models** keep the full change history (macro `cdc_changes`). The row image is `after`, or `before` for `op = 'd'`. Deduplicate on `id` + `lsn`, keeping the lowest `_kafka_offset`. Current state is the latest `lsn` per `id` (macro `latest_change`).
- **Telemetry** deduplicates on `event_id`, keeping the earliest `_kafka_offset`.
- Nulls are kept and flagged, never filled with invented values.
- Verified against injected faults (Phase 2 Step 1):
  - `stg_telemetry` drops every injected duplicate (`smoke`: 242,444 distinct Bronze offsets → 237,600 samples);
  - nulls stay null in `stg_telemetry` (`board_temp_c`, `fan_rpm`), `stg_erp_material_batch.supplier` and `fct_qc_inspection.void_pct`;
  - counts equal `ground_truth.yaml` (`smoke_e2e.py`, check `injected faults handled`).
- Duplicate counts for the data quality mart: Phase 2 Step 3.

### Soft delete

- History models expose `is_deleted = coalesce(is_delete, false) or op = 'd'`, so a hard delete also leaves current state (and the `no_hard_deletes` test still fails on it).
- Current-state models and facts exclude ids whose latest change is deleted. If un-deleted later, the row returns.
- A hard delete event (`op = 'd'`) is a rule violation; a dbt test fails on it.
- The simulator does not need to delete anything; this logic is covered by dbt unit-test fixtures (`current_state_excludes_deleted_and_restores_undeleted`, `scd2_closes_on_soft_delete_and_drops_zero_length`).

## Gold (schema `gold`)

| Model | Grain | Status |
|---|---|---|
| `dim_line`, `dim_product` | one row per member (seeds) | built |
| `dim_date` | one row per date | deferred until something uses it |
| `dim_recipe` (SCD2) | recipe per validity interval | built |
| `dim_material_batch` (SCD2) | batch per validity interval (tracks `status`) | built |
| `fct_board_reflow` | one board: metrics, recipe and batch version keys, `is_reliable` | built (full table) |
| `fct_qc_inspection` | one inspection, with lateness in simulated minutes | built (full table) |
| `spc_limits` | line, product, metric (frozen, insert-only incremental) | built |
| `spc_points` | board, metric, with rule flags | built |
| `fct_maintenance_event` | one maintenance event (current state of `stg_maintenance_log`, so the dashboard reads Gold only) | built (Step 8) |
| `mart_capability` | line, product, metric, recipe window (`window_seq`) | built (Step 8, full table) |
| `mart_data_quality` | source and check | Phase 2 |
| `mart_incident_evidence` | one evidence item | Phase 3 |

Gold models carry both the `id` (joins) and the business code (display).

### Capability windows (`mart_capability`)

- Windows come from the data, never from ground truth. Every distinct `dim_recipe.valid_from_utc` of a product, on any line, starts a window; `lead()` gives its end, which is null while the window is open. `window_seq` numbers them 1..n per product.
- Every line is measured in every window. A line whose recipe did not change is split at the other line's change, so the two lines are compared over the same time.
- The line's recipe version comes from the `dim_recipe` row covering the window start. Windows begin at every version start, so one version covers a whole window.
- Points: `board_metrics_long(fct_board_reflow)`, reliable boards only, as in SPC. The moving range restarts in each window.
- Columns: `line_code, product_code, metric_name, window_seq, window_start_utc, window_end_utc, recipe_version_key, recipe_code, recipe_version, peak_setpoint_c, sample_n, mean, sigma, min_value, max_value, lsl, usl, unit, cp, cpu, cpl, cpk`. Formulas: [spc-and-evidence.md](spc-and-evidence.md#capability).
- On `smoke` there are 3 windows (h0-12, h12-18, h18-open) × 2 lines × 4 metrics, so 24 rows.

### SCD2 construction

Built from Silver CDC history, not `dbt snapshot`:

```sql
-- business_time: effective_at_utc (recipe), status_changed_at_utc (batch)
valid_from_utc = business_time
valid_to_utc   = lead(business_time) over (partition by id order by lsn)
```

- Compute `lead()` over **all** changes, then drop deleted rows. A soft delete therefore closes the previous version.
- `is_current` means `valid_to_utc is null`.
- Version key: `md5(id || '|' || lsn)` (`recipe_version_key`, `batch_version_key`).
- Drop zero-length intervals (two changes with the same simulated time).
- Facts join on `id` with `reflow_start_utc >= valid_from_utc and (valid_to_utc is null or reflow_start_utc < valid_to_utc)`.
- dbt tests: no overlapping intervals (`scd2_no_overlap`), at most one current row per `id` (`at_most_one_current`), every board matches exactly one version (`tests/assert_board_matches_one_*_version.sql`).
- Verified on `smoke`: `SMT-03` v1 h0-12 (245), v2 h12-18 (252), v3 h18-open (245); `SMT-02` v1 only; 13 batch versions; all 1440 boards match one recipe and one batch version.

### Incremental and late data

- Phase 1 may build facts as full tables.
- Phase 2: facts are incremental (`delete+insert`). A run selects the boards touched by rows with `_loaded_at` newer than the target's watermark, then recomputes those boards completely.
- The window is based on **load time**, so arbitrarily late records are still picked up.
- Small marts are rebuilt in full.
- `completeness_pct` = boards with a QC result / boards reflowed, for the window shown.
- Lateness = `received_at` minus `inspected_at` (both simulated).

### Seeds

In `dbt/seeds/`, loaded into `gold`: `dim_line`, `dim_product`, `spec_limits` (product, metric, LSL, USL, unit; ramp rate has USL only), `spc_baseline` (line, product, start, end: h0-8 for both presets).

## Integrity checks

- dbt tests (`dbt build` runs 185 nodes: seeds, models, data tests, 9 unit tests; Step 8 added `mart_capability`, `fct_maintenance_event`, their key and relationship tests, 2 capability unit tests and the singular test `assert_capability_cpk_not_above_cp`): `not_null` and `unique` on keys and business codes, `relationships` for every logical reference (telemetry → MES is the singular test `assert_telemetry_has_mes_board`, scoped to the MES complete-through watermark, because while streaming telemetry can land before its MES row), accepted values for statuses, results, `op` and metric names, SCD2 overlap and single current version, dedup effectiveness (`unique_combination` on `id`, `_source_lsn`), no hard-delete events. Custom generic tests live in `dbt/tests/generic/`; no dbt packages are used.
- **Schema check** (`scripts/check_schema.py`, `smt_trace.common.schema_check`): fails **only** if a `FOREIGN KEY` exists in a project schema (OLTP `public`; DWH `bronze`, `silver`, `gold`). Airflow's metadata database is not checked.

```sql
select conrelid::regclass, conname
from pg_constraint
where contype = 'f'
  and connamespace::regnamespace::text in ('public', 'bronze', 'silver', 'gold');
-- must return no rows
```
