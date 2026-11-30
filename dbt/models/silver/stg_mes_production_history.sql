-- Every distinct change to mes_production (CDC history), typed, times in UTC.
with changes as (
    {{ cdc_changes('mes_production') }}
)

select
    id,
    row ->> 'board_code' as board_code,
    row ->> 'work_order_code' as work_order_code,
    row ->> 'line_code' as line_code,
    row ->> 'product_code' as product_code,
    (row ->> 'recipe_id')::uuid as recipe_id,
    (row ->> 'material_batch_id')::uuid as material_batch_id,
    {{ business_ts("row ->> 'reflow_start_local'", 'local') }} as reflow_start_utc,
    op,
    is_deleted,
    _source_lsn,
    _kafka_partition,
    _kafka_offset,
    _loaded_at
from changes
