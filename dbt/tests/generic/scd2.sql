{# SCD2: no two versions of one id overlap in time. #}
{% test scd2_no_overlap(model, id_column, version_key) %}
    select a.{{ id_column }}, a.{{ version_key }} as version_a, b.{{ version_key }} as version_b
    from {{ model }} as a
    inner join {{ model }} as b
        on a.{{ id_column }} = b.{{ id_column }}
        and a.{{ version_key }} < b.{{ version_key }}
        and a.valid_from_utc < coalesce(b.valid_to_utc, 'infinity'::timestamptz)
        and b.valid_from_utc < coalesce(a.valid_to_utc, 'infinity'::timestamptz)
{% endtest %}


{# SCD2: at most one current version per id, and only the open interval is current. #}
{% test at_most_one_current(model, id_column) %}
    select {{ id_column }}
    from {{ model }}
    group by {{ id_column }}
    having count(*) filter (where is_current) > 1
        or bool_or(is_current <> (valid_to_utc is null))
{% endtest %}
