-- Process capability per line, product, metric and recipe window (spc-and-evidence.md).
-- Windows come from the data only: every recipe change of the product, on any line, starts a new
-- window, and every line is measured in every window. A line without a change in a window is then
-- the time-aligned control for the line that changed.
-- sigma is within-window: mean moving range / 1.128, the moving range restarting in each window.
-- Indices are null below var('capability_min_n') points (proposed 25). A one-sided metric (no LSL)
-- gets cp and cpl null and cpk = cpu, because least() ignores nulls.
with boundaries as (
    select distinct product_code, valid_from_utc as window_start_utc
    from {{ ref('dim_recipe') }}
),

windows as (
    select
        product_code,
        row_number() over (partition by product_code order by window_start_utc) as window_seq,
        window_start_utc,
        lead(window_start_utc) over (
            partition by product_code order by window_start_utc
        ) as window_end_utc
    from boundaries
),

-- The recipe version each line runs in each window. Windows start at every version start, so a
-- version covers whole windows.
line_windows as (
    select
        r.line_code,
        w.product_code,
        w.window_seq,
        w.window_start_utc,
        w.window_end_utc,
        r.recipe_version_key,
        r.recipe_code,
        r.recipe_version,
        r.peak_setpoint_c
    from windows as w
    inner join {{ ref('dim_recipe') }} as r
        on w.product_code = r.product_code
        and w.window_start_utc >= r.valid_from_utc
        and (r.valid_to_utc is null or w.window_start_utc < r.valid_to_utc)
),

points as (
    {{ board_metrics_long(ref('fct_board_reflow')) }}
),

windowed as (
    select
        lw.line_code,
        lw.product_code,
        lw.window_seq,
        lw.window_start_utc,
        lw.window_end_utc,
        lw.recipe_version_key,
        lw.recipe_code,
        lw.recipe_version,
        lw.peak_setpoint_c,
        p.metric_name,
        p.value,
        abs(p.value - lag(p.value) over (
            partition by lw.line_code, lw.product_code, p.metric_name, lw.window_seq
            order by p.reflow_start_utc, p.board_code
        )) as moving_range
    from points as p
    inner join line_windows as lw
        on p.line_code = lw.line_code
        and p.product_code = lw.product_code
        and p.reflow_start_utc >= lw.window_start_utc
        and (lw.window_end_utc is null or p.reflow_start_utc < lw.window_end_utc)
),

stats as (
    select
        line_code,
        product_code,
        metric_name,
        window_seq,
        min(window_start_utc) as window_start_utc,
        min(window_end_utc) as window_end_utc,
        min(recipe_version_key) as recipe_version_key,
        min(recipe_code) as recipe_code,
        min(recipe_version) as recipe_version,
        min(peak_setpoint_c) as peak_setpoint_c,
        count(*) as sample_n,
        avg(value) as mean,
        avg(moving_range) / 1.128 as sigma,
        min(value) as min_value,
        max(value) as max_value
    from windowed
    group by line_code, product_code, metric_name, window_seq
),

indices as (
    select
        s.*,
        sl.lsl,
        sl.usl,
        sl.unit,
        s.sample_n >= {{ var('capability_min_n') }} and s.sigma > 0 as is_reported
    from stats as s
    left join {{ ref('spec_limits') }} as sl
        on s.product_code = sl.product_code
        and s.metric_name = sl.metric_name
),

raw as (
    select
        indices.*,
        case when is_reported then (usl - lsl) / (6 * sigma) end as cp_raw,
        case when is_reported then (usl - mean) / (3 * sigma) end as cpu_raw,
        case when is_reported then (mean - lsl) / (3 * sigma) end as cpl_raw
    from indices
)

select
    line_code,
    product_code,
    metric_name,
    window_seq,
    window_start_utc,
    window_end_utc,
    recipe_version_key,
    recipe_code,
    recipe_version,
    peak_setpoint_c,
    sample_n,
    mean,
    sigma,
    min_value,
    max_value,
    lsl,
    usl,
    unit,
    round(cp_raw::numeric, 3)::double precision as cp,
    round(cpu_raw::numeric, 3)::double precision as cpu,
    round(cpl_raw::numeric, 3)::double precision as cpl,
    round(least(cpu_raw, cpl_raw)::numeric, 3)::double precision as cpk
from raw
