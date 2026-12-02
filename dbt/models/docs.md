{% docs __overview__ %}
# SMT-Trace warehouse

Investigation warehouse for two simulated PCB reflow lines, `SMT-02` and `SMT-03`, both building
product `PCB-X72` with SAC305 solder paste.

## Data flow

1. The simulator writes 5 OLTP tables in PostgreSQL and sends oven telemetry to Kafka.
2. Debezium captures every OLTP change (`pgoutput`, `REPLICA IDENTITY FULL`) into Kafka.
3. `lake-sink` writes the raw Kafka messages as Parquet files on RustFS.
4. `smt_trace.loader` copies new lake files into **Bronze** (raw `payload` jsonb), idempotent by a file manifest.
5. dbt builds **Silver** (typed, deduplicated, UTC) and **Gold** (SCD2 dimensions, facts, SPC).

## Layers

- **Bronze** (`bronze`): one table per lake source, one row per Kafka message, unparsed.
- **Silver** (`silver`): `stg_<table>_history` keeps every distinct CDC change; `stg_<table>` is the current state; `stg_telemetry` is one row per sample; `int_board_thermal_metrics` is one row per board.
- **Gold** (`gold`): `dim_recipe` and `dim_material_batch` (SCD2), `fct_board_reflow`, `fct_qc_inspection`, `fct_maintenance_event`, `spc_limits`, `spc_points`, `mart_capability` (Cp/Cpk per line, metric and recipe window), `mart_qc_completeness`, `mart_data_quality`, `mart_dbt_test_run`, `mart_incident` (incidents detected from SPC rule clusters and a QC p-chart) and `mart_incident_evidence` (baseline vs incident per line, the only rows the report may cite), the Power BI tables `bi_*` (flat, labelled, UTC timestamps without time zone, codes only), plus seeds `dim_line`, `dim_product`, `spec_limits`, `spc_baseline`.

## Rules worth knowing

- **Two clocks.** Business columns (`*_utc`) hold simulated time. `_loaded_at` and `_computed_at` hold wall-clock time. Business logic uses simulated time only.
- **Time zones.** MES and QC store plant time (UTC+8, `*_local`); Silver converts every business time to UTC with the macro `business_ts`.
- **Keys.** Join on UUID ids; display readable codes (`board_code`, `recipe_code`, `batch_code`).
- **Soft delete.** Rows flagged `is_delete` leave current state and facts; they come back if un-deleted. A hard delete event (`op = 'd'`) fails the `no_hard_deletes` test.
- **SCD2** versions come from the CDC history with `lead()`, not `dbt snapshot`. A fact row joins the version valid at the board's reflow time.
- **SPC** is one I-MR point per reliable board and metric. Limits are frozen from the baseline window and stay in force across recipe changes.
- **No foreign keys.** Relationships are enforced by dbt tests.
- Spec limits are illustrative SAC305 values, not values mandated by IPC-7530.
{% enddocs %}


