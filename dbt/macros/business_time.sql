{#
  The one place business times become UTC timestamptz (see .claude/docs/data-model.md#time).

  Debezium sends a naive TIMESTAMP as epoch microseconds computed as if the value were UTC.
  - kind 'utc':   the naive value already is UTC.
  - kind 'local': the naive value is plant time, Asia/Singapore (UTC+8, no DST).
    Never 'UTC+8': in PostgreSQL that POSIX name means UTC-8.
  Integer interval arithmetic keeps microseconds exact (no float rounding).
#}
{% macro business_ts(micros_expr, kind) -%}
    {%- if kind == 'utc' -%}
        (timestamptz 'epoch' + ({{ micros_expr }})::bigint * interval '1 microsecond')
    {%- elif kind == 'local' -%}
        ((timestamp 'epoch' + ({{ micros_expr }})::bigint * interval '1 microsecond')
            at time zone 'Asia/Singapore')
    {%- else -%}
        {{ exceptions.raise_compiler_error("business_ts kind must be 'utc' or 'local'") }}
    {%- endif -%}
{%- endmacro %}
