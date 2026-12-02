-- QC completeness per line, product and simulated reflow hour (UTC): how many reflowed boards
-- already have a QC result. completeness_pct = 100 * boards_inspected / boards_reflowed. Only
-- hours with boards appear, so the denominator is never 0. For a longer window, sum the counts
-- and divide; never average the percentages. Boards from the last 15 simulated minutes before
-- the newest data have no QC yet by design (inspection follows reflow), and held-back late
-- records lower the value until they arrive. Rebuilt in full each run.
with boards as (
    select
        board_id,
        line_code,
        product_code,
        date_trunc('hour', reflow_start_utc, 'UTC') as reflow_hour_utc
    from {{ ref('fct_board_reflow') }}
),

qc as (
    select
        board_id,
        bool_or(is_late) as is_late,
        bool_or(result = 'FAIL') as has_fail
    from {{ ref('fct_qc_inspection') }}
    group by board_id
)

select
    b.line_code,
    b.product_code,
    b.reflow_hour_utc,
    count(*) as boards_reflowed,
    count(q.board_id) as boards_inspected,
    count(*) filter (where q.is_late) as boards_inspected_late,
    count(*) filter (where q.has_fail) as boards_failed,
    round(100.0 * count(q.board_id) / count(*), 2) as completeness_pct
from boards as b
left join qc as q
    on b.board_id = q.board_id
group by b.line_code, b.product_code, b.reflow_hour_utc
