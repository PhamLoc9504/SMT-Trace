{# Helpers for the Power BI tables (gold.bi_*): flat, labelled, timestamps without time zone. #}

{# A timestamptz as a plain timestamp holding UTC, so Power BI never shifts it to local time. #}
{% macro bi_utc(column) -%}
    ({{ column }} at time zone 'UTC')
{%- endmacro %}

{# Simulated hours since the line's baseline start (spc_baseline seed), for an "h30" axis. #}
{% macro bi_sim_hour(column, baseline_start) -%}
    round((extract(epoch from {{ column }} - {{ baseline_start }}) / 3600.0)::numeric, 2)::double precision
{%- endmacro %}

{% macro bi_metric_label(column) -%}
    case {{ column }}
        when 'peak_temp_c' then 'Peak temperature (°C)'
        when 'tal_s' then 'Time above liquidus (s)'
        when 'soak_time_s' then 'Soak time (s)'
        when 'ramp_rate_c_per_s' then 'Ramp rate (°C/s)'
        else {{ column }}
    end
{%- endmacro %}

{# 'v2 · 252 °C' #}
{% macro bi_recipe_label(version, setpoint) -%}
    'v' || {{ version }} || ' · ' || trim_scale({{ setpoint }}::numeric) || ' °C'
{%- endmacro %}
