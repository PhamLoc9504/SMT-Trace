{# OLTP rows are only soft-deleted. A Debezium delete event (op = 'd') is a rule violation. #}
{% test no_hard_deletes(model) %}
    select id, _source_lsn
    from {{ model }}
    where op = 'd'
{% endtest %}
