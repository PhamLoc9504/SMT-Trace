-- Every current board falls inside exactly one dim_recipe version of its recipe.
select b.id as board_id, count(r.recipe_version_key) as matching_versions
from {{ ref('stg_mes_production') }} as b
left join {{ ref('dim_recipe') }} as r
    on b.recipe_id = r.recipe_id
    and b.reflow_start_utc >= r.valid_from_utc
    and (r.valid_to_utc is null or b.reflow_start_utc < r.valid_to_utc)
group by b.id
having count(r.recipe_version_key) <> 1
