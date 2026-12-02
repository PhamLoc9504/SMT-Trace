-- Data quality per source and check, from Bronze, Silver and Gold only (never ground truth).
-- observed_n / total_n is the share with the issue, except `completeness` (boards inspected of
-- boards reflowed) and `freshness` (no count: the newest business time in Silver, simulated, and
-- the newest Bronze load, wall clock). Load ages are computed at query time, not here.
-- Rebuilt in full each run.
with bronze as (
    {% for source_table in ['telemetry', 'mes_production', 'qc_inspection', 'recipe',
                            'erp_material_batch', 'maintenance_log'] %}
    select
        '{{ source_table }}' as source,
        count(*) as bronze_rows,
        max(_loaded_at) as last_loaded_at
    from {{ source('bronze', source_table) }}
    {{ 'union all' if not loop.last }}
    {% endfor %}
),

-- Distinct rows Silver keeps (samples, or distinct CDC changes) and the newest business time:
-- the column the lake sink partitions by.
silver as (
    select 'telemetry' as source, count(*) as silver_rows, max(sample_ts_utc) as last_business_utc
    from {{ ref('stg_telemetry') }}
    union all
    select 'mes_production', count(*), max(reflow_start_utc)
    from {{ ref('stg_mes_production_history') }}
    union all
    select 'qc_inspection', count(*), max(received_at_utc)
    from {{ ref('stg_qc_inspection_history') }}
    union all
    select 'recipe', count(*), max(effective_at_utc)
    from {{ ref('stg_recipe_history') }}
    union all
    select 'erp_material_batch', count(*), max(status_changed_at_utc)
    from {{ ref('stg_erp_material_batch_history') }}
    union all
    select 'maintenance_log', count(*), max(recorded_at_utc)
    from {{ ref('stg_maintenance_log_history') }}
),

sources as (
    select b.source, b.bronze_rows, s.silver_rows, b.last_loaded_at, s.last_business_utc
    from bronze as b
    inner join silver as s
        on b.source = s.source
),

checks as (
    select
        source,
        'duplicate_rows' as check_name,
        'Bronze rows that Silver dropped as copies of a kept message or change '
        || '(producer duplicates and sink redeliveries), of all Bronze rows' as check_description,
        bronze_rows - silver_rows as observed_n,
        bronze_rows as total_n,
        null::timestamptz as last_business_utc,
        null::timestamptz as last_loaded_at
    from sources
    union all
    select
        source,
        'freshness',
        'Newest business time in Silver (simulated) and newest Bronze load (wall clock)',
        null,
        bronze_rows,
        last_business_utc,
        last_loaded_at
    from sources
    union all
    select
        'telemetry',
        'null_board_temp_c',
        'Telemetry samples without a board temperature (kept as null, never filled)',
        count(*) filter (where board_temp_c is null),
        count(*),
        null,
        null
    from {{ ref('stg_telemetry') }}
    union all
    select
        'telemetry',
        'null_fan_rpm',
        'Telemetry samples without a fan speed (kept as null)',
        count(*) filter (where fan_rpm is null),
        count(*),
        null,
        null
    from {{ ref('stg_telemetry') }}
    union all
    select
        'mes_production',
        'unreliable_boards',
        'Boards without telemetry or with more than 5 % of temperatures missing (not in SPC)',
        count(*) filter (where not is_reliable),
        count(*),
        null,
        null
    from {{ ref('fct_board_reflow') }}
    union all
    select
        'qc_inspection',
        'null_void_pct',
        'Current QC inspections without a void percentage (kept as null)',
        count(*) filter (where void_pct is null),
        count(*),
        null,
        null
    from {{ ref('fct_qc_inspection') }}
    union all
    select
        'qc_inspection',
        'late_records',
        'Current QC inspections received more than '
        || '{{ var("late_qc_threshold_min") }} simulated minutes after the inspection',
        count(*) filter (where is_late),
        count(*),
        null,
        null
    from {{ ref('fct_qc_inspection') }}
    union all
    select
        'qc_inspection',
        'completeness',
        'Reflowed boards that already have a QC result (completeness_pct over all hours)',
        coalesce(sum(boards_inspected), 0),
        coalesce(sum(boards_reflowed), 0),
        null,
        null
    from {{ ref('mart_qc_completeness') }}
    union all
    select
        'erp_material_batch',
        'null_supplier',
        'Current material batches without a supplier (kept as null)',
        count(*) filter (where supplier is null),
        count(*),
        null,
        null
    from {{ ref('stg_erp_material_batch') }}
)

select
    source,
    check_name,
    check_description,
    observed_n::bigint as observed_n,
    total_n::bigint as total_n,
    round(100.0 * observed_n / nullif(total_n, 0), 2) as pct,
    last_business_utc,
    last_loaded_at
from checks
