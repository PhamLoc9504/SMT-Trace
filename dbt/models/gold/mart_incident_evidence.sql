-- Evidence per incident in long format: one row per incident, line of the incident's product and
-- item (spc-and-evidence.md). Every line of the product is compared, so the control line sits
-- next to the affected one. Observations only, no verdicts; codes, never UUIDs.
--   metric rows: baseline window (spc_baseline seed) against the incident window [start, end);
--   factor rows: recipe versions, batches and maintenance that start on the line from
--                `incident_factor_lookback_min` before the start until the end; incident_value is
--                the minutes from the incident start (negative = before the onset).
-- scope is `affected` when the line has an incident of its own overlapping this window.
{% set lookback = "interval '" ~ var('incident_factor_lookback_min') ~ " minutes'" %}

with frame as (
    select
        i.incident_id,
        i.product_code,
        s.line_code,
        case
            when exists (
                select 1
                from {{ ref('mart_incident') }} as o
                where o.line_code = s.line_code
                  and o.product_code = i.product_code
                  and o.window_start_utc <= i.window_end_utc
                  and o.window_end_utc >= i.window_start_utc
            ) then 'affected'
            else 'control'
        end as scope,
        s.baseline_start_utc,
        s.baseline_end_utc,
        i.window_start_utc,
        i.window_end_utc
    from {{ ref('mart_incident') }} as i
    inner join {{ ref('spc_baseline') }} as s
        on i.product_code = s.product_code
),

-- QC coverage of the line in the window's reflow hours: sum the counts, never average the
-- percentages.
completeness as (
    select
        f.incident_id,
        f.line_code,
        round(100.0 * sum(c.boards_inspected) / nullif(sum(c.boards_reflowed), 0), 2)::double precision
            as completeness_pct
    from frame as f
    inner join {{ ref('mart_qc_completeness') }} as c
        on f.line_code = c.line_code
        and f.product_code = c.product_code
        and c.reflow_hour_utc > f.window_start_utc - interval '1 hour'
        and c.reflow_hour_utc < f.window_end_utc
    group by f.incident_id, f.line_code
),

process_metrics as (
    select
        f.incident_id,
        f.line_code,
        l.metric_name,
        l.unit
    from frame as f
    inner join {{ ref('spec_limits') }} as l
        on f.product_code = l.product_code
),

process_stats as (
    select
        m.incident_id,
        m.line_code,
        m.metric_name,
        m.unit,
        avg(p.value) filter (where p.in_baseline) as baseline_mean,
        avg(p.value) filter (where p.in_window) as incident_mean,
        100.0 * avg(p.is_signal::int) filter (where p.in_baseline) as baseline_signal_pct,
        100.0 * avg(p.is_signal::int) filter (where p.in_window) as incident_signal_pct,
        count(p.value) filter (where p.in_baseline) as baseline_n,
        count(p.value) filter (where p.in_window) as incident_n
    from process_metrics as m
    inner join frame as f
        on m.incident_id = f.incident_id
        and m.line_code = f.line_code
    left join lateral (
        select
            sp.value,
            sp.is_signal,
            sp.reflow_start_utc >= f.baseline_start_utc
            and sp.reflow_start_utc < f.baseline_end_utc as in_baseline,
            sp.reflow_start_utc >= f.window_start_utc
            and sp.reflow_start_utc < f.window_end_utc as in_window
        from {{ ref('spc_points') }} as sp
        where sp.line_code = f.line_code
          and sp.product_code = f.product_code
          and sp.metric_name = m.metric_name
          and (
              (sp.reflow_start_utc >= f.baseline_start_utc and sp.reflow_start_utc < f.baseline_end_utc)
              or (sp.reflow_start_utc >= f.window_start_utc and sp.reflow_start_utc < f.window_end_utc)
          )
    ) as p on true
    group by m.incident_id, m.line_code, m.metric_name, m.unit
),

fan_stats as (
    select
        f.incident_id,
        f.line_code,
        avg(b.mean_fan_rpm) filter (where b.in_baseline) as baseline_mean,
        avg(b.mean_fan_rpm) filter (where b.in_window) as incident_mean,
        count(b.mean_fan_rpm) filter (where b.in_baseline) as baseline_n,
        count(b.mean_fan_rpm) filter (where b.in_window) as incident_n
    from frame as f
    left join lateral (
        select
            r.mean_fan_rpm,
            r.reflow_start_utc >= f.baseline_start_utc
            and r.reflow_start_utc < f.baseline_end_utc as in_baseline,
            r.reflow_start_utc >= f.window_start_utc
            and r.reflow_start_utc < f.window_end_utc as in_window
        from {{ ref('fct_board_reflow') }} as r
        where r.line_code = f.line_code
          and r.product_code = f.product_code
    ) as b on true
    group by f.incident_id, f.line_code
),

