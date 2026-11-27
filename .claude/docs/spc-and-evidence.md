# SPC, evidence, dashboard and AI report

Status: planned design. Thresholds marked "proposed" should be tuned against ground truth and updated here.

## Board metrics (`fct_board_reflow`)

| Metric | Definition | Illustrative spec |
|---|---|---|
| `peak_temp_c` | maximum board temperature | 235-250 °C |
| `tal_s` | time above liquidus (217 °C) | 45-90 s |
| `soak_time_s` | time from first reaching 150 °C to first reaching 200 °C | 60-120 s |
| `ramp_rate_c_per_s` | maximum rise over any 10 s window while heating | at most 3.0 °C/s |

- Each non-null sample covers the time until the next non-null sample.
- A board with more than 5 % missing temperature samples (proposed) is flagged unreliable and excluded from SPC.
- Spec limits live in the `spec_limits` seed. They are illustrative SAC305 values. IPC-7530 is profiling guidance; do not describe these numbers as mandated by it.

## Control limits (individuals and moving range)

Per line, product and metric, from the `spc_baseline` window only:

```
center = mean(x)
MRbar  = mean(|x_i - x_(i-1)|)        ordered by reflow_start_utc
sigma  = MRbar / 1.128
UCL    = center + 3 * sigma
LCL    = center - 3 * sigma
```

- **Frozen:** `spc_limits` is insert-only. A row is created once data exists beyond the baseline end, and is not recalculated afterwards.
- **Not keyed by recipe version.** Limits carry across recipe changes; otherwise S1 would define its own "normal" and disappear.
- Re-baselining is a deliberate act: edit the seed, then `--full-refresh` that model.

## Western Electric rules

| Rule | Signal (same side of center for 2-4) |
|---|---|
| 1 | 1 point beyond 3 sigma |
| 2 | 2 of 3 consecutive points beyond 2 sigma |
| 3 | 4 of 5 consecutive points beyond 1 sigma |
| 4 | 8 consecutive points on one side |

With four rules, a stable process still raises occasional signals. "In control" in tests therefore means no sustained cluster, not zero violations. Phase 1 criterion (proposed): on `SMT-02`, rule 1 on under 1 % of points and never 3 in a row.

## Capability

Within-window `sigma` from the average moving range:

```
Cp  = (USL - LSL) / (6 * sigma)
Cpk = min(USL - mean, mean - LSL) / (3 * sigma)
```

One-sided metrics (ramp rate) report Cpk only: `(USL - mean) / (3 * sigma)`. Show sample size next to every value, and no value for fewer than 25 points (proposed).

## Incident detection (Phase 3)

Incidents are derived from data only, never from the scenario files. Two independent triggers:

1. **Process:** at least 3 flagged points within 30 simulated minutes on one line and metric.
2. **Quality:** a p-chart of defect rate per line per simulated hour, `UCL = p + 3*sqrt(p(1-p)/n)` with `p` from the baseline, above the limit for 2 consecutive hours. S2 moves no thermal metric, so this trigger is required.

An incident closes after 60 simulated minutes without a signal. Overlapping triggers on one line merge. All thresholds are proposed.

## `mart_incident_evidence`

One row per evidence item.

| Column | Meaning |
|---|---|
| `evidence_id` | stable: `<incident_id>:<category>:<metric_name>:<line_code>` |
| `incident_id` | `INC-<line_code>-<start yyyymmddHHMM>` |
| `line_code` | line the value describes |
| `scope` | `affected` or `control` |
| `category` | `process`, `recipe`, `material`, `maintenance`, `quality` |
| `metric_name`, `unit` | what is measured |
| `baseline_value`, `incident_value`, `delta` | numeric comparison, nullable |
| `baseline_text`, `incident_text` | non-numeric changes such as batch code or recipe version |
| `baseline_n`, `incident_n` | sample sizes |
| `baseline_start_utc`, `baseline_end_utc`, `window_start_utc`, `window_end_utc` | windows compared |
| `completeness_pct` | QC coverage in the incident window |

The mart states observations, not verdicts. When both lines are affected (S2), both rows are `affected`. Use business codes, not UUIDs, in anything a person or the LLM reads.

## Dashboard (Streamlit + Plotly)

| Page | Content | Phase |
|---|---|---|
| SPC charts | I chart per line and metric, center/UCL/LCL, flagged points, Cp/Cpk | 1 |
| Data quality | duplicates, late records, nulls, completeness, freshness, last dbt test status | 2 |
| Incident evidence | baseline vs incident, affected vs control line | 3 |
| AI investigation | report with clickable evidence ids | 3 |

The dashboard reads Gold only, through service functions returning `ResultObject`. Show business codes, not UUIDs. Show an explicit empty or error state instead of a blank chart.

## AI investigation report (Phase 3)

Input: validated Gold JSON (the incident's evidence rows plus data quality status). Nothing else.

Sections: summary; ranked hypotheses; evidence for and against; ruled-out confounders; data gaps; next checks.

Output is structured: a list of claims, each `{section, text, evidence_ids[]}`.

**Providers**, selected by `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`:

- Unset: **template mode**, deterministic and used by tests.
- Set: any OpenAI-compatible chat completions endpoint. Only simulated Gold JSON is sent.

**Template ranking logic:** a factor (recipe change, material batch, equipment signal) is a candidate if it changed on the affected line at or shortly before the window. If an unaffected line had the same factor, rule it out. If all affected lines share it, count it in favor.

**Validator**, applied to every report:

1. Every claim cites at least one id, and all ids exist in the input. A data-gap claim about missing evidence is the only exception.
2. Every number in the claim text matches a numeric field of a cited row at the stated precision. Identifiers such as `SMT-03` are not numbers.
3. On failure, discard the LLM report, show the template report and say why.

The validator checks grounding, not reasoning. Label LLM output as such. If the latest dbt tests failed, show a warning above the report.
