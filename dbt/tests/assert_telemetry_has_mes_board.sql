-- Telemetry whose board has no current MES row, among boards that must already be loaded: the
-- board started no later than the MES complete-through watermark (latest reflow start inside the
-- gap-free MES offset prefix, int_lake_offset_prefix). Telemetry ahead of the watermark is early,
-- not orphaned: it goes straight to Kafka, while MES goes through Debezium and lands later.
-- A real orphan still fails as soon as the MES watermark passes it.
with mes_watermark as (
    select max(h.reflow_start_utc) as complete_through_utc
    from {{ ref('stg_mes_production_history') }} as h
    inner join {{ ref('int_lake_offset_prefix') }} as p
        on p.source = 'mes_production'
        and p.kafka_partition = h._kafka_partition
        and h._kafka_offset <= p.last_contiguous_offset
)

select t.board_id, t.board_code, count(*) as samples
from {{ ref('stg_telemetry') }} as t
cross join mes_watermark as w
left join {{ ref('stg_mes_production') }} as m
    on t.board_id = m.id
where m.id is null
  and t.sample_ts_utc - t.elapsed_s * interval '1 second' <= w.complete_through_utc
group by t.board_id, t.board_code
