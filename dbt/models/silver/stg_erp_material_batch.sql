-- Current material batches: latest change per id, soft-deleted ids excluded.
with latest as (
    {{ latest_change(ref('stg_erp_material_batch_history')) }}
)

select
    id,
    batch_code,
    material_type,
    supplier,
    status,
    received_at_utc,
    status_changed_at_utc,
    _source_lsn,
    _loaded_at
from latest
where not is_deleted
