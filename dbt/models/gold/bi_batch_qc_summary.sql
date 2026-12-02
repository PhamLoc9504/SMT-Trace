-- Power BI: QC per line and paste batch (material evidence). Boards, defect rate, paste defects
-- (solder balls, excess voiding), mean void %, how many lines used the batch and its current
-- ERP status, so one batch can be compared across lines.
with usage as (
    select
        line_code,
        product_code,
        batch_code,
        material_batch_id,
        count(*) as boards,
        min(reflow_start_utc) as first_reflow_utc,
        max(reflow_start_utc) as last_reflow_utc
    from {{ ref('fct_board_reflow') }}
    group by line_code, product_code, batch_code, material_batch_id
),

qc as (
    select
        b.line_code,
        b.material_batch_id,
        count(*) as boards_inspected,
        count(*) filter (where q.result = 'FAIL') as fails,
        count(*) filter (where q.defect_code in ('SOLDER_BALL', 'EXCESS_VOIDING')) as paste_defects,
        avg(q.void_pct) as mean_void_pct
    from {{ ref('fct_qc_inspection') }} as q
    inner join {{ ref('fct_board_reflow') }} as b
        on q.board_id = b.board_id
    group by b.line_code, b.material_batch_id
)

select
    u.line_code,
    l.line_name,
    u.product_code,
    u.batch_code,
    d.material_type,
    d.supplier,
    u.boards,
    coalesce(q.boards_inspected, 0) as boards_inspected,
    coalesce(q.fails, 0) as fails,
    round(100.0 * q.fails / nullif(q.boards_inspected, 0), 2)::double precision as defect_pct,
    coalesce(q.paste_defects, 0) as paste_defects,
    round(q.mean_void_pct::numeric, 2)::double precision as mean_void_pct,
    {{ bi_utc('u.first_reflow_utc') }} as first_reflow_utc,
    {{ bi_utc('u.last_reflow_utc') }} as last_reflow_utc,
    {{ bi_sim_hour('u.first_reflow_utc', 's.baseline_start_utc') }} as first_sim_hour,
    {{ bi_sim_hour('u.last_reflow_utc', 's.baseline_start_utc') }} as last_sim_hour,
    count(*) over (partition by u.batch_code) as lines_using_batch,
    count(*) over (partition by u.batch_code) > 1 as is_shared,
    d.status as current_status,
    coalesce(d.status = 'QUARANTINED', false) as is_quarantined
from usage as u
left join qc as q
    on u.line_code = q.line_code
    and u.material_batch_id = q.material_batch_id
left join {{ ref('dim_material_batch') }} as d
    on u.material_batch_id = d.material_batch_id
    and d.is_current
left join {{ ref('dim_line') }} as l
    on u.line_code = l.line_code
left join {{ ref('spc_baseline') }} as s
    on u.line_code = s.line_code
    and u.product_code = s.product_code