-- QC by the board's reflow time (not the inspection time).
qc as (
    select
        f.incident_id,
        f.line_code,
        q.result,
        q.defect_code,
        q.void_pct,
        b.reflow_start_utc >= f.baseline_start_utc
        and b.reflow_start_utc < f.baseline_end_utc as in_baseline,
        b.reflow_start_utc >= f.window_start_utc
        and b.reflow_start_utc < f.window_end_utc as in_window
    from frame as f
    inner join {{ ref('fct_board_reflow') }} as b
        on b.line_code = f.line_code
        and b.product_code = f.product_code
    inner join {{ ref('fct_qc_inspection') }} as q
        on q.board_id = b.board_id
),

qc_stats as (
    select
        f.incident_id,
        f.line_code,
        100.0 * avg((q.result = 'FAIL')::int) filter (where q.in_baseline) as baseline_defect_pct,
        100.0 * avg((q.result = 'FAIL')::int) filter (where q.in_window) as incident_defect_pct,
        count(q.result) filter (where q.in_baseline) as baseline_inspected_n,
        count(q.result) filter (where q.in_window) as incident_inspected_n,
        avg(q.void_pct) filter (where q.in_baseline) as baseline_void_pct,
        avg(q.void_pct) filter (where q.in_window) as incident_void_pct,
        count(q.void_pct) filter (where q.in_baseline) as baseline_void_n,
        count(q.void_pct) filter (where q.in_window) as incident_void_n
    from frame as f
    left join qc as q
        on f.incident_id = q.incident_id
        and f.line_code = q.line_code
    group by f.incident_id, f.line_code
),

defect_codes as (
    select
        incident_id,
        line_code,
        period,
        defect_code,
        100.0 * count(*) / sum(count(*)) over (partition by incident_id, line_code, period)
            as share_pct,
        sum(count(*)) over (partition by incident_id, line_code, period) as fails_n,
        row_number() over (
            partition by incident_id, line_code, period order by count(*) desc, defect_code
        ) as rank_n
    from (
        select incident_id, line_code, defect_code, 'baseline' as period
        from qc
        where result = 'FAIL' and in_baseline
        union all
        select incident_id, line_code, defect_code, 'incident'
        from qc
        where result = 'FAIL' and in_window
    ) as fails
    group by incident_id, line_code, period, defect_code
),

metric_rows as (
    select
        incident_id, line_code, 'process' as category, metric_name, unit,
        baseline_mean as baseline_value, incident_mean as incident_value,
        null::text as baseline_text, null::text as incident_text, baseline_n, incident_n
    from process_stats
    union all
    select
        incident_id, line_code, 'process', metric_name || '_signal_pct', '%',
        baseline_signal_pct, incident_signal_pct, null, null, baseline_n, incident_n
    from process_stats
    union all
    select
        incident_id, line_code, 'equipment', 'mean_fan_rpm', 'rpm',
        baseline_mean, incident_mean, null, null, baseline_n, incident_n
    from fan_stats
    union all
    select
        incident_id, line_code, 'quality', 'defect_rate_pct', '%',
        baseline_defect_pct, incident_defect_pct, null, null,
        baseline_inspected_n, incident_inspected_n
    from qc_stats
    union all
    select
        incident_id, line_code, 'quality', 'mean_void_pct', '%',
        baseline_void_pct, incident_void_pct, null, null, baseline_void_n, incident_void_n
    from qc_stats
    union all
    select
        f.incident_id, f.line_code, 'quality', 'top_defect_code', '% of fails',
        b.share_pct, i.share_pct, b.defect_code, i.defect_code,
        coalesce(b.fails_n, 0), coalesce(i.fails_n, 0)
    from frame as f
    left join defect_codes as b
        on f.incident_id = b.incident_id
        and f.line_code = b.line_code
        and b.period = 'baseline'
        and b.rank_n = 1
    left join defect_codes as i
        on f.incident_id = i.incident_id
        and f.line_code = i.line_code
        and i.period = 'incident'
        and i.rank_n = 1
),

