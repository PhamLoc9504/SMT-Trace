-- SCD2 recipe versions from the CDC history (not dbt snapshot), valid in simulated time.
-- lead() runs over all changes first, so a soft delete closes the previous version; deleted
-- rows and zero-length intervals (two changes at the same simulated time) are then dropped.
with changes as (
    select
        id,
        recipe_code,
        line_code,
        product_code,
        recipe_version,
        peak_setpoint_c,
        soak_setpoint_c,
        conveyor_speed_cm_min,
        changed_by,
        effective_at_utc,
        is_deleted,
        _source_lsn,
        _loaded_at,
        lead(effective_at_utc) over (partition by id order by _source_lsn) as next_change_utc
    from {{ ref('stg_recipe_history') }}
)

select
    md5(id::text || '|' || _source_lsn::text) as recipe_version_key,
    id as recipe_id,
    recipe_code,
    line_code,
    product_code,
    recipe_version,
    peak_setpoint_c,
    soak_setpoint_c,
    conveyor_speed_cm_min,
    changed_by,
    effective_at_utc as valid_from_utc,
    next_change_utc as valid_to_utc,
    next_change_utc is null as is_current,
    _source_lsn,
    _loaded_at
from changes
where not is_deleted
  and (next_change_utc is null or next_change_utc > effective_at_utc)
