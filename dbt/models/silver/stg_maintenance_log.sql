-- Current maintenance entries: latest change per id, soft-deleted ids excluded.
with latest as (
    {{ latest_change(ref('stg_maintenance_log_history')) }}
)

select
    id,
    maintenance_code,
    line_code,
    equipment_code,
    event_type,
    description,
    started_at_utc,
    ended_at_utc,
    recorded_at_utc,
    _source_lsn,
    _loaded_at
from latest
where not is_deleted
