# Data model

Status: built through Phase 3 and the Power BI step (OLTP, Bronze, Silver, Gold incl. `mart_capability`, incremental facts, `mart_qc_completeness`, `mart_data_quality`, the dbt test run audit, `mart_incident`, `mart_incident_evidence` and the Power BI tables `bi_*`). Update this file when column lists change.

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
- `erp_material_batch.status`: `RELEASED`, `IN_USE`, `CONSUMED`, `QUARANTINED`. `QUARANTINED` is a QA hold (S2 on `full`, h62); a quarantined batch is never set `CONSUMED`, so its last SCD2 version in `dim_material_batch` stays `QUARANTINED`.
- `maintenance_log.event_type`: `PREVENTIVE` (routine), `INSPECTION` (an alarm checked and reset, S3 h100) or `CORRECTIVE` (a repair, S3 h110). The value is free text in OLTP (`TEXT NOT NULL`, no check constraint).
- `fct_board_reflow.mean_fan_rpm` (Step 5): the mean of the board's non-null `fan_rpm` samples, from `int_board_thermal_metrics` (`round(avg(fan_rpm::numeric), 1)`). The arithmetic is exact, so the incremental and full-rebuild rows stay identical. It is an equipment signal, not an SPC metric. Singular test `assert_fan_rpm_positive`.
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
- **Reprocess** with the backfill command (`python -m smt_trace.backfill`, Phase 4). It calls `load_file(..., replace=True)`, which deletes the manifest row and the file's Bronze rows and writes them again in one transaction: exact, with no duplicates and a new `_loaded_at`. Deleting a manifest row by hand and rerunning the loader does the same for one file.
- **Verified on `full`:**
  - The S1 window was backfilled twice (42 files), then one DAG run followed.
  - Bronze counts, the manifest and the md5 fingerprints of every Gold fact, mart and `bi_*` table (load-time columns excluded) are identical, and the incident ids are unchanged.
  - That DAG run recomputed 485 boards.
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
| `fct_board_reflow` | one board: metrics, `mean_fan_rpm` (Step 5), recipe and batch version keys, `is_reliable` | built (incremental, Step 2) |
| `fct_qc_inspection` | one inspection, with `lateness_min` (simulated) and `is_late` | built (incremental, Step 2) |
| `mart_qc_completeness` | line, product, simulated reflow hour: boards reflowed and inspected, `completeness_pct` | built (Step 2, full table) |
| `spc_limits` | line, product, metric (frozen, insert-only incremental) | built |
| `spc_points` | board, metric, with rule flags | built |
| `fct_maintenance_event` | one maintenance event (current state of `stg_maintenance_log`, so the dashboard reads Gold only) | built (Step 8) |
| `mart_capability` | line, product, metric, recipe window (`window_seq`) | built (Step 8, full table) |
| `mart_data_quality` | source and check: duplicates, nulls, unreliable boards, late QC, completeness, freshness | built (Step 3, full table) |
| `mart_dbt_test_run` | one recorded `dbt build` / `dbt test` run (view over `audit.dbt_test_run`) | built (Step 3, view) |
| `mart_incident` | one incident per line: detected from `spc_points` and QC, never from scenario files | built (Phase 3 Step 1, full table) |
| `mart_incident_evidence` | one evidence item: incident × line of the product × metric or factor | built (Phase 3 Step 2, full table) |
| `bi_spc_series` | board × metric (Power BI) | built (Power BI step, full table) |
| `bi_timeline_hourly` | line × simulated reflow hour (Power BI) | built (Power BI step, full table) |
| `bi_batch_qc_summary` | line × paste batch (Power BI) | built (Power BI step, full table) |
| `bi_capability_windows` | line × metric × recipe window (Power BI) | built (Power BI step, full table) |
| `bi_incident_evidence` | one evidence row with its incident (Power BI) | built (Power BI step, full table) |
| `bi_data_quality_summary` | source × check, with the newest dbt run (Power BI) | built (Power BI step, full table) |

Gold models carry both the `id` (joins) and the business code (display).

### Capability windows (`mart_capability`)

