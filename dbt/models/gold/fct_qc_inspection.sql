-- One row per current QC inspection, with lateness in simulated minutes and a late flag.
-- Incremental (delete+insert on inspection_id): a run recomputes every inspection whose own row
-- or whose board's MES row was loaded after the table's watermark, max(_loaded_at), so a late
-- record (or a QC row that landed before its board) is picked up whatever its delay. The
-- post-hook drops inspections that left current state (soft delete).
{{
    config(
        materialized='incremental',
        incremental_strategy='delete+insert',
        unique_key='inspection_id',
        on_schema_change='fail',
        indexes=[{'columns': ['inspection_id'], 'unique': True}],
        post_hook="
            delete from {{ this }} as f
            where not exists (
                select 1 from {{ ref('stg_qc_inspection') }} as q where q.id = f.inspection_id
            )
        ",
    )
}}

with
{% if is_incremental() %}
watermark as (
    select coalesce(max(_loaded_at), '-infinity'::timestamptz) as loaded_at from {{ this }}
),

touched as (
    select id as inspection_id
    from {{ ref('stg_qc_inspection') }}
    where _loaded_at > (select loaded_at from watermark)
    union
    select q.id
    from {{ ref('stg_qc_inspection') }} as q
    inner join {{ ref('stg_mes_production') }} as b
        on q.board_id = b.id
    where b._loaded_at > (select loaded_at from watermark)
),
{% endif %}

inspections as (
    select
        id,
        inspection_code,
        board_id,
        result,
        defect_code,
        void_pct,
        inspected_at_utc,
        received_at_utc,
        round(extract(epoch from received_at_utc - inspected_at_utc) / 60.0, 2) as lateness_min,
        _loaded_at
    from {{ ref('stg_qc_inspection') }}
    {% if is_incremental() %}
    where id in (select inspection_id from touched)
    {% endif %}
)

select
    q.id as inspection_id,
    q.inspection_code,
    q.board_id,
    b.board_code,
    b.line_code,
    b.product_code,
    q.result,
    q.defect_code,
    q.void_pct,
    q.inspected_at_utc,
    q.received_at_utc,
    q.lateness_min,
    q.lateness_min > {{ var('late_qc_threshold_min') }} as is_late,
    greatest(q._loaded_at, b._loaded_at) as _loaded_at
from inspections as q
left join {{ ref('stg_mes_production') }} as b
    on q.board_id = b.id
