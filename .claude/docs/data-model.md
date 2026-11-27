# Data model

Status: planned design. Column lists are the starting contract; update this file when they change.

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

## Bronze (schema `bronze`)

One table per source: 5 CDC tables and `telemetry`.

| Column | Meaning |
|---|---|
| `payload` | `jsonb`, the message as received (includes the source audit fields, unparsed) |
| `_file_key` | lake object it came from |
| `_kafka_topic`, `_kafka_partition`, `_kafka_offset` | origin |
| `_loaded_at` | load time, `DEFAULT now()` |

`bronze.load_manifest`: `file_key` (primary key), `row_count`, `loaded_at`.

**Idempotent load**, one transaction per file (`UnitOfWork`):

1. Skip the file if it is in the manifest.
2. `DELETE` bronze rows with this `_file_key`.
3. `COPY ... FROM STDIN` with psycopg 3 (`cursor.copy`).
4. Insert the manifest row.

## Silver (schema `silver`)

- Typed columns; business times converted to UTC.
- Warehouse metadata: `_source_lsn` (CDC) and `_loaded_at`. Source audit columns are **not** carried over.
- **CDC models** keep the full change history. Deduplicate on `id` + `lsn`. Current state is the latest `lsn` per `id`.
- **Telemetry** deduplicates on `event_id`, keeping the earliest `_kafka_offset`.
- Nulls are kept and flagged, never filled with invented values.
- Duplicate counts are retained for the data quality mart.

### Soft delete

- History models expose `is_deleted = coalesce(is_delete, false)`.
- Current-state models and facts exclude ids whose latest change is deleted. If un-deleted later, the row returns.
- A hard delete event (`op = 'd'`) is a rule violation; a dbt test fails on it.
- The simulator does not need to delete anything; cover this logic with test fixtures.

## Gold (schema `gold`)

| Model | Grain |
|---|---|
| `dim_line`, `dim_product`, `dim_date` | one row per member (seeds) |
| `dim_recipe` (SCD2) | recipe per validity interval |
| `dim_material_batch` (SCD2) | batch per validity interval (tracks `status`) |
| `fct_board_reflow` | one board: metrics, recipe version key, batch version key, missing-sample flag |
| `fct_qc_inspection` | one inspection, with lateness in simulated minutes |
| `spc_limits` | line, product, metric |
| `spc_points` | board, metric, with rule flags |
| `mart_capability` | line, product, metric, recipe version |
| `mart_data_quality` | source and check |
| `mart_incident_evidence` | one evidence item (Phase 3) |

Gold models carry both the `id` (joins) and the business code (display).

### SCD2 construction

Built from Silver CDC history, not `dbt snapshot`:

```sql
-- business_time: effective_at_utc (recipe), status_changed_at_utc (batch)
valid_from_utc = business_time
valid_to_utc   = lead(business_time) over (partition by id order by lsn)
```

- Compute `lead()` over **all** changes, then drop deleted rows. A soft delete therefore closes the previous version.
- `is_current` means `valid_to_utc is null`.
- Version key: hash of `id` and `lsn`.
- Drop zero-length intervals (two changes with the same simulated time).
- Facts join on `id` with `reflow_start_utc >= valid_from_utc and (valid_to_utc is null or reflow_start_utc < valid_to_utc)`.
- dbt tests: no overlapping intervals, at most one current row per `id`, every board matches exactly one version.

### Incremental and late data

- Phase 1 may build facts as full tables.
- Phase 2: facts are incremental (`delete+insert`). A run selects the boards touched by rows with `_loaded_at` newer than the target's watermark, then recomputes those boards completely.
- The window is based on **load time**, so arbitrarily late records are still picked up.
- Small marts are rebuilt in full.
- `completeness_pct` = boards with a QC result / boards reflowed, for the window shown.
- Lateness = `received_at` minus `inspected_at` (both simulated).

### Seeds

`dim_line`, `dim_product`, `dim_date`, `spec_limits` (product, metric, LSL, USL), `spc_baseline` (line, product, start, end).

## Integrity checks

- dbt tests: `not_null` and `unique` on keys and business codes, `relationships` for every logical reference, accepted values for statuses and results, SCD2 overlap, dedup effectiveness, no hard-delete events.
- **Schema check:** fails **only** if a `FOREIGN KEY` exists in a project schema (OLTP `public`; DWH `bronze`, `silver`, `gold`). Airflow's metadata database is not checked.

```sql
select conrelid::regclass, conname
from pg_constraint
where contype = 'f'
  and connamespace::regnamespace::text in ('public', 'bronze', 'silver', 'gold');
-- must return no rows
```
