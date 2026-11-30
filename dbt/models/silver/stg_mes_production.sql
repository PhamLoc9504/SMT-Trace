-- Current boards: latest change per id, soft-deleted ids excluded (they return if restored).
with latest as (
    {{ latest_change(ref('stg_mes_production_history')) }}
)

select
    id,
    board_code,
    work_order_code,
    line_code,
    product_code,
    recipe_id,
    material_batch_id,
    reflow_start_utc,
    _source_lsn,
    _loaded_at
from latest
where not is_deleted
