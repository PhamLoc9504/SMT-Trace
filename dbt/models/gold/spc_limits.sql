-- I-MR control limits per line, product and metric, from the spc_baseline window only.
-- Frozen: insert-only. A row appears once the baseline window is provably complete (see
-- `ready`) and is never recomputed. Not keyed by recipe version, so limits hold across recipe
-- changes.
-- Re-baseline deliberately: edit the seed, then `dbt build --full-refresh -s spc_limits+`.
{{ config(materialized='incremental', incremental_strategy='append') }}

with baseline as (
    select line_code, product_code, baseline_start_utc, baseline_end_utc
    from {{ ref('spc_baseline') }}
),

points as (
    {{ board_metrics_long(ref('fct_board_reflow')) }}
),

prefix as (
    select source, kafka_partition, last_contiguous_offset
    from {{ ref('int_lake_offset_prefix') }}
),

-- Ready when MES and telemetry are both complete past the baseline end on the line: the
-- gap-free offset prefix of each holds a board that started at or after baseline_end_utc.
-- The simulator emits boards in simulated-time order (one partition per line), so every
-- message of a baseline board has a lower offset and is already loaded. Without this, a run
-- could freeze limits from h8 MES rows while h7 telemetry is still missing or cut short.
ready as (
    select b.line_code, b.product_code
    from baseline as b
    where exists (
        select 1
        from {{ ref('stg_mes_production_history') }} as m
        inner join prefix as p
            on p.source = 'mes_production'
            and p.kafka_partition = m._kafka_partition
            and m._kafka_offset <= p.last_contiguous_offset
        where m.line_code = b.line_code
          and m.product_code = b.product_code
          and m.reflow_start_utc >= b.baseline_end_utc
    )
    and exists (
        select 1
        from {{ ref('stg_telemetry') }} as t
        inner join prefix as p
            on p.source = 'telemetry'
            and p.kafka_partition = t._kafka_partition
            and t._kafka_offset <= p.last_contiguous_offset
        where t.line_code = b.line_code
          and t.sample_ts_utc - t.elapsed_s * interval '1 second' >= b.baseline_end_utc
    )
),

in_window as (
    select
        p.line_code,
        p.product_code,
        p.metric_name,
        p.value,
        b.baseline_start_utc,
        b.baseline_end_utc,
        abs(p.value - lag(p.value) over (
            partition by p.line_code, p.product_code, p.metric_name
            order by p.reflow_start_utc, p.board_code
        )) as moving_range
    from points as p
    inner join baseline as b
        on p.line_code = b.line_code
        and p.product_code = b.product_code
        and p.reflow_start_utc >= b.baseline_start_utc
        and p.reflow_start_utc < b.baseline_end_utc
),

limits as (
    select
        w.line_code,
        w.product_code,
        w.metric_name,
        min(w.baseline_start_utc) as baseline_start_utc,
        min(w.baseline_end_utc) as baseline_end_utc,
        count(*) as baseline_n,
        avg(w.value) as center,
        avg(w.moving_range) as mr_bar
    from in_window as w
    inner join ready as r
        on w.line_code = r.line_code and w.product_code = r.product_code
    group by w.line_code, w.product_code, w.metric_name
)

select
    line_code,
    product_code,
    metric_name,
    baseline_start_utc,
    baseline_end_utc,
    baseline_n,
    center,
    mr_bar,
    mr_bar / 1.128 as sigma,
    center + 3 * mr_bar / 1.128 as ucl,
    center - 3 * mr_bar / 1.128 as lcl,
    now() as _computed_at
from limits
{% if is_incremental() %}
where not exists (
    select 1
    from {{ this }} as existing
    where existing.line_code = limits.line_code
      and existing.product_code = limits.product_code
      and existing.metric_name = limits.metric_name
)
{% endif %}
