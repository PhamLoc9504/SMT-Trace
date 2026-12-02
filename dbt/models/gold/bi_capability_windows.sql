-- Power BI: Cp/Cpk per line, metric and recipe window (mart_capability) with labels and a
-- capability band for conditional formatting. Spec limits are illustrative, not IPC-mandated.
select
    c.line_code,
    l.line_name,
    c.product_code,
    c.metric_name,
    {{ bi_metric_label('c.metric_name') }} as metric_label,
    c.unit,
    c.window_seq,
    'W' || c.window_seq || ' · '
    || to_char({{ bi_utc('c.window_start_utc') }}, 'MM-DD HH24:MI') || ' → '
    || coalesce(to_char({{ bi_utc('c.window_end_utc') }}, 'MM-DD HH24:MI'), 'open')
        as window_label,
    {{ bi_utc('c.window_start_utc') }} as window_start_utc,
    {{ bi_utc('c.window_end_utc') }} as window_end_utc,
    {{ bi_sim_hour('c.window_start_utc', 's.baseline_start_utc') }} as window_start_sim_hour,
    {{ bi_sim_hour('c.window_end_utc', 's.baseline_start_utc') }} as window_end_sim_hour,
    c.recipe_code,
    c.recipe_version,
    {{ bi_recipe_label('c.recipe_version', 'c.peak_setpoint_c') }} as recipe_label,
    c.sample_n,
    c.mean,
    c.sigma,
    c.min_value,
    c.max_value,
    c.lsl,
    c.usl,
    c.cp,
    c.cpu,
    c.cpl,
    c.cpk,
    case
        when c.cpk is null then 'n too small'
        when c.cpk < 1.0 then '< 1.00'
        when c.cpk < 1.33 then '1.00-1.33'
        else '≥ 1.33'
    end as capability_band
from {{ ref('mart_capability') }} as c
left join {{ ref('dim_line') }} as l
    on c.line_code = l.line_code
left join {{ ref('spc_baseline') }} as s
    on c.line_code = s.line_code
    and c.product_code = s.product_code
