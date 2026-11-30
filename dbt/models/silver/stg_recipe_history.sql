-- Every distinct change to recipe (CDC history). Source of the SCD2 dim_recipe.
with changes as (
    {{ cdc_changes('recipe') }}
)

select
    id,
    row ->> 'recipe_code' as recipe_code,
    row ->> 'line_code' as line_code,
    row ->> 'product_code' as product_code,
    (row ->> 'recipe_version')::int as recipe_version,
    (row ->> 'peak_setpoint_c')::numeric(6, 2) as peak_setpoint_c,
    (row ->> 'soak_setpoint_c')::numeric(6, 2) as soak_setpoint_c,
    (row ->> 'conveyor_speed_cm_min')::numeric(6, 2) as conveyor_speed_cm_min,
    row ->> 'changed_by' as changed_by,
    {{ business_ts("row ->> 'effective_at_utc'", 'utc') }} as effective_at_utc,
    op,
    is_deleted,
    _source_lsn,
    _loaded_at
from changes