{# Warehouse metadata #}

{% docs col_source_lsn %}
PostgreSQL log sequence number of the source change (Debezium `source.lsn`). Orders the changes of one id.
{% enddocs %}

{% docs col_loaded_at %}
Wall-clock time the row was loaded into Bronze (latest contributing load in derived models). Pipeline time, not business time.
{% enddocs %}

{% docs col_op %}
Debezium operation: `c` insert, `u` update, `r` snapshot read, `d` hard delete (a rule violation).
{% enddocs %}

{% docs col_is_deleted %}
True when this change soft-deletes the row (`is_delete`) or is a hard delete event.
{% enddocs %}

{% docs col_kafka_offset %}
Kafka offset of the message. Used to keep the earliest copy of a duplicate, and by `int_lake_offset_prefix` to prove that data is complete.
{% enddocs %}

{% docs col_payload %}
The Kafka message as received: a Debezium envelope (`before`, `after`, `op`, `source.lsn`, ...) for CDC tables, the telemetry message for telemetry.
{% enddocs %}

{% docs col_file_key %}
Lake object the row was loaded from. The load manifest is keyed on it.
{% enddocs %}

{% docs col_kafka_topic %}
Kafka topic the message came from.
{% enddocs %}

{% docs col_kafka_partition %}
Kafka partition the message came from.
{% enddocs %}


{# Shared business columns #}

{% docs col_id %}
UUID of the source row, deterministic from the simulator seed. Use it for joins.
{% enddocs %}

{% docs col_board_id %}
UUID of the board (`mes_production.id`).
{% enddocs %}

{% docs col_board_code %}
Readable board code, e.g. `X72-SMT03-000001`.
{% enddocs %}

{% docs col_work_order_code %}
Work order the board was built under.
{% enddocs %}

{% docs col_line_code %}
Production line code (`SMT-02`, `SMT-03`), see `dim_line`.
{% enddocs %}

{% docs col_product_code %}
Product code (`PCB-X72`), see `dim_product`.
{% enddocs %}

{% docs col_reflow_start_utc %}
Simulated time the board entered the reflow oven, in UTC (source: plant time UTC+8).
{% enddocs %}

{% docs col_recipe_id %}
UUID of the recipe (one recipe row per line and product).
{% enddocs %}

{% docs col_recipe_code %}
Readable recipe code, e.g. `RCP-X72-SMT03`.
{% enddocs %}

{% docs col_recipe_version %}
Recipe version number; incremented on every recipe change.
{% enddocs %}

{% docs col_peak_setpoint_c %}
Peak zone setpoint of the recipe, in °C.
{% enddocs %}

{% docs col_soak_setpoint_c %}
Soak zone setpoint of the recipe, in °C.
{% enddocs %}

{% docs col_conveyor_speed_cm_min %}
Conveyor speed of the recipe, in cm/min.
{% enddocs %}

{% docs col_changed_by %}
Engineer who made the recipe change (nullable).
{% enddocs %}

{% docs col_effective_at_utc %}
Simulated time the recipe version took effect, in UTC.
{% enddocs %}

{% docs col_material_batch_id %}
UUID of the solder paste batch.
{% enddocs %}

{% docs col_batch_code %}
Readable material batch code, e.g. `SP-0001`.
{% enddocs %}

{% docs col_material_type %}
Material type of the batch (solder paste).
{% enddocs %}

{% docs col_supplier %}
Supplier of the batch (nullable).
{% enddocs %}

{% docs col_batch_status %}
Batch status: `RELEASED`, `IN_USE`, `CONSUMED` or `QUARANTINED`.
{% enddocs %}

{% docs col_received_at_utc_batch %}
Simulated time the batch was received, in UTC.
{% enddocs %}

{% docs col_status_changed_at_utc %}
Simulated time of the latest status change, in UTC.
{% enddocs %}

{% docs col_inspection_code %}
Readable QC inspection code, e.g. `QC-X72-SMT03-000001-1`.
{% enddocs %}

{% docs col_result %}
QC result: `PASS` or `FAIL`.
{% enddocs %}

{% docs col_defect_code %}
Defect code for a failed inspection (nullable).
{% enddocs %}

{% docs col_void_pct %}
Measured solder void percentage (nullable).
{% enddocs %}

{% docs col_inspected_at_utc %}
Simulated time of the inspection, in UTC (source: plant time UTC+8).
{% enddocs %}

{% docs col_received_at_utc_qc %}
Simulated time the QC record reached the system, in UTC (source: plant time UTC+8). Later than `inspected_at_utc` for late records.
{% enddocs %}

{% docs col_maintenance_code %}
Readable maintenance event code, e.g. `MNT-SMT02-0001`.
{% enddocs %}

{% docs col_equipment_code %}
Equipment the maintenance event concerns.
{% enddocs %}

{% docs col_event_type %}
Kind of maintenance event.
{% enddocs %}

{% docs col_description %}
Free-text note of the maintenance event (nullable).
{% enddocs %}

{% docs col_started_at_utc %}
Simulated start of the maintenance event, in UTC.
{% enddocs %}

{% docs col_ended_at_utc %}
Simulated end of the maintenance event, in UTC (null while open).
{% enddocs %}

{% docs col_recorded_at_utc %}
Simulated time of the latest write to the maintenance record, in UTC.
{% enddocs %}


{# Board thermal metrics #}

{% docs col_sample_count %}
Number of telemetry samples for the board (0 when no telemetry arrived).
{% enddocs %}

{% docs col_temp_null_count %}
Number of samples with a null board temperature.
{% enddocs %}

{% docs col_missing_temp_pct %}
Share of samples with a null temperature, in percent.
{% enddocs %}

{% docs col_peak_temp_c %}
Maximum board temperature, in °C.
{% enddocs %}

{% docs col_tal_s %}
Time at or above liquidus (217 °C), in seconds. Each non-null sample covers the time until the next one.
{% enddocs %}

{% docs col_soak_time_s %}
Seconds from first reaching 150 °C to first reaching 200 °C.
{% enddocs %}

{% docs col_ramp_rate_c_per_s %}
Steepest heating rate: maximum of (T(t+10 s) - T(t)) / 10 with both samples at or before the peak, in °C/s.
{% enddocs %}

{% docs col_mean_fan_rpm %}
Mean oven fan speed over the board's non-null `fan_rpm` samples, in rpm (1 decimal). An equipment signal, not an SPC metric; null without fan samples.
{% enddocs %}


{# SCD2 #}

{% docs col_recipe_version_key %}
Surrogate key of the recipe version: `md5(recipe_id || '|' || _source_lsn)`.
{% enddocs %}

{% docs col_batch_version_key %}
Surrogate key of the batch version: `md5(material_batch_id || '|' || _source_lsn)`.
{% enddocs %}

{% docs col_valid_from_utc %}
Simulated time this version became valid, in UTC (inclusive).
{% enddocs %}

{% docs col_valid_to_utc %}
Simulated time the next change replaced or deleted this version, in UTC (exclusive); null while current.
{% enddocs %}

{% docs col_is_current %}
True when `valid_to_utc` is null.
{% enddocs %}


{# SPC #}

{% docs col_metric_name %}
SPC metric: `peak_temp_c`, `tal_s`, `soak_time_s` or `ramp_rate_c_per_s`.
{% enddocs %}

{% docs col_baseline_start_utc %}
Start of the baseline window, in simulated UTC (inclusive).
{% enddocs %}

{% docs col_baseline_end_utc %}
End of the baseline window, in simulated UTC (exclusive).
{% enddocs %}

{% docs col_center %}
Center line: mean of the metric over the baseline window.
{% enddocs %}

{% docs col_sigma %}
Estimated sigma: `mr_bar / 1.128`.
{% enddocs %}

{% docs col_ucl %}
Upper control limit: `center + 3 * sigma`.
{% enddocs %}

{% docs col_lcl %}
Lower control limit: `center - 3 * sigma`.
{% enddocs %}


{# Capability (mart_capability) #}

{% docs col_window_seq %}
Recipe window number per product, 1 = earliest. A new window starts at every recipe change of the product on any line (`dim_recipe.valid_from_utc`), so all lines share the same windows.
{% enddocs %}

{% docs col_window_start_utc %}
Start of the recipe window, simulated UTC (inclusive).
{% enddocs %}

{% docs col_window_end_utc %}
End of the recipe window, simulated UTC (exclusive); null while the window is still open.
{% enddocs %}

{% docs col_cp %}
Potential capability `(USL - LSL) / (6 * sigma)`, 3 decimals. Null for a one-sided metric or below the minimum sample size.
{% enddocs %}

{% docs col_cpu %}
Upper capability `(USL - mean) / (3 * sigma)`, 3 decimals. Negative when the mean is above the USL.
{% enddocs %}

{% docs col_cpl %}
Lower capability `(mean - LSL) / (3 * sigma)`, 3 decimals. Null for a one-sided metric.
{% enddocs %}

{% docs col_cpk %}
Actual capability `min(Cpu, Cpl)` (Cpu alone for a one-sided metric), 3 decimals. Null below the minimum sample size. Spec limits are illustrative, not mandated by IPC-7530.
{% enddocs %}
