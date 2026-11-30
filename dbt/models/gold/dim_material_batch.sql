-- SCD2 material batch versions (tracks status) from the CDC history, valid in simulated time.
-- Same rules as dim_recipe: lead() over all changes, then drop deleted and zero-length rows.
with changes as (
    select
        id,
        batch_code,
        material_type,
        supplier,
        status,
        received_at_utc,
        status_changed_at_utc,
        is_deleted,
        _source_lsn,
        _loaded_at,
        lead(status_changed_at_utc) over (partition by id order by _source_lsn) as next_change_utc
    from {{ ref('stg_erp_material_batch_history') }}
)

select
    md5(id::text || '|' || _source_lsn::text) as batch_version_key,
    id as material_batch_id,
    batch_code,
    material_type,
    supplier,
    status,
    received_at_utc,
    status_changed_at_utc as valid_from_utc,
    next_change_utc as valid_to_utc,
    next_change_utc is null as is_current,
    _source_lsn,
    _loaded_at
from changes
where not is_deleted
  and (next_change_utc is null or next_change_utc > status_changed_at_utc)
