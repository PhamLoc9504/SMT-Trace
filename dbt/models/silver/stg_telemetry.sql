-- Oven telemetry samples, one row per event_id (duplicates keep the earliest Kafka offset).
-- Nulls are kept as they are, never filled.
with ranked as (
    select
        payload,
        _kafka_partition,
        _kafka_offset,
        _loaded_at,
        row_number() over (
            partition by payload ->> 'event_id'
            order by _kafka_offset, _loaded_at
        ) as copy_no
    from {{ source('bronze', 'telemetry') }}
)

select
    payload ->> 'event_id' as event_id,
    (payload ->> 'board_id')::uuid as board_id,
    payload ->> 'board_code' as board_code,
    payload ->> 'line_code' as line_code,
    (payload ->> 'sample_seq')::int as sample_seq,
    (payload ->> 'elapsed_s')::int as elapsed_s,
    (payload ->> 'sample_ts_utc')::timestamptz as sample_ts_utc,
    (payload ->> 'board_temp_c')::double precision as board_temp_c,
    (payload ->> 'zone_no')::int as zone_no,
    (payload ->> 'zone_setpoint_c')::double precision as zone_setpoint_c,
    (payload ->> 'zone_actual_c')::double precision as zone_actual_c,
    (payload ->> 'fan_rpm')::double precision as fan_rpm,
    _kafka_partition,
    _kafka_offset,
    _loaded_at
from ranked
where copy_no = 1
