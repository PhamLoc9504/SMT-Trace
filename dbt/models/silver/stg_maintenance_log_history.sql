-- Every distinct change to maintenance_log (CDC history), typed.
with changes as (
    {{ cdc_changes('maintenance_log') }}
)

select
    id,
    row ->> 'maintenance_code' as maintenance_code,
    row ->> 'line_code' as line_code,
    row ->> 'equipment_code' as equipment_code,
    row ->> 'event_type' as event_type,
    row ->> 'description' as description,
    {{ business_ts("row ->> 'started_at_utc'", 'utc') }} as started_at_utc,
    {{ business_ts("row ->> 'ended_at_utc'", 'utc') }} as ended_at_utc,
    {{ business_ts("row ->> 'recorded_at_utc'", 'utc') }} as recorded_at_utc,
    op,
    is_deleted,
    _source_lsn,
    _loaded_at
from changes
