-- Current QC inspections: latest change per id, soft-deleted ids excluded.
with latest as (
    {{ latest_change(ref('stg_qc_inspection_history')) }}
)

select
    id,
    inspection_code,
    board_id,
    result,
    defect_code,
    void_pct,
    inspected_at_utc,
    received_at_utc,
    _source_lsn,
    _loaded_at
from latest
where not is_deleted
