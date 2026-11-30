-- Current recipes: latest change per id, soft-deleted ids excluded.
with latest as (
    {{ latest_change(ref('stg_recipe_history')) }}
)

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
    _source_lsn,
    _loaded_at
from latest
where not is_deleted