- Windows come from the data, never from ground truth. Every distinct `dim_recipe.valid_from_utc` of a product, on any line, starts a window; `lead()` gives its end, which is null while the window is open. `window_seq` numbers them 1..n per product.
- Every line is measured in every window. A line whose recipe did not change is split at the other line's change, so the two lines are compared over the same time.
- The line's recipe version comes from the `dim_recipe` row covering the window start. Windows begin at every version start, so one version covers a whole window.
- Points: `board_metrics_long(fct_board_reflow)`, reliable boards only, as in SPC. The moving range restarts in each window.
- Columns: `line_code, product_code, metric_name, window_seq, window_start_utc, window_end_utc, recipe_version_key, recipe_code, recipe_version, peak_setpoint_c, sample_n, mean, sigma, min_value, max_value, lsl, usl, unit, cp, cpu, cpl, cpk`. Formulas: [spc-and-evidence.md](spc-and-evidence.md#capability).
- On `smoke` there are 3 windows (h0-12, h12-18, h18-open) × 2 lines × 4 metrics, so 24 rows.

### Incidents (`mart_incident`, `mart_incident_evidence`)

Built in Phase 3 from Gold only and rebuilt in full each run. Rules and thresholds: [spc-and-evidence.md](spc-and-evidence.md#incident-detection-phase-3).

**`mart_incident`**: one row per detected incident and line.
- Columns: `incident_id, line_code, product_code, window_start_utc, window_end_utc, triggers, signal_metrics, process_signal_n, quality_bins_n, status, _computed_at`.
- `incident_id = INC-<line_code>-<yyyymmddHHMM of window_start_utc, UTC>`. It is a function of Gold facts only. The facts equal a full rebuild (`smoke_e2e`), so the id is the same after an incremental run or a full rebuild. It changes only when late data really moves a window start.
- Tests:
  - `unique` and `not_null` on `incident_id`;
  - `accepted_values` on `triggers` (`process`, `quality`, `both`) and `status` (`open`, `closed`);
  - `relationships` from `line_code` to `dim_line`;
  - unit tests `incident_merges_signals_within_the_gap_and_splits_after` and `incident_qc_needs_two_flagged_bins_in_a_row`.

**`mart_incident_evidence`**: long format, one row per incident × line of the incident's product × item.
- Columns:
  - `evidence_id, incident_id, line_code, scope, category, metric_name, unit`;
  - `baseline_value, incident_value, delta, baseline_text, incident_text, baseline_n, incident_n`;
  - `baseline_start_utc, baseline_end_utc, window_start_utc, window_end_utc, completeness_pct, _computed_at`.
- The row catalogue is in [spc-and-evidence.md](spc-and-evidence.md#mart_incident_evidence).
- `evidence_id = <incident_id>:<category>:<metric_name>:<line_code>`.
- On `full` there are 114 rows for 4 incidents. Each incident has 12 metric rows per line, plus the factor rows near it.
- Tests:
  - `unique` and `not_null` on `evidence_id`, plus `unique_combination` on its 4 parts;
  - `accepted_values` on `scope` and `category`;
  - `relationships` from `incident_id` to `mart_incident` (a test, not a constraint);
  - the singular test `assert_every_incident_has_evidence_for_every_line`: process, equipment and quality rows for every line in `spc_baseline` of the product.

### Power BI tables (`bi_*`)

Built in the Power BI step for Power BI Desktop (Import mode). They read Gold only, never ground truth, and are rebuilt in full each run. Connection and pages: [bi/README.md](../../bi/README.md).
- **Tables, not views.** dbt-postgres swaps a rebuilt table in and drops the old one with `CASCADE`, which would drop any view built on it. A `bi_*` table is swapped atomically and keeps its last good copy when a run fails a test.
- **Shape:** flat, with labels joined in (`line_name` from `dim_line`, `metric_label`, `recipe_label` such as `v2 · 252 °C`) and flags flattened into labels and severities.
- **Codes only**, no UUID column.
- **Times:** every `*_utc` is `timestamp without time zone` holding UTC (`at time zone 'UTC'`), so Power BI never shifts it. `sim_hour` = hours since the line's `spc_baseline` start. Macros are in `dbt/macros/bi.sql`.

| Table | Grain (test) | Flattened extras |
|---|---|---|
| `bi_spc_series` | `board_code`, `metric_name` | CL/UCL/LCL, `mr_bar`, `mr_ucl = 3.267·mr_bar`, LSL/USL, rules as non-null booleans, `signal_rule` (`Rule 1`, `Rule 2-4`, `In control`, `No limits`), `signal_severity` 2/1/0 |
| `bi_timeline_hourly` | `line_code`, `reflow_hour_utc` | boards, inspected, failed, `defect_pct`, `completeness_pct`, fan mean and min, recipe labels, batch codes, `has_quarantined_batch`, peak rule-1 n and signal %, maintenance codes and types, `has_maintenance` |
| `bi_batch_qc_summary` | `line_code`, `batch_code` | boards, inspected, fails, `defect_pct`, paste defects, mean void, first and last use, `lines_using_batch`, `is_shared`, `current_status`, `is_quarantined` |
| `bi_capability_windows` | `line_code`, `product_code`, `metric_name`, `window_seq` | `window_label`, `recipe_label`, `capability_band` (`< 1.00`, `1.00-1.33`, `≥ 1.33`, `n too small`) |
| `bi_incident_evidence` | `evidence_id` | incident label, triggers, status, window; `category_label`, `row_type`, display texts, `minutes_to_onset`, `onset_timing` |
| `bi_data_quality_summary` | `source`, `check_name` | `status` (`clean`, `issue`, `info`), newest recorded dbt run (the previous run while dbt builds it) |

- Tests: the grain (`unique_combination`, or `unique` on `evidence_id`); `not_null` on keys and labels; `accepted_values` on every label column above; `relationships` from `line_code` to `dim_line`, and from `bi_incident_evidence.incident_id` to `mart_incident`. 66 data tests in all.
- **Verified** (`smoke_e2e`, check `Power BI tables (gold.bi_*)`):
  - no `uuid` or `timestamptz` column;
  - row counts reconcile with `spc_points`, the board total, `mart_qc_completeness`, `mart_capability`, `mart_incident_evidence` and `mart_data_quality`;
  - on `full`: 28,800 / 240 / 18 / 24 / 114 / 19 rows.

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

Built in Phase 2 Step 2. `fct_board_reflow` and `fct_qc_inspection` are dbt `incremental` models: `incremental_strategy='delete+insert'`, a unique index on the key, `on_schema_change='fail'`.

**Watermark.** `max(_loaded_at)` of the target table (`-infinity` when it is empty). A fact's `_loaded_at` is the latest Bronze load time of its inputs:
- `greatest(MES, telemetry)` for a board;
- `greatest(inspection, board MES)` for an inspection.

The watermark is **load time**, not business time, so a record of any lateness is picked up.

**Touched rows** are recomputed completely by the same query as a full build (delete by key, then insert):

| Fact (key) | Touched when a Silver row newer than the watermark is |
|---|---|
| `fct_board_reflow` (`board_id`) | the board's MES row (`stg_mes_production`); its telemetry (`int_board_thermal_metrics`); a change in `stg_recipe_history` or `stg_erp_material_batch_history` for the board's recipe or batch with business time ≤ the board's reflow start, because it can move the board's SCD2 version |
| `fct_qc_inspection` (`inspection_id`) | the inspection itself; its board's MES row (fills `line_code` when QC landed before MES) |

- **Deletes.** A post-hook removes fact rows whose key has left current state (soft delete), because `delete+insert` only replaces keys that are in the new batch.
- **Why the watermark is safe.**
  - The loader writes one file per transaction, one file after another, and the DAG runs dbt only after the loader finishes. Every new Bronze row therefore has a `_loaded_at` above everything the previous run saw.
  - A watermark that is too low only causes recomputation. That happens when the last load was a dimension change, which does not raise a fact's `_loaded_at`.
  - A manual loader run during `dbt build` breaks this, which is why the DAG must be paused first.
- **Proof.**
  - dbt unit tests `fct_qc_inspection_incr_late_rows` and `fct_board_reflow_incr_late_recipe_change`;
  - `smoke_e2e.py` check `incremental = full rebuild`: `EXCEPT ALL` both ways against the compiled `--full-refresh` SQL returns 0 rows.
- **Small marts are rebuilt in full:** `spc_points`, `mart_capability`, `mart_qc_completeness`, `mart_incident`, `mart_incident_evidence`, the `bi_*` tables. `spc_limits` stays frozen (insert-only).
- **Lateness** = `received_at_utc - inspected_at_utc` in simulated minutes (`lateness_min`). `is_late` = `lateness_min > var('late_qc_threshold_min')`, which is 60 (proposed). On-time records arrive after 1 minute, injected late ones after 2-12 hours.

**`completeness_pct`** (`gold.mart_qc_completeness`)
- Grain: one row per `line_code`, `product_code` and `reflow_hour_utc`, the simulated UTC hour of the boards' reflow start. Only hours with boards appear, so the denominator is never 0.
- Formula: `completeness_pct = round(100 * boards_inspected / boards_reflowed, 2)`.
  - `boards_reflowed`: current boards in `fct_board_reflow`.
  - `boards_inspected`: those with at least one current inspection in `fct_qc_inspection`. A board counts once, however many inspections it has.
- Also: `boards_inspected_late` (a late inspection) and `boards_failed` (a FAIL result).
- **A window** (the dashboard hover, an incident window) is `100 * Σ boards_inspected / Σ boards_reflowed`, never an average of hourly percentages.

Edge cases:
- **The newest 15 simulated minutes** have no QC yet by design (inspection follows reflow), so the newest hour reads below 100 % while data is streaming.
- **Held or not-yet-arrived late records** lower the value until they land. With them held, `smoke` has 1371/1440 boards inspected (95.21 %) and `full` 6852/7200 (95.17 %).
- **Soft-deleted** boards and inspections are excluded, because both facts hold current state only.
- **A QC row whose board is unknown** is not counted. The relationships test on `fct_qc_inspection.board_id` reports it.

### Data quality (`mart_data_quality`)

Built in Phase 2 Step 3, from Bronze, Silver and Gold only (never ground truth), rebuilt in full each run.
- Grain: one row per `source` (the 6 lake sources) and `check_name`, 19 rows.
- Columns: `source, check_name, check_description, observed_n, total_n, pct, last_business_utc, last_loaded_at`, where `pct = round(100 * observed_n / total_n, 2)`.
- `observed_n` counts rows with the issue. Two checks differ: `completeness` counts boards inspected, and `freshness` has no count.

| Check | Sources | observed_n / total_n |
|---|---|---|
| `duplicate_rows` | all 6 | Bronze rows − distinct Silver rows (`stg_telemetry` samples, `stg_<t>_history` changes) / Bronze rows. Both producer duplicates and sink redeliveries |
| `freshness` | all 6 | – / Bronze rows. `last_loaded_at` = newest Bronze `_loaded_at` (wall clock). `last_business_utc` = newest business time in Silver (simulated): the lake partition column, so `received_at_utc` for QC |
| `null_board_temp_c`, `null_fan_rpm` | telemetry | null samples / samples |
| `unreliable_boards` | mes_production | `not is_reliable` / boards in `fct_board_reflow` |
| `null_void_pct`, `late_records` | qc_inspection | null `void_pct` / `is_late` of current inspections |
| `completeness` | qc_inspection | Σ `boards_inspected` / Σ `boards_reflowed` of `mart_qc_completeness` |
| `null_supplier` | erp_material_batch | null supplier / current batches |

- **Freshness age** (`now() - last_loaded_at`) is computed at query time by `services.gold.fetch_data_quality`, so a stalled pipeline shows a growing age even though the mart is not rebuilt.
- **Verified** on `smoke` and `full`: every count equals `ground_truth.yaml` (`smoke_e2e.py`, check `data quality mart`).
  - `full`: 23,913 telemetry duplicates (1.97 % of Bronze), nulls 12,075 / 11,841 / 66 / 0, 348 late, completeness 7200/7200, 0 unreliable boards.

### dbt test run audit (`audit.dbt_test_run`, `mart_dbt_test_run`)

Built in Phase 2 Step 3 with dbt hooks (`dbt/macros/dbt_test_audit.sql`). No model owns the table.

**Hooks**
- `on-run-start` (`create_dbt_test_audit`, for `build`, `run`, `test`): `create schema if not exists audit` and `create table if not exists audit.dbt_test_run`.
- `on-run-end` (`record_dbt_test_run(results)`, for `build` and `test` only): inserts one row per run.
- `compile` and `docs generate` record nothing, so `smoke_e2e`'s compile and the docs build leave no rows.
- The hook runs even when nodes fail, so red runs are recorded (proved by a deliberately failing unique test: `status fail`, `failed_tests {"fail: unique_dim_line_line_code (1)"}`).

| Column | Meaning |
|---|---|
| `invocation_id` (PK) | dbt's run id |
| `dag_run_id` | `AIRFLOW_CTX_DAG_RUN_ID` (BashOperator exports it); null outside Airflow |
| `command` | `build` or `test` |
| `started_at`, `finished_at` | wall clock: `run_started_at` and the insert time |
| `status` | `fail` if a test failed or errored or any other node errored; `warn` if a test warned; else `pass` |
| `tests_total`, `tests_pass`, `tests_warn`, `tests_fail`, `tests_error`, `tests_skipped` | data and unit tests by status |
| `nodes_error` | models, seeds and other non-test nodes in error |
| `failed_tests` | `text[]` of `"<status>: <name> (<failing rows>)"` for each test that did not pass |

- **Text values are SQL-quoted in the macro.** They come only from dbt node names and the Airflow run id.
- **No retention:** about 288 rows a day at a 5-minute schedule.
- **`gold.mart_dbt_test_run`** is a view over it, with `elapsed_s` added, so the dashboard reads Gold only. A run's own row appears once that run ends.
- **Tests:** `unique` and `not_null` on `invocation_id`, `accepted_values` on `status`.
- A full `dbt build` currently records 283 tests (269 data, 14 unit).

### Seeds

In `dbt/seeds/`, loaded into `gold`: `dim_line`, `dim_product`, `spec_limits` (product, metric, LSL, USL, unit; ramp rate has USL only), `spc_baseline` (line, product, start, end: h0-8 for both presets).

## Integrity checks

- dbt tests (`dbt build` runs 321 nodes: 4 seeds, 32 models (3 incremental, 28 tables, 1 view), 269 data tests, 14 unit tests, 2 project hooks; the Power BI step added the 6 `bi_*` tables and their 66 tests; Phase 3 added `mart_incident`, `mart_incident_evidence`, their key, value and relationship tests, 2 incident unit tests and the singular test `assert_every_incident_has_evidence_for_every_line`; Step 8 added `mart_capability`, `fct_maintenance_event`, their key and relationship tests, 2 capability unit tests and the singular test `assert_capability_cpk_not_above_cp`; Phase 2 Step 2 added `mart_qc_completeness`, `is_late` and 3 unit tests: two incremental, one completeness; Step 3 added `mart_data_quality`, `mart_dbt_test_run` and their tests): `not_null` and `unique` on keys and business codes, `relationships` for every logical reference (telemetry → MES is the singular test `assert_telemetry_has_mes_board`, scoped to the MES complete-through watermark, because while streaming telemetry can land before its MES row), accepted values for statuses, results, `op` and metric names, SCD2 overlap and single current version, dedup effectiveness (`unique_combination` on `id`, `_source_lsn`), no hard-delete events. Custom generic tests live in `dbt/tests/generic/`; no dbt packages are used.
- **Schema check** (`scripts/check_schema.py`, `smt_trace.common.schema_check`): fails **only** if a `FOREIGN KEY` exists in a project schema (OLTP `public`; DWH `bronze`, `silver`, `gold`, `audit`). Airflow's metadata database is not checked.

```sql
select conrelid::regclass, conname
from pg_constraint
where contype = 'f'
  and connamespace::regnamespace::text in ('public', 'bronze', 'silver', 'gold', 'audit');
-- must return no rows
```
