-- Power BI: one I-MR point per reliable board and metric, flat and labelled. Frozen limits, the
-- MR chart limit, illustrative spec limits and one signal label per point, so the report needs
-- no DAX to draw the chart or colour the points.
select
    p.board_code,
    p.line_code,
    l.line_name,
    p.product_code,
    {{ bi_utc('p.reflow_start_utc') }} as reflow_start_utc,
    {{ bi_utc("date_trunc('hour', p.reflow_start_utc, 'UTC')") }} as reflow_hour_utc,
    {{ bi_sim_hour('p.reflow_start_utc', 's.baseline_start_utc') }} as sim_hour,
    p.recipe_version,
    {{ bi_recipe_label('p.recipe_version', 'b.peak_setpoint_c') }} as recipe_label,
    p.batch_code,
    p.metric_name,
    {{ bi_metric_label('p.metric_name') }} as metric_label,
    sl.unit,
    p.value,
    p.moving_range,
    p.center,
    p.ucl,
    p.lcl,
    lim.mr_bar,
    3.267 * lim.mr_bar as mr_ucl,
    sl.lsl,
    sl.usl,
    p.z,
    coalesce(p.rule_1, false) as rule_1,
    coalesce(p.rule_2, false) as rule_2,
    coalesce(p.rule_3, false) as rule_3,
    coalesce(p.rule_4, false) as rule_4,
    coalesce(p.is_signal, false) as is_signal,
    case
        when p.center is null then 'No limits'
        when p.rule_1 then 'Rule 1'
        when p.is_signal then 'Rule 2-4'
        else 'In control'
    end as signal_rule,
    case
        when p.rule_1 then 2
        when p.is_signal then 1
        else 0
    end as signal_severity
from {{ ref('spc_points') }} as p
inner join {{ ref('fct_board_reflow') }} as b
    on p.board_id = b.board_id
left join {{ ref('spc_limits') }} as lim
    on p.line_code = lim.line_code
    and p.product_code = lim.product_code
    and p.metric_name = lim.metric_name
left join {{ ref('spec_limits') }} as sl
    on p.product_code = sl.product_code
    and p.metric_name = sl.metric_name
left join {{ ref('dim_line') }} as l
    on p.line_code = l.line_code
left join {{ ref('spc_baseline') }} as s
    on p.line_code = s.line_code
    and p.product_code = s.product_code
