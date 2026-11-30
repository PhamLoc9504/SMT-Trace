{#
  CDC history: one row per distinct change (id, lsn) from a Bronze Debezium table.
  `row` is the row image: `after`, or `before` for a delete event. Duplicates (the same change
  delivered twice, at-least-once) keep the lowest Kafka offset.
  is_deleted: soft delete flag, or a hard delete event (op = 'd', itself a rule violation).
  _kafka_partition and _kafka_offset are those of the kept copy (used by the baseline gate).
#}
{% macro cdc_changes(source_table) -%}
    with raw as (
        select
            coalesce(payload -> 'after', payload -> 'before') as row,
            payload ->> 'op' as op,
            (payload -> 'source' ->> 'lsn')::bigint as _source_lsn,
            _kafka_partition,
            _kafka_offset,
            _loaded_at
        from {{ source('bronze', source_table) }}
    ),

    ranked as (
        select
            raw.*,
            (row ->> 'id')::uuid as id,
            row_number() over (
                partition by (row ->> 'id'), _source_lsn
                order by _kafka_offset, _loaded_at
            ) as copy_no
        from raw
    )

    select
        id,
        row,
        op,
        coalesce((row ->> 'is_delete')::boolean, false) or op = 'd' as is_deleted,
        _source_lsn,
        _kafka_partition,
        _kafka_offset,
        _loaded_at
    from ranked
    where copy_no = 1
{%- endmacro %}


{# Latest change per id. Callers filter `not is_deleted` for current state. #}
{% macro latest_change(relation) -%}
    select distinct on (id) *
    from {{ relation }}
    order by id, _source_lsn desc
{%- endmacro %}
