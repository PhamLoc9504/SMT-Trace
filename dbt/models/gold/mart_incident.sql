-- Incidents detected from Gold data only (never from scenario files), one row per line and
-- incident. Two independent triggers, thresholds as dbt vars (spc-and-evidence.md):
--   process: on one line and metric, a 30 min window that holds >= 3 rule-1 points, or >= 8
--            points with rule 2 or 3 (rule 4 alone is too frequent on a stable process);
--   quality: a p-chart of QC fails per line in 2 h reflow bins against the baseline fail rate
--            pooled per product, flagged in 2 bins in a row.
-- Signals on one line merge into one incident until a gap of more than 60 min. The id is a pure
-- function of Gold facts, so an incremental and a full rebuild give the same ids.
{% set signal_window = "interval '" ~ var('incident_signal_window_min') ~ " minutes'" %}
{% set bin = "interval '" ~ var('incident_qc_bin_h') ~ " hours'" %}
{% set close_gap = "interval '" ~ var('incident_close_gap_min') ~ " minutes'" %}

with points as (
    select
        line_code,
        product_code,
        metric_name,
        reflow_start_utc,
        coalesce(rule_1, false) as is_rule_1,
        coalesce(rule_2 or rule_3, false) as is_trend
    from {{ ref('spc_points') }}
    where is_signal is not null
),

windowed as (
    select
        points.*,
        count(*) filter (where is_rule_1) over last_window as rule_1_n,
        min(reflow_start_utc) filter (where is_rule_1) over last_window as rule_1_first_utc,
        max(reflow_start_utc) filter (where is_rule_1) over last_window as rule_1_last_utc,
        count(*) filter (where is_trend) over last_window as trend_n,
        min(reflow_start_utc) filter (where is_trend) over last_window as trend_first_utc,
        max(reflow_start_utc) filter (where is_trend) over last_window as trend_last_utc
    from points
    window last_window as (
        partition by line_code, product_code, metric_name
        order by reflow_start_utc
        range between {{ signal_window }} preceding and current row
    )
),

process_signals as (
    select
        line_code,
        product_code,
        metric_name,
        reflow_start_utc as closed_at_utc,
        least(
            case when rule_1_n >= {{ var('incident_rule_1_min') }} then rule_1_first_utc end,
            case when trend_n >= {{ var('incident_trend_min') }} then trend_first_utc end
        ) as signal_start_utc,
        greatest(
            case when rule_1_n >= {{ var('incident_rule_1_min') }} then rule_1_last_utc end,
            case when trend_n >= {{ var('incident_trend_min') }} then trend_last_utc end
        ) as signal_end_utc
    from windowed
    where rule_1_n >= {{ var('incident_rule_1_min') }}
       or trend_n >= {{ var('incident_trend_min') }}
),

qc_boards as (
    select
        b.line_code,
        b.product_code,
        b.reflow_start_utc,
        bool_or(q.result = 'FAIL') as has_fail
    from {{ ref('fct_qc_inspection') }} as q
    inner join {{ ref('fct_board_reflow') }} as b
        on q.board_id = b.board_id
    group by b.board_id, b.line_code, b.product_code, b.reflow_start_utc
),

-- Baseline fail rate pooled over the lines of a product: one line can have 0 baseline fails,
-- which would make its own limit 0.
baseline_p as (
    select
        q.product_code,
        avg(q.has_fail::int) as p0
    from qc_boards as q
    inner join {{ ref('spc_baseline') }} as s
        on q.line_code = s.line_code
        and q.product_code = s.product_code
        and q.reflow_start_utc >= s.baseline_start_utc
        and q.reflow_start_utc < s.baseline_end_utc
    group by q.product_code
),

bins as (
    select
        q.line_code,
        q.product_code,
        date_bin({{ bin }}, q.reflow_start_utc, s.baseline_start_utc) as bin_start_utc,
        count(*) as inspected_n,
        avg(q.has_fail::int) as fail_rate
    from qc_boards as q
    inner join {{ ref('spc_baseline') }} as s
        on q.line_code = s.line_code
        and q.product_code = s.product_code
    group by 1, 2, 3
),

flagged_bins as (
    select
        b.line_code,
        b.product_code,
        b.bin_start_utc,
        -- Consecutive flagged bins share this value (gaps and islands).
        b.bin_start_utc - {{ bin }} * row_number() over (
            partition by b.line_code, b.product_code order by b.bin_start_utc
        ) as run_key
    from bins as b
    inner join baseline_p as p
        on b.product_code = p.product_code
    where b.inspected_n >= {{ var('incident_qc_bin_min_n') }}
      and b.fail_rate > p.p0 + 3 * sqrt(p.p0 * (1 - p.p0) / b.inspected_n)
),

quality_signals as (
    select
        line_code,
        product_code,
        min(bin_start_utc) as signal_start_utc,
        max(bin_start_utc) + {{ bin }} as signal_end_utc,
        count(*) as bins_n
    from flagged_bins
    group by line_code, product_code, run_key
    having count(*) >= {{ var('incident_qc_bins_in_row') }}
),

signals as (
    select
        line_code,
        product_code,
        'process' as trigger_kind,
        metric_name,
        closed_at_utc,
        0 as bins_n,
        signal_start_utc,
        signal_end_utc
    from process_signals
    union all
    select
        line_code,
        product_code,
        'quality',
        'defect_rate',
        null,
        bins_n,
        signal_start_utc,
        signal_end_utc
    from quality_signals
),

ordered as (
    select
        signals.*,
        max(signal_end_utc) over (
            partition by line_code, product_code
            order by signal_start_utc, signal_end_utc
            rows between unbounded preceding and 1 preceding
        ) as previous_end_utc
    from signals
),

grouped as (
    select
        ordered.*,
        sum(
            case
                when previous_end_utc is null
                    or signal_start_utc > previous_end_utc + {{ close_gap }} then 1
                else 0
            end
        ) over (
            partition by line_code, product_code
            order by signal_start_utc, signal_end_utc
            rows unbounded preceding
        ) as incident_seq
    from ordered
),

incidents as (
    select
        line_code,
        product_code,
        min(signal_start_utc) as window_start_utc,
        max(signal_end_utc) as window_end_utc,
        bool_or(trigger_kind = 'process') as has_process,
        bool_or(trigger_kind = 'quality') as has_quality,
        string_agg(distinct metric_name, ',' order by metric_name) as signal_metrics,
        count(distinct (metric_name, closed_at_utc)) filter (
            where trigger_kind = 'process'
        ) as process_signal_n,
        sum(bins_n)::int as quality_bins_n
    from grouped
    group by line_code, product_code, incident_seq
),

newest as (
    select line_code, max(reflow_start_utc) as newest_board_utc
    from {{ ref('fct_board_reflow') }}
    group by line_code
)

select
    'INC-' || i.line_code || '-'
    || to_char(i.window_start_utc at time zone 'UTC', 'YYYYMMDDHH24MI') as incident_id,
    i.line_code,
    i.product_code,
    i.window_start_utc,
    i.window_end_utc,
    case
        when i.has_process and i.has_quality then 'both'
        when i.has_process then 'process'
        else 'quality'
    end as triggers,
    i.signal_metrics,
    i.process_signal_n,
    i.quality_bins_n,
    case
        when n.newest_board_utc >= i.window_end_utc + {{ close_gap }} then 'closed'
        else 'open'
    end as status,
    now() as _computed_at
from incidents as i
left join newest as n
    on i.line_code = n.line_code