recipe_versions as (
    select
        line_code,
        product_code,
        recipe_version,
        peak_setpoint_c,
        valid_from_utc,
        lag(recipe_version) over by_recipe as previous_version,
        lag(peak_setpoint_c) over by_recipe as previous_setpoint_c
    from {{ ref('dim_recipe') }}
    window by_recipe as (partition by recipe_id order by valid_from_utc)
),

batch_starts as (
    select
        line_code,
        product_code,
        batch_code,
        material_batch_id,
        min(reflow_start_utc) as first_reflow_utc
    from {{ ref('fct_board_reflow') }}
    group by line_code, product_code, batch_code, material_batch_id
),

batch_usage as (
    select
        batch_starts.*,
        lag(batch_code) over (
            partition by line_code, product_code order by first_reflow_utc
        ) as previous_batch_code
    from batch_starts
),

factor_rows as (
    select
        f.incident_id,
        f.line_code,
        'recipe' as category,
        'v' || r.recipe_version as metric_name,
        r.valid_from_utc as started_at_utc,
        case
            when r.previous_version is not null
                then 'v' || r.previous_version || ' · ' || trim_scale(r.previous_setpoint_c) || ' °C'
        end as baseline_text,
        'v' || r.recipe_version || ' · ' || trim_scale(r.peak_setpoint_c) || ' °C' as incident_text
    from frame as f
    inner join recipe_versions as r
        on r.line_code = f.line_code
        and r.product_code = f.product_code
        and r.valid_from_utc >= f.window_start_utc - {{ lookback }}
        and r.valid_from_utc <= f.window_end_utc
    union all
    select
        f.incident_id,
        f.line_code,
        'material',
        u.batch_code,
        u.first_reflow_utc,
        u.previous_batch_code,
        d.status
    from frame as f
    inner join batch_usage as u
        on u.line_code = f.line_code
        and u.product_code = f.product_code
        and u.first_reflow_utc >= f.window_start_utc - {{ lookback }}
        and u.first_reflow_utc <= f.window_end_utc
    left join {{ ref('dim_material_batch') }} as d
        on u.material_batch_id = d.material_batch_id
        and d.is_current
    union all
    select
        f.incident_id,
        f.line_code,
        'maintenance',
        m.maintenance_code,
        m.started_at_utc,
        null,
        m.event_type || ' · ' || m.description
    from frame as f
    inner join {{ ref('fct_maintenance_event') }} as m
        on m.line_code = f.line_code
        and m.started_at_utc >= f.window_start_utc - {{ lookback }}
        and m.started_at_utc <= f.window_end_utc
),

rows_all as (
    select
        incident_id,
        line_code,
        category,
        metric_name,
        unit,
        round(baseline_value::numeric, 2)::double precision as baseline_value,
        round(incident_value::numeric, 2)::double precision as incident_value,
        round(incident_value::numeric, 2)::double precision
        - round(baseline_value::numeric, 2)::double precision as delta,
        baseline_text,
        incident_text,
        baseline_n::int as baseline_n,
        incident_n::int as incident_n
    from metric_rows
    union all
    select
        r.incident_id,
        r.line_code,
        r.category,
        r.metric_name,
        'min',
        null,
        round(extract(epoch from r.started_at_utc - f.window_start_utc) / 60.0)::double precision,
        null,
        r.baseline_text,
        r.incident_text,
        null,
        null
    from factor_rows as r
    inner join frame as f
        on r.incident_id = f.incident_id
        and r.line_code = f.line_code
)

select
    r.incident_id || ':' || r.category || ':' || r.metric_name || ':' || r.line_code
        as evidence_id,
    r.incident_id,
    r.line_code,
    f.scope,
    r.category,
    r.metric_name,
    r.unit,
    r.baseline_value,
    r.incident_value,
    round(r.delta::numeric, 2)::double precision as delta,
    r.baseline_text,
    r.incident_text,
    r.baseline_n,
    r.incident_n,
    f.baseline_start_utc,
    f.baseline_end_utc,
    f.window_start_utc,
    f.window_end_utc,
    c.completeness_pct,
    now() as _computed_at
from rows_all as r
inner join frame as f
    on r.incident_id = f.incident_id
    and r.line_code = f.line_code
left join completeness as c
    on r.incident_id = c.incident_id
    and r.line_code = c.line_code
