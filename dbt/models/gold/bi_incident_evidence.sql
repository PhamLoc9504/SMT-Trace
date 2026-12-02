-- Power BI: every evidence row (mart_incident_evidence) with its incident's fields beside it,
-- labels, display texts and, for factor rows, the minutes to onset and their timing. The same
-- rows the grounded report cites; observations, not verdicts.
select
    e.evidence_id,
    e.incident_id,
    i.incident_id || ' · ' || i.line_code || ' · '
    || to_char({{ bi_utc('i.window_start_utc') }}, 'MM-DD HH24:MI') || ' → '
    || to_char({{ bi_utc('i.window_end_utc') }}, 'MM-DD HH24:MI') as incident_label,
    i.line_code as incident_line_code,
    i.triggers as incident_triggers,
    i.signal_metrics as incident_signal_metrics,
    i.status as incident_status,
    {{ bi_utc('e.window_start_utc') }} as window_start_utc,
    {{ bi_utc('e.window_end_utc') }} as window_end_utc,
    round((extract(epoch from e.window_end_utc - e.window_start_utc) / 3600.0)::numeric, 2)
        ::double precision as window_duration_h,
    {{ bi_utc('e.baseline_start_utc') }} as baseline_start_utc,
    {{ bi_utc('e.baseline_end_utc') }} as baseline_end_utc,
    e.line_code,
    l.line_name,
    e.scope,
    e.category,
    case e.category
        when 'process' then 'Process (SPC)'
        when 'equipment' then 'Equipment'
        when 'quality' then 'Quality (QC)'
        when 'recipe' then 'Recipe change'
        when 'material' then 'Paste batch'
        when 'maintenance' then 'Maintenance'
    end as category_label,
    case
        when e.category in ('recipe', 'material', 'maintenance') then 'factor'
        else 'metric'
    end as row_type,
    e.metric_name,
    e.unit,
    e.baseline_value,
    e.incident_value,
    e.delta,
    e.baseline_text,
    e.incident_text,
    case
        when e.category in ('recipe', 'material', 'maintenance') then e.baseline_text
        when e.baseline_text is not null
            then e.baseline_text || ' (' || round(e.baseline_value::numeric, 2) || ' %)'
        else round(e.baseline_value::numeric, 2)::text
    end as baseline_display,
    case
        when e.category in ('recipe', 'material', 'maintenance') then e.incident_text
        when e.incident_text is not null
            then e.incident_text || ' (' || round(e.incident_value::numeric, 2) || ' %)'
        else round(e.incident_value::numeric, 2)::text
    end as incident_display,
    e.baseline_n,
    e.incident_n,
    case
        when e.category in ('recipe', 'material', 'maintenance') then e.incident_value
    end as minutes_to_onset,
    case
        when e.category not in ('recipe', 'material', 'maintenance') then null
        when e.incident_value < 0 then 'before onset'
        when e.incident_value <= 30 then '≤ 30 min after'
        else 'after onset'
    end as onset_timing,
    e.completeness_pct
from {{ ref('mart_incident_evidence') }} as e
inner join {{ ref('mart_incident') }} as i
    on e.incident_id = i.incident_id
left join {{ ref('dim_line') }} as l
    on e.line_code = l.line_code
