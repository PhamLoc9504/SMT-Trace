-- Every current board falls inside exactly one dim_material_batch version of its batch.
select b.id as board_id, count(mb.batch_version_key) as matching_versions
from {{ ref('stg_mes_production') }} as b
left join {{ ref('dim_material_batch') }} as mb
    on b.material_batch_id = mb.material_batch_id
    and b.reflow_start_utc >= mb.valid_from_utc
    and (mb.valid_to_utc is null or b.reflow_start_utc < mb.valid_to_utc)
group by b.id
having count(mb.batch_version_key) <> 1
