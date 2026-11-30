-- One row per current maintenance event, in simulated UTC. Gold copy of stg_maintenance_log so
-- the dashboard reads Gold only.
select
    id as maintenance_id,
    maintenance_code,
    line_code,
    equipment_code,
    event_type,
    description,
    started_at_utc,
    ended_at_utc,
    recorded_at_utc,
    _loaded_at
from {{ ref('stg_maintenance_log') }}
