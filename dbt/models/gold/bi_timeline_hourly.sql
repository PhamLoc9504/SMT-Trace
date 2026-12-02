-- Power BI: the root-cause timeline per line and simulated reflow hour. QC and completeness
-- (mart_qc_completeness), oven fan speed, recipe and batches in use, peak-temperature SPC signals
-- and maintenance starting in the hour, in one flat row.
with boards as (
    select
        f.line_code,
        f.product_code,
        date_trunc('hour', f.reflow_start_utc, 'UTC') as hour_utc,
        count(*) as boards,
        avg(f.mean_fan_rpm) as mean_fan_rpm,
        min(f.mean_fan_rpm) as min_fan_rpm,
        max(f.recipe_version) as recipe_version,
        string_agg(
            distinct {{ bi_recipe_label('f.recipe_version', 'f.peak_setpoint_c') }}, ', '
        ) as recipe_labels,
        string_agg(distinct f.batch_code, ', ') as batch_codes,
        coalesce(bool_or(d.status = 'QUARANTINED'), false) as has_quarantined_batch
    from {{ ref('fct_board_reflow') }} as f
    left join {{ ref('dim_material_batch') }} as d
        on f.material_batch_id = d.material_batch_id
        and d.is_current
    group by 1, 2, 3
),

peak as (
    select
        line_code,
        product_code,
        date_trunc('hour', reflow_start_utc, 'UTC') as hour_utc,
        count(*) filter (where rule_1) as peak_rule_1_n,
        100.0 * avg(is_signal::int) as peak_signal_pct
    from {{ ref('spc_points') }}
    where metric_name = 'peak_temp_c'
    group by 1, 2, 3
),

maintenance as (
    select
        line_code,
        date_trunc('hour', started_at_utc, 'UTC') as hour_utc,
        string_agg(maintenance_code, ', ' order by started_at_utc) as maintenance_codes,
        string_agg(event_type, ', ' order by started_at_utc) as maintenance_types
    from {{ ref('fct_maintenance_event') }}
    group by 1, 2
)

select
    b.line_code,
    l.line_name,
    b.product_code,
    {{ bi_utc('b.hour_utc') }} as reflow_hour_utc,
    {{ bi_sim_hour('b.hour_utc', 's.baseline_start_utc') }} as sim_hour,
    b.boards,
    coalesce(q.boards_inspected, 0) as boards_inspected,
    coalesce(q.boards_failed, 0) as boards_failed,
    round(100.0 * q.boards_failed / nullif(q.boards_inspected, 0), 2)::double precision
        as defect_pct,
    q.completeness_pct::double precision as completeness_pct,
    round(b.mean_fan_rpm::numeric, 1)::double precision as mean_fan_rpm,
    b.min_fan_rpm,
    b.recipe_version,
    b.recipe_labels,
    b.batch_codes,
    b.has_quarantined_batch,
    coalesce(p.peak_rule_1_n, 0) as peak_rule_1_n,
    round(p.peak_signal_pct::numeric, 2)::double precision as peak_signal_pct,
    m.maintenance_codes,
    m.maintenance_types,
    m.maintenance_codes is not null as has_maintenance
from boards as b
left join {{ ref('mart_qc_completeness') }} as q
    on b.line_code = q.line_code
    and b.product_code = q.product_code
    and b.hour_utc = q.reflow_hour_utc
left join peak as p
    on b.line_code = p.line_code
    and b.product_code = p.product_code
    and b.hour_utc = p.hour_utc
left join maintenance as m
    on b.line_code = m.line_code
    and b.hour_utc = m.hour_utc
left join {{ ref('dim_line') }} as l
    on b.line_code = l.line_code
left join {{ ref('spc_baseline') }} as s
    on b.line_code = s.line_code
    and b.product_code = s.product_code
