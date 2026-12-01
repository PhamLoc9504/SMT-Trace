# SPC, evidence, dashboard and AI report

Status: board metrics, `spc_limits` and `spc_points` are built (Step 6, dbt). `mart_capability` and the dashboard (SPC, timeline and capability tabs) are built (Step 8). Incidents, evidence and the report are planned. Thresholds marked "proposed" should be tuned against ground truth and updated here.

## Board metrics (`fct_board_reflow`)

Computed in `silver.int_board_thermal_metrics`, joined into `gold.fct_board_reflow`.

| Metric | Definition | Illustrative spec |
|---|---|---|
| `peak_temp_c` | maximum board temperature | 235-250 °C |
| `tal_s` | time at or above liquidus (`>= 217 °C`) | 45-90 s |
| `soak_time_s` | time from first reaching 150 °C to first reaching 200 °C | 60-120 s |
| `ramp_rate_c_per_s` | maximum of `(T(t+10 s) - T(t)) / 10` with both samples at or before the peak | at most 3.0 °C/s |

- Each non-null sample covers the time until the next non-null sample (the last covers 0 s). With no nulls TAL is 2 s × samples ≥ 217 °C, as in `tests/simulation_summary.py`.
- Verified on `smoke`: baseline h0-8 peak 245.4 °C and TAL 61.6-61.8 s on both lines; `SMT-03` h12-18 peak 252.5 °C, TAL 73.7 s, 14/180 QC FAIL; `SMT-02` h12-18 245.5 °C, 61.8 s, 3/180.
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

- **Frozen:** `spc_limits` is insert-only (incremental, `append`, inserts only missing keys). It is not recalculated afterwards. Verified: a second `dbt build` inserts 0 rows and the table hash and `_computed_at` stay the same.
- **When it freezes (Step 7).** A line and product is ready only when **both** hold:
  - the gap-free offset prefix of `mes_production` contains a board of the line with `reflow_start_utc >= baseline_end_utc`;
  - the gap-free offset prefix of telemetry contains a sample of the line from a board that started at or after the end (`sample_ts_utc - elapsed_s`).

  `silver.int_lake_offset_prefix` gives, per source and partition, the highest offset up to which every offset from 0 is in Bronze. The simulator emits boards in simulated-time order, one partition per line key, so every message of a baseline board has a lower offset and is already loaded. This prevents freezing from h8 MES rows while h7 telemetry is missing or cut short (a cut-short board with no nulls would still count as reliable). Boards in the window still without telemetry after the gate are truly missing, not late. Assumption: topics start at offset 0 with no gaps (fresh topic, no transactional producer). If that fails, no limits appear (runbook).
- Known limit until Step 10: `spc_points` is rebuilt every run, so a board whose telemetry is still arriving can show briefly with truncated metrics and heal on the next run.
- **Not keyed by recipe version.** Limits carry across recipe changes; otherwise S1 would define its own "normal" and disappear.
- Re-baselining is a deliberate act: edit the seed, then `dbt build --full-refresh -s spc_limits+`.
- Only reliable boards count, in the baseline and in `spc_points`. Series order is `reflow_start_utc`, then `board_code`.
- Columns: line, product, metric, baseline window, `baseline_n`, `center`, `mr_bar`, `sigma`, `ucl`, `lcl`, `_computed_at`.

`spc_points` (one row per reliable board and metric): value, `moving_range`, the frozen `center`/`sigma`/`ucl`/`lcl`, `z`, `rule_1`..`rule_4`, `is_signal`, plus `recipe_version` and `batch_code` for display. Flags are null when no limits exist yet. The long metric list comes from the macro `board_metrics_long`, shared with `spc_limits`.

## Western Electric rules

| Rule | Signal (same side of center for 2-4) |
|---|---|
| 1 | 1 point beyond 3 sigma |
| 2 | 2 of 3 consecutive points beyond 2 sigma |
| 3 | 4 of 5 consecutive points beyond 1 sigma |
| 4 | 8 consecutive points on one side |

With four rules, a stable process still raises occasional signals. "In control" in tests therefore means no sustained cluster, not zero violations. Phase 1 criterion (proposed): on `SMT-02`, rule 1 on under 1 % of points and never 3 in a row.

A rule flags the point that completes the pattern: rule 2 counts the last 3 points, rule 3 the last 5, rule 4 the last 8, and the current point must be on the counted side.

