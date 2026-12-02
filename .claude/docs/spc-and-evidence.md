# SPC, evidence, dashboard and AI report

Status: board metrics, `spc_limits` and `spc_points` are built (Step 6, dbt). `mart_capability` and the dashboard (SPC, timeline and capability tabs) are built (Step 8). Phase 3 built incident detection (`mart_incident`), the evidence mart (`mart_incident_evidence`), the Incident evidence tab and the grounded report (template, validator, optional LLM). The incident thresholds were tuned on `smoke` and `full` data and remain proposed.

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
- **S3 does not show in capability** (Step 5). `SMT-02` W3 (h38-open, v1, n 2460) is Cpk 1.397, mean 243.87 °C. The sigma comes from the moving range, which measures short-term (board-to-board) spread, and a slow drift barely moves it. The lower mean then sits closer to the middle of the 235-250 spec. A recipe window spans the whole drift, so the drift is visible on the I chart (rules 2-4, then 1) and on the timeline, not in Cpk.

## Incident detection (Phase 3)

`gold.mart_incident`, rebuilt each run from Gold only, never from the scenario files. Thresholds are dbt vars in `dbt_project.yml` (proposed, tuned as below).

1. **Process trigger** (`spc_points`, where flags exist). Per line, product and metric, a window `range between 30 min preceding and current row` (`incident_signal_window_min`).
   - A point signals when its window holds ≥ 3 rule-1 points (`incident_rule_1_min`) or ≥ 8 points with rule 2 or 3 (`incident_trend_min`).
   - The signal runs from the first to the last flagged point of that window.
   - Rule 4 is not used: alone it fires on a stable process.
