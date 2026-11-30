-- One I-chart point per reliable board and metric, against the frozen limits, with
-- Western Electric rule flags (spc-and-evidence.md). Flags are null where no limits exist yet.
-- Rules 2-4 need the points on the same side of center as the current point.
with points as (
    {{ board_metrics_long(ref('fct_board_reflow')) }}
),

scored as (
    select
        p.board_id,
        p.board_code,
        p.line_code,
        p.product_code,
        p.reflow_start_utc,
        p.recipe_version,
        p.batch_code,
        p.metric_name,
        p.value,
        abs(p.value - lag(p.value) over series) as moving_range,
        l.center,
        l.sigma,
        l.ucl,
        l.lcl,
        (p.value - l.center) / nullif(l.sigma, 0) as z
    from points as p
    left join {{ ref('spc_limits') }} as l
        on p.line_code = l.line_code
        and p.product_code = l.product_code
        and p.metric_name = l.metric_name
    window series as (
        partition by p.line_code, p.product_code, p.metric_name
        order by p.reflow_start_utc, p.board_code
    )
),

windowed as (
    select
        scored.*,
        count(*) filter (where z > 2) over last_3 as above_2s_in_3,
        count(*) filter (where z < -2) over last_3 as below_2s_in_3,
        count(*) filter (where z > 1) over last_5 as above_1s_in_5,
        count(*) filter (where z < -1) over last_5 as below_1s_in_5,
        count(*) filter (where z > 0) over last_8 as above_in_8,
        count(*) filter (where z < 0) over last_8 as below_in_8
    from scored
    window
        series as (
            partition by line_code, product_code, metric_name
            order by reflow_start_utc, board_code
        ),
        last_3 as (series rows between 2 preceding and current row),
        last_5 as (series rows between 4 preceding and current row),
        last_8 as (series rows between 7 preceding and current row)
),

flagged as (
    select
        windowed.*,
        abs(z) > 3 as rule_1,
        (z > 2 and above_2s_in_3 >= 2) or (z < -2 and below_2s_in_3 >= 2) as rule_2,
        (z > 1 and above_1s_in_5 >= 4) or (z < -1 and below_1s_in_5 >= 4) as rule_3,
        case when z is not null then above_in_8 = 8 or below_in_8 = 8 end as rule_4
    from windowed
)

select
    board_id,
    board_code,
    line_code,
    product_code,
    reflow_start_utc,
    recipe_version,
    batch_code,
    metric_name,
    value,
    moving_range,
    center,
    sigma,
    ucl,
    lcl,
    z,
    rule_1,
    rule_2,
    rule_3,
    rule_4,
    rule_1 or rule_2 or rule_3 or rule_4 as is_signal
from flagged
