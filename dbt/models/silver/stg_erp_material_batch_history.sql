-- Every distinct change to erp_material_batch (CDC history). Source of dim_material_batch.
with changes as (
    {{ cdc_changes('erp_material_batch') }}
)

select
    id,
    row ->> 'batch_code' as batch_code,
    row ->> 'material_type' as material_type,
    row ->> 'supplier' as supplier,
    row ->> 'status' as status,
    {{ business_ts("row ->> 'received_at_utc'", 'utc') }} as received_at_utc,
    {{ business_ts("row ->> 'status_changed_at_utc'", 'utc') }} as status_changed_at_utc,
    op,
    is_deleted,
    _source_lsn,
    _loaded_at
from changes
