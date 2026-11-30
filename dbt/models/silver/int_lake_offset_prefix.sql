-- Gap-free prefix of loaded Kafka offsets, per Bronze source and partition: every offset from 0
-- to last_contiguous_offset is in Bronze. This proves completeness even when lake files arrive
-- out of order. It uses Bronze, not Silver, because dedup removes offsets and would look like gaps.
-- Assumes a topic starts at offset 0 with no gaps (fresh topic, no transactional producer);
-- a partition whose lowest loaded offset is not 0 gets no row.
{% set prefix_sources = ['mes_production', 'telemetry'] %}

with offsets as (
    {% for src in prefix_sources %}
    select distinct
        '{{ src }}' as source,
        _kafka_partition as kafka_partition,
        _kafka_offset as kafka_offset
    from {{ source('bronze', src) }}
    {% if not loop.last %}union all{% endif %}
    {% endfor %}
),

with_next as (
    select
        source,
        kafka_partition,
        kafka_offset,
        lead(kafka_offset) over (
            partition by source, kafka_partition order by kafka_offset
        ) as next_offset
    from offsets
),

partitions as (
    select
        source,
        kafka_partition,
        min(kafka_offset) as first_offset,
        max(kafka_offset) as max_loaded_offset,
        count(*) as loaded_offsets,
        -- End of the first run: the first offset whose successor is missing.
        min(kafka_offset) filter (
            where next_offset is null or next_offset <> kafka_offset + 1
        ) as last_contiguous_offset
    from with_next
    group by source, kafka_partition
)

select
    source,
    kafka_partition,
    last_contiguous_offset,
    max_loaded_offset,
    loaded_offsets
from partitions
where first_offset = 0
