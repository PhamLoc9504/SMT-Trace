-- Every distinct change to qc_inspection (CDC history), typed, times in UTC.
with changes as (
    {{ cdc_changes('qc_inspection') }}
)

select
    id,
    row ->> 'inspection_code' as inspection_code,
    (row ->> 'board_id')::uuid as board_id,
    row ->> 'result' as result,
    row ->> 'defect_code' as defect_code,
    (row ->> 'void_pct')::numeric(5, 2) as void_pct,
    {{ business_ts("row ->> 'inspected_at_local'", 'local') }} as inspected_at_utc,
    {{ business_ts("row ->> 'received_at_local'", 'local') }} as received_at_utc,
    op,
    is_deleted,
    _source_lsn,
    _loaded_at
from changes
