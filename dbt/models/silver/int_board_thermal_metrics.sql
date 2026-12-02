-- One row per board with telemetry: thermal profile metrics (see spc-and-evidence.md).
-- Metrics use non-null temperature samples; each covers the time until the next one.
-- mean_fan_rpm averages the non-null fan samples (numeric, so the value is exact).
{% set liquidus_c = 217 %}

with samples as (
    select board_id, elapsed_s, board_temp_c, fan_rpm, _loaded_at
    from {{ ref('stg_telemetry') }}
),

valid as (
    select
        board_id,
        elapsed_s,
        board_temp_c,
        coalesce(
            lead(elapsed_s) over (partition by board_id order by elapsed_s) - elapsed_s, 0
        ) as covers_s
    from samples
    where board_temp_c is not null
),

counts as (
    select
        board_id,
        count(*) as sample_count,
        count(*) filter (where board_temp_c is null) as temp_null_count,
        round(avg(fan_rpm::numeric), 1) as mean_fan_rpm,
        max(_loaded_at) as _loaded_at
    from samples
    group by board_id
),

profile as (
    select
        board_id,
        max(board_temp_c) as peak_temp_c,
        sum(covers_s) filter (where board_temp_c >= {{ liquidus_c }}) as tal_s,
        min(elapsed_s) filter (where board_temp_c >= 150) as first_150_s,
        min(elapsed_s) filter (where board_temp_c >= 200) as first_200_s
    from valid
    group by board_id
),

peak_time as (
    select v.board_id, min(v.elapsed_s) as peak_s
    from valid as v
    inner join profile as p
        on v.board_id = p.board_id and v.board_temp_c = p.peak_temp_c
    group by v.board_id
),

ramp as (
    -- Rise over 10 s windows while heating: both ends at or before the peak.
    select a.board_id, max((b.board_temp_c - a.board_temp_c) / 10.0) as ramp_rate_c_per_s
    from valid as a
    inner join valid as b
        on b.board_id = a.board_id and b.elapsed_s = a.elapsed_s + 10
    inner join peak_time as t
        on a.board_id = t.board_id and b.elapsed_s <= t.peak_s
    group by a.board_id
)

select
    c.board_id,
    c.sample_count,
    c.temp_null_count,
    round(100.0 * c.temp_null_count / c.sample_count, 2) as missing_temp_pct,
    p.peak_temp_c,
    coalesce(p.tal_s, 0) as tal_s,
    p.first_200_s - p.first_150_s as soak_time_s,
    r.ramp_rate_c_per_s,
    c.mean_fan_rpm,
    c._loaded_at
from counts as c
left join profile as p on c.board_id = p.board_id
left join ramp as r on c.board_id = r.board_id
