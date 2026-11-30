-- One row per current board: thermal metrics plus the recipe and batch versions valid at the
-- board's reflow time. Left joins on purpose: a missing or doubled match fails the key tests.
with boards as (
    select
        id,
        board_code,
        work_order_code,
        line_code,
        product_code,
        recipe_id,
        material_batch_id,
        reflow_start_utc,
        _loaded_at
    from {{ ref('stg_mes_production') }}
)

select
    b.id as board_id,
    b.board_code,
    b.work_order_code,
    b.line_code,
    b.product_code,
    b.reflow_start_utc,
    b.recipe_id,
    r.recipe_version_key,
    r.recipe_code,
    r.recipe_version,
    r.peak_setpoint_c,
    b.material_batch_id,
    mb.batch_version_key,
    mb.batch_code,
    mb.status as batch_status,
    coalesce(m.sample_count, 0) as sample_count,
    coalesce(m.temp_null_count, 0) as temp_null_count,
    m.missing_temp_pct,
    m.peak_temp_c,
    m.tal_s,
    m.soak_time_s,
    m.ramp_rate_c_per_s,
    -- Unreliable: no telemetry, or more than 5 % of temperature samples missing (proposed).
    coalesce(m.missing_temp_pct <= 5, false) as is_reliable,
    greatest(b._loaded_at, m._loaded_at) as _loaded_at
from boards as b
left join {{ ref('int_board_thermal_metrics') }} as m
    on b.id = m.board_id
left join {{ ref('dim_recipe') }} as r
    on b.recipe_id = r.recipe_id
    and b.reflow_start_utc >= r.valid_from_utc
    and (r.valid_to_utc is null or b.reflow_start_utc < r.valid_to_utc)
left join {{ ref('dim_material_batch') }} as mb
    on b.material_batch_id = mb.material_batch_id
    and b.reflow_start_utc >= mb.valid_from_utc
    and (mb.valid_to_utc is null or b.reflow_start_utc < mb.valid_to_utc)