Verified on `smoke`: `SMT-02` rule 1 on 0.00-0.69 % of points per metric, longest run 1 (criterion met). `SMT-03` peak: rule 1 on all 180 points in h12-18; TAL: 171 of 180.

## Capability

`gold.mart_capability` (Step 8): one row per line, product, metric and **recipe window** (windows defined in [data-model.md](data-model.md#capability-windows-mart_capability)). Within-window `sigma` from the average moving range:

```
sigma = mean(|x_i - x_(i-1)|) / 1.128     moving range restarts in each window
Cp    = (USL - LSL) / (6 * sigma)
Cpu   = (USL - mean) / (3 * sigma)
Cpl   = (mean - LSL) / (3 * sigma)
Cpk   = min(Cpu, Cpl)                     least() ignores nulls
```

- One-sided metrics (ramp rate, no LSL): `cp` and `cpl` are null, `cpk = cpu`.
- No index below `capability_min_n` points (var in `dbt_project.yml`, 25, proposed); `sample_n` and `mean` are still reported. Indices are rounded to 3 decimals.
- Windows are cut at recipe changes, not at incidents: incident detection is Phase 3, and ground truth may not enter the warehouse.
- Unit tests: `capability_splits_windows_at_any_recipe_change` (Cp 1.88, Cpk 1.253 → -0.752 by hand), `capability_one_sided_and_small_sample`. Singular test: Cpk never exceeds Cp.

Verified on `smoke` with the Phase 2 Step 1 faults (2 % duplicate telemetry, 1 % nulls). Peak temperature, Cpk; spec 235-250 °C, illustrative:

| Window | `SMT-02` (v1 throughout) | `SMT-03` |
|---|---|---|
| W1 h0-12 | 1.187 (n 360) | 1.327 (v1, n 360) |
| W2 h12-18 | 1.384 (n 180) | **-0.654** (v2 252 °C, mean 252.46, n 180) |
| W3 h18-open | 1.267 (n 180) | 1.250 (v3, n 180) |

- Without faults (Phase 1) the same cells were 1.186 / 1.329, 1.386 / -0.655 and 1.264 / 1.256. Nulls move only the third decimal.
- TAL stays inside its spec: `SMT-03` Cpk 2.367 → 2.114 → 2.347 while the mean moves 61.6 → 73.7 s. Soak time and ramp rate do not change.
- On `full` (window W2 = h30-38, n 240), with faults: `SMT-03` -0.690 (mean 252.48) against `SMT-02` 1.359. Without faults the values were -0.690 and 1.360. The shared batch there is `SP-0005`.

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

Phase 1 page as built (`dashboard/app.py`, one page with three tabs; the sidebar metric selector drives all of them):

1. **SPC charts (I-MR):** one I chart per line with the frozen CL, UCL and LCL (dashed), illustrative LSL/USL (dotted) and recipe-change markers. Rule 1 points are red `x`, rule 2-4 points amber diamonds. The MR chart below has MR̄ and `UCL = 3.267 · MR̄`. KPI row: points, rule 1 count, % any rule, frozen `baseline_n`.
2. **Root cause timeline:** one simulated-time axis with these lanes per line:
   - recipe version (`dim_recipe`);
   - batch in use (`fct_board_reflow`, with "(shared)" when more than one line used it);
   - maintenance (`fct_maintenance_event`).

   Below the lanes is the hourly QC defect rate per line, by the board's reflow hour. Tables:
   - SPC signal rate per line × recipe version × batch;
   - batches used by more than one line;
   - batch status history and maintenance (expanders).

   On `smoke`, `SP-0003` shows 0.0 % rule 1 on `SMT-02` and on `SMT-03` v1/v3, but 100 % on `SMT-03` v2. The page states observations only; it labels nothing as an incident or a cause.
3. **Capability:** `st.metric` cards (Cpk per line × window, with the delta against W1 and n in the help). A grouped bar chart of Cpk per window with reference lines at 1.0 and 1.33 ("illustrative target"), and the full `mart_capability` table.

Colors: categorical slots 1/2 (blue `SMT-02`, orange `SMT-03`) stepped for light and dark themes (validated), reserved status red/amber for signals, always with a distinct marker symbol. Tested by `tests/test_dashboard_app_integration.py` (Streamlit `AppTest`: all tabs for 3 metrics, error state without a database).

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
