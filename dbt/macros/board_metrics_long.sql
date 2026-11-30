{# One row per board and SPC metric, reliable boards only. Shared by spc_limits and spc_points. #}
{% macro board_metrics_long(fct_relation) -%}
    select
        f.board_id,
        f.board_code,
        f.line_code,
        f.product_code,
        f.reflow_start_utc,
        f.recipe_version,
        f.batch_code,
        m.metric_name,
        m.value
    from {{ fct_relation }} as f
    cross join lateral (
        values
            ('peak_temp_c', f.peak_temp_c),
            ('tal_s', f.tal_s),
            ('soak_time_s', f.soak_time_s),
            ('ramp_rate_c_per_s', f.ramp_rate_c_per_s)
    ) as m (metric_name, value)
    where f.is_reliable
      and m.value is not null
{%- endmacro %}
