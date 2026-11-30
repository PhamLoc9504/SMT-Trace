-- One row per current QC inspection, with lateness in simulated minutes.
select
    q.id as inspection_id,
    q.inspection_code,
    q.board_id,
    b.board_code,
    b.line_code,
    b.product_code,
    q.result,
    q.defect_code,
    q.void_pct,
    q.inspected_at_utc,
    q.received_at_utc,
    round(extract(epoch from q.received_at_utc - q.inspected_at_utc) / 60.0, 2) as lateness_min,
    q._loaded_at
from {{ ref('stg_qc_inspection') }} as q
left join {{ ref('stg_mes_production') }} as b
    on q.board_id = b.id