2. **Quality trigger** (`fct_qc_inspection` ⋈ `fct_board_reflow`, by the board's reflow time). One p-chart per line.
   - Bins: `date_bin('2 hours', reflow_start_utc, baseline_start_utc)` (`incident_qc_bin_h`).
   - `p0` = baseline fails / baseline boards, **pooled per product** over every line's `spc_baseline` window. SMT-03 has 0/240 baseline fails, so a per-line `p0` would make its limit 0.
   - A bin with n ≥ 20 boards (`incident_qc_bin_min_n`) is flagged when `p > p0 + 3·sqrt(p0(1-p0)/n)`.
   - 2 flagged bins in a row (`incident_qc_bins_in_row`) form a signal from the first bin's start to the last bin's end.
3. **Merge** (gaps and islands). Per line, signals ordered by start open a new incident when they start more than 120 min (`incident_close_gap_min`) after the running maximum end.
4. **Output**:
   - `incident_id = INC-<line>-<yyyymmddHHMM of start, UTC>`;
   - the window;
   - `triggers` (`process`, `quality`, `both`) and `signal_metrics` (sorted, with `defect_rate` for quality);
   - `process_signal_n`, `quality_bins_n`;
   - `status`: `closed` once the line has boards 120 min past the end, else `open`.

**Why these thresholds.** Measured with read-only queries on `full` and the generator for `smoke` QC:

| Candidate rule | Result |
|---|---|
| ≥ 3 flagged points (rules 1-4) in 30 min (the spec's proposal) | fires on every metric all week, mostly from rule 4 |
| ≥ 3 rule-1 points in 30 min | only S1 (SMT-03 h30-38) and S3 (SMT-02 from h86) |
| ≥ 8 rule-2/3 points in 30 min | only S1 and S3 (from h84); no false positive on soak or ramp |
| Hourly p-chart (n = 30), 2 h in a row | 2 fails in an hour exceed the limit, giving a false positive on SMT-02 at h76-77 (`full`) |
| 2 h bins (n = 60), 2 in a row, pooled `p0` = 3/480 = 0.63 % | `full`: S1 SMT-03 h30-34, S2 SMT-02 h54-62 and SMT-03 h54-58, S3 SMT-02 h104-110. `smoke`: S1 only. No false positive |
| Close gap 60 min | S3 splits: a trend burst at h84.5-84.8, then 76 quiet minutes before the sustained drift from h86. The gap was **raised to 120 min** (one QC bin). Other incidents on a line are at least 22 h apart |

Result on `full`, 4 incidents:

| Incident | Window (sim h) | Triggers | Signals |
|---|---|---|---|
| `INC-SMT-03-202601060600` (S1) | h30.0-38.0 | both | defect_rate, peak_temp_c, tal_s |
| `INC-SMT-02-202601070600` (S2) | h54-62 | quality | defect_rate |
| `INC-SMT-03-202601070600` (S2) | h54-58 | quality | defect_rate |
| `INC-SMT-02-202601081228` (S3) | h84.5-110 | both | defect_rate, peak_temp_c, tal_s |

**Phase 4 tuning review** (`full`, read-only queries; no var changed). Smoke and full both pass `smoke_e2e`: smoke has 1 incident (S1), full has 4, and there are no false positives.

| Threshold | Value | Closest non-incident data (`full`) | Margin |
|---|---|---|---|
| `incident_rule_1_min` | 3 in 30 min | at most 2 rule-1 points in any 30 min outside the incidents (± 2 h) | 1 point |
| `incident_trend_min` | 8 in 30 min | at most 5 rule-2/3 points | 3 points |
| `incident_close_gap_min` | 120 min | S3's largest internal gap is 76 min; incidents on one line are ≥ 22 h apart | 44 min inside, wide outside |
| `incident_qc_bins_in_row` | 2 bins (p-chart limit 3.68 % at n = 60, i.e. 3 fails of 60) | single flagged bins outside the scenarios: SMT-03 h68 and h72, SMT-02 h76. None is next to another flagged bin (SMT-03 h68 and h72 have an unflagged bin between them) | 1 bin. This is the tightest margin |

- **Not 3 bins in a row:** S2 on SMT-03 has exactly 2 flagged bins (h54-58), so 3 in a row would lose that detection.
- **Not a lower limit:** a lower limit, or hourly bins, gives false positives (see the table above).
- **Kept as is:** the data is deterministic, so this is correct for both presets, but a different seed could produce a false QC incident. Treat the quality trigger as the first thing to retune.

**Loader and pipeline timings** (`full`):
- **Loader:** one file per transaction with `COPY`, with no batching change.
- **DAG runs:** a scheduled run takes 2-5 min, most of it `dbt build`.
- **Full `dbt build`:** 4.6 min.
- **Backfill:** of the S1 window, 42 files and 82,154 rows in about 7 s; the DAG run after it took 93 s.

The id is a function of Gold facts only, so an incremental and a full rebuild give the same ids. Unit tests: `incident_merges_signals_within_the_gap_and_splits_after` and `incident_qc_needs_two_flagged_bins_in_a_row`.

## `mart_incident_evidence`

One row per incident × line of the incident's product × item, long format. Every line of the product is compared, so the control line sits next to the affected one.

| Column | Meaning |
|---|---|
| `evidence_id` | stable: `<incident_id>:<category>:<metric_name>:<line_code>` |
| `incident_id` | `INC-<line_code>-<start yyyymmddHHMM>` |
| `line_code` | line the value describes |
| `scope` | `affected` when the line has its own incident overlapping this window, else `control` (S2: both lines are `affected`) |
| `category` | `process`, `equipment`, `quality` (metric rows); `recipe`, `material`, `maintenance` (factor rows) |
| `metric_name`, `unit` | what is measured; factor rows: `v<version>`, the batch code or the maintenance code, unit `min` |
| `baseline_value`, `incident_value`, `delta` | 2 decimals. Factor rows: `incident_value` = minutes from the incident start to the factor's start on that line (negative = before the onset) |
| `baseline_text`, `incident_text` | recipe `v1 · 245 °C` → `v2 · 252 °C`; previous batch → current batch status; maintenance `event_type · description`; top defect code per window |
| `baseline_n`, `incident_n` | points, boards or inspections behind the values (fails for `top_defect_code`) |
| `baseline_start_utc`, `baseline_end_utc`, `window_start_utc`, `window_end_utc` | windows compared: the `spc_baseline` seed and the incident `[start, end)` |
| `completeness_pct` | QC coverage of the line in the window's reflow hours: Σ `boards_inspected` / Σ `boards_reflowed` from `gold.mart_qc_completeness` ([formula](data-model.md#incremental-and-late-data)) |

Row catalogue:

| Category | Rows (per line) | Source |
|---|---|---|
| `process` | mean of `peak_temp_c`, `tal_s`, `soak_time_s`, `ramp_rate_c_per_s`, and `<metric>_signal_pct` (% of points with any rule) | `spc_points` |
| `equipment` | `mean_fan_rpm` | `fct_board_reflow` |
| `quality` | `defect_rate_pct`, `mean_void_pct`, `top_defect_code` (text = the most frequent code, value = its share of fails, %) | `fct_qc_inspection` by reflow time |
| `recipe` | each version that starts on the line from 240 min before the start (`incident_factor_lookback_min`) to the end | `dim_recipe` |
| `material` | each batch first used on the line in that range; `baseline_text` = the line's previous batch, `incident_text` = the batch's current status | `fct_board_reflow`, `dim_material_batch` |
| `maintenance` | each entry starting on the line in that range | `fct_maintenance_event` |

The mart states observations, not verdicts. Use business codes, not UUIDs, in anything a person or the LLM reads. Measured on `full`:
- S1: SMT-03 peak 245.45 → 252.48 °C against SMT-02 245.36 → 245.43. Recipe `v2` at 0 min. `SP-0005` at -15 / -14 min on both lines.
- S2: defect rate 1.25 → 9.58 % (SMT-02) and 0.00 → 5.83 % (SMT-03), void about 8 → 15 %. `SP-0008` QUARANTINED at 0 / +1 min. `MNT-SMT02-0003` at +180 min.
- S3: SMT-02 fan 2399.94 → 2111.70 rpm against SMT-03 -0.01. `SP-0012` at +212 min. CORRECTIVE `MNT-SMT02-0007` at +1532 min, the window end.

## Dashboard (Streamlit + Plotly)

| Page | Content | Phase |
|---|---|---|
| SPC charts | I chart per line and metric, center/UCL/LCL, flagged points, Cp/Cpk | 1 |
| Data quality | built (Step 3): latest dbt run banner and recent runs (`mart_dbt_test_run`); duplicates, nulls, unreliable boards, late records, completeness and freshness per source (`mart_data_quality`). Completeness also in the Timeline tab's QC hover | 2 |
| Incident evidence | built (Phase 3): incident selector, evidence per category (affected and control lines side by side), factors with minutes to onset, QC completeness, dbt status warning, and the report with its evidence ids | 3 |

**Power BI (primary BI layer).** Since the Power BI step, Power BI Desktop on the host imports the flat dbt tables `gold.bi_*` (`bi_spc_series`, `bi_timeline_hourly`, `bi_batch_qc_summary`, `bi_capability_windows`, `bi_incident_evidence`, `bi_data_quality_summary`).
- The tables carry the same numbers as the Streamlit pages: frozen limits, MR limit, `signal_rule` / `signal_severity`, capability band, and evidence with `onset_timing`.
- Pages and model: [bi/README.md](../../bi/README.md).
- The Streamlit app below is now the optional dev UI (Compose profile `dev-ui`). It keeps the grounded report, because the validator is Python.

The dashboard reads Gold only, through service functions returning `ResultObject`. Show business codes, not UUIDs. Show an explicit empty or error state instead of a blank chart.

Phase 1 page as built (`dashboard/app.py`, one page with three tabs; the sidebar metric selector drives all of them):

1. **SPC charts (I-MR):** one I chart per line with the frozen CL, UCL and LCL (dashed), illustrative LSL/USL (dotted) and recipe-change markers. Rule 1 points are red `x`, rule 2-4 points amber diamonds. The MR chart below has MR̄ and `UCL = 3.267 · MR̄`. KPI row: points, rule 1 count, % any rule, frozen `baseline_n`.
2. **Root cause timeline:** one simulated-time axis with these lanes per line:
   - recipe version (`dim_recipe`);
   - batch in use (`fct_board_reflow`, with "(shared)" when more than one line used it, and "· QUARANTINED" when the batch's current ERP status is quarantined, Step 4);
   - maintenance (`fct_maintenance_event`).

   Below the lanes are the hourly QC defect rate per line, by the board's reflow hour, and the hourly oven fan speed (`services.gold.fetch_fan_hourly`, the mean of `fct_board_reflow.mean_fan_rpm`, with the lowest board in the hover, Step 5). Fan speed is an equipment signal shown on the timeline, not an SPC metric, so `spc_limits` keeps 4 metrics. Tables:
   - SPC signal rate per line × recipe version × batch (thermal evidence);
   - QC by line and batch (`services.gold.fetch_qc_by_batch`, Step 4): inspected boards, defect %, paste defects (`SOLDER_BALL`, `EXCESS_VOIDING`), mean void %, lines using the batch, current status (material evidence);
   - batches used by more than one line;
   - batch status history and maintenance (expanders).

   - **On `smoke`:** `SP-0003` shows 0.0 % rule 1 on `SMT-02` and on `SMT-03` v1/v3, but 100 % on `SMT-03` v2.
   - **On `full` (S2):** the batch lane shows `SP-0008 (shared) · QUARANTINED` on both lines over h54-62, with a maintenance mark on `SMT-02` only (h57). QC by batch shows `SP-0008` at 9.58 % defects (21 paste) and 15.0 % mean void on `SMT-02`, 5.83 % (14 paste) and 15.1 % on `SMT-03`, against about 1 % and 8 % void for every other batch. Thermal SPC and capability show no change.
   - **On `full` (S3):** the `SMT-02` fan line falls steadily from 2400 rpm at h78 to about 1950 rpm at h109, then jumps back to 2400 after the `CORRECTIVE` mark at h110. The `INSPECTION` mark at h100 changes nothing. `SMT-03` stays flat. The QC rate on `SMT-02` rises to 4-6 % from h96. The `SP-0012` batch lane starts at h88, after the fan had already fallen.
     - On the SPC tab (peak, `SMT-02`), amber rule 2-4 points appear from about h82, and red rule 1 points dominate from h90 to h110. MR also widens.
     - Rule counts by 4 h block (rule 1 / rule 3): h80-84 2 / 3, h84-88 11 / 48, h88-92 34 / 82, h96-100 84 / 119, h104-108 108 / 120 (of 120 points).
   - The page states observations only; it labels nothing as an incident or a cause.
3. **Capability:** `st.metric` cards (Cpk per line × window, with the delta against W1 and n in the help). A grouped bar chart of Cpk per window with reference lines at 1.0 and 1.33 ("illustrative target"), and the full `mart_capability` table.

Colors: categorical slots 1/2 (blue `SMT-02`, orange `SMT-03`) stepped for light and dark themes (validated), reserved status red/amber for signals, always with a distinct marker symbol. Tested by `tests/test_dashboard_app_integration.py` (Streamlit `AppTest`: all tabs for 3 metrics, error state without a database).

### Incident evidence tab (Phase 3)

Tab 5 of `dashboard/app.py`. Tables only (no chart), so RAM stays flat.
- **Selector:** one entry per incident: id, line, window, triggers and status (`services.gold.fetch_incidents`).
- **Warnings:** a warning when the latest dbt run (`fetch_latest_dbt_run`) is not `pass` or none is recorded.
- **Header:** the signal metrics and QC completeness per line (`completeness_pct`).
- **One table per category** (process, equipment, quality). One row per metric, with each line's baseline, incident, delta and n side by side, affected lines first.
- **Factor table:** recipe, batch and maintenance rows sorted by minutes to onset.
- **Report section:**
  - the claims by section, each with its evidence ids;
  - a selector that shows any cited row in full;
  - with `LLM_*` set, the button "Ask the LLM".
- **Empty and error states:** explicit for no incidents, no evidence and a failed query.

## AI investigation report (Phase 3)

Input: the incident's `mart_incident` row, its `mart_incident_evidence` rows, and the latest dbt run status. Nothing else; ground truth never.

Sections: summary, hypotheses (ranked), evidence, ruled_out, data_gaps, next_checks. Output is a list of claims `{section, text, evidence_ids[]}` (`smt_trace.report.template.Claim`).

### Template (`report/template.py`, default, deterministic, offline)

**Candidates:**
- **recipe:** a version with a setpoint change starting on an affected line at most 30 min after the onset. The mart already limits it to 240 min before.
- **material:** a batch starting on an affected line in that range.
- **maintenance:** an entry starting on an affected line in that range.
- **equipment:** the incident line's `mean_fan_rpm` at least 5 % below its baseline.

Factor rows of different lines are "the same factor" when they share the batch code, the new setpoint text, or the maintenance type and description.

**For:**
- the factor is present on every affected line;
- the batch is QUARANTINED;
- every control line's fan is unchanged;
- a CORRECTIVE repair starts within 30 min of the window end (the signals stop after it).

**Against, which rules the candidate out:**
- a control line had the same factor without an incident of its own;
- the factor is on only some affected lines.

**Ranking.** The hypotheses (candidates without an against) rank by (for − against), and ties go to the order recipe, material, equipment, maintenance.

**Other sections:**
- **ruled_out:** the rejected candidates, plus every factor on an affected line that started more than 30 min after the onset. Such a factor cannot have started the incident, for example the S3 rollover at +212 min or the S2 maintenance at +180 min.
- **evidence:** defect rate, void, top defect code, fan, and each signalling SPC metric, with every line side by side.
- **data_gaps:** `completeness_pct < 100` on any line, no dbt run recorded, or a latest run that is not `pass`.
- **next_checks:** fixed text per top category.

Every number in the text is formatted from a cited row's field.

Result on `full` (`smoke_e2e`, check `incident report grounded`), 0 validator problems:

| Incident | Top hypothesis | Ruled out |
|---|---|---|
| S1 SMT-03 | recipe (`v1 · 245 °C → v2 · 252 °C`, 0 min) | material `SP-0005` (control line SMT-02 had it) |
| S2 SMT-02 and SMT-03 | material `SP-0008` (both lines, QUARANTINED) | material `SP-0007` (one line only); maintenance `MNT-SMT02-0003` (+180 min) |
| S3 SMT-02 | equipment (fan -288.24 rpm, control unchanged, CORRECTIVE at the window end) | material `SP-0012` (+212 min), maintenance after the onset |

### Validator (`report/validator.py`)

Applied to every report, template or LLM. `validate(claims, evidence) -> list[str]`, where an empty list means grounded.

1. **Sections and ids.** Every claim names a known section and cites at least one id, and all ids exist in the input. A `data_gaps` claim about missing evidence may cite none, but then it may hold no number.
2. **Numbers.** Every number in the text matches a field of a cited row at the written precision. The fields are `baseline_value`, `incident_value`, `delta`, `baseline_n`, `incident_n` and `completeness_pct`; the sign is ignored, and at most 2 decimals are allowed (`252.5` matches 252.48, but `252.4` and `252.480` do not). A number in a cited row's text also counts (`252` in `v2 · 252 °C`).
3. **Codes are not numbers:** `SMT-03`, `SP-0008`, `v2`, `INC-…`, `MNT-SMT02-0003`, `zones 6-7`.
4. **Times.** A `YYYY-MM-DD HH:MM` time must equal one of the cited rows' window or baseline times.

The validator checks grounding, not reasoning.

### LLM mode (`report/llm.py`, optional)

- **Enabled** only when `common.config.llm_settings()` finds `LLM_BASE_URL` and `LLM_MODEL`. `LLM_API_KEY` is optional.
- **Request:** stdlib `urllib` POST to `{LLM_BASE_URL}/chat/completions` (`temperature` 0, timeout 60 s). The payload is a system prompt plus the incident, its evidence rows (codes, no UUIDs, times as `YYYY-MM-DD HH:MM`) and the dbt status, and the model must answer `{"claims": [...]}`.
- **Fallback.** A network error, an HTTP error, a parse error or any validator problem discards the answer. The page shows the template report and the reason.
- **When it runs:** only on the button press, and its output is labelled "LLM output".

Tests (no network): `tests/test_report_template.py`, `tests/test_report_validator.py`, `tests/test_report_llm.py`.
