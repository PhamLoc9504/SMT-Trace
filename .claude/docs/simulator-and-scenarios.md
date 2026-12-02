# Simulator and scenarios

Status: S1, the injected duplicate and null faults (Phase 2 Step 1), late QC with `--hold-late` / `--release-late` (Step 2), S2 on `full` (Step 4) and S3 on `full` (Step 5) are built in `src/smt_trace/simulator/` and verified. Numeric values are starting points; tune them in Phase 2 and update this file.

## Code layout

| Module | Role |
|---|---|
| `preset.py` | loads `scenarios/<preset>.yaml` |
| `generator.py` | pure: preset in, `Insert` / `Update` / `Telemetry` events out, in simulated-time order |
| `profile.py` | thermal profile of one board |
| `repository.py` | the only OLTP writer (audit rules) |
| `writer.py` | one `UnitOfWork` per simulated hour, then telemetry produce and flush; refuses non-empty OLTP (except `--release-late`); `select_events` holds or releases late QC |
| `ids.py` | `SMT_NAMESPACE`, `row_id()` |

Presets list plain shop-floor events (recipe changes, batch starts, maintenance). They never name a scenario. A board's telemetry is one event at its reflow start, carrying all its samples.

## Behavior

- Reads a preset YAML (`scenarios/smoke.yaml` or `full.yaml`) holding seed, start time, duration, timeline and fault rates.
- Advances a simulated clock and emits events in simulated-time order.
- Writes OLTP rows through the repository layer and `UnitOfWork`; publishes telemetry directly to Kafka.
- Speed is a multiplier (for example `60`) or `max` (no sleeping). Presets default to `max`.
- Start time is fixed: `2026-01-05T00:00:00Z`. All times below are simulated hours after it.

## Identifiers

```python
row_id = uuid.uuid5(SMT_NAMESPACE, f"{seed}|{table}|{business_code}")
```

- `SMT_NAMESPACE` is a constant committed in the code. Never use `uuid4`.
- Business codes come from per-line sequence counters, so they are deterministic too.
- Updates keep the same `id` and code.
- Different seeds give different ids for the same code.

## Volume

One board per line every 2 simulated minutes; about 165 samples per board.

| Preset | Duration | Boards (both lines) | Telemetry samples (about) | Use |
|---|---|---|---|---|
| `smoke` | 24 h | 1,440 | 0.24 M | development and e2e test |
| `full` | 120 h | 7,200 | 1.2 M | demo and full verification |

## Determinism

- Same seed and preset produce identical ids, codes and business values.
- Use a separate random generator per concern (process noise, QC, duplicates, nulls, lateness), so enabling a fault does not change the underlying data.
- Never use wall-clock time for business values.
- Audit columns, `_loaded_at` and Kafka offsets are **not** expected to match between runs; exclude them from comparisons.
- A replay requires empty OLTP, Kafka, lake and DWH volumes.

## Normal behavior

Recipe peak setpoint 245 °C. Board metrics vary around nominal with small Gaussian noise (peak sigma about 1.2 °C). Baseline defect rate about 1 %. Material batches roll over periodically on both lines. `create_by` and `update_by` are `simulator`.

As built:

- **Boards:** one per line every 2 min, `SMT-03` offset by 1 min. Work order every 240 boards per line.
- **Profile** (parametric, 165 samples every 2 s): preheat 25 → 150 °C at about 1.4 °C/s, soak 150 → 200 °C over about 90 s, ramp 1.0 °C/s to peak = recipe peak + N(0, 1.2), 15 s dwell, cool 1.5 °C/s; 3 % jitter per rate, 0.3 °C sample noise. Baseline TAL about 62 s; at 252 °C about 74 s. 8 zones mapped from conveyor speed (440 cm oven); zone setpoints derived from the recipe; `fan_rpm` 2400 ± 12.
- **QC:** one inspection per board, 15 min after reflow, `received_at` 1 min later. FAIL probability is 1 % plus up to 7 % that scales with the board's measured peak from 247 to 252 °C. Hot failures use thermal defect codes. Boards below 240 °C (only a worn fan gets there, S3) add up to 12 % cold failures (`COLD_JOINT`, `NON_WETTING`) at 235 °C. `void_pct` N(8, 2).
- **Batches:** `SP-0001...` numbered in start order, received (`RELEASED`) 2 h before first use, `IN_USE` at first use, `CONSUMED` when no line uses it any more.
- **Maintenance:** routine `PREVENTIVE` entries, inserted at start, updated with `ended_at_utc` 30 min later.
- **Random numbers:** `random.Random(f"{seed}|<concern>|<entity>")` per board and concern (`process`, `qc`, `batch`).

Verified smoke result (seed 20260105): SMT-03 in h12-18 mean peak 252.5 °C, TAL 73.7 s, 14/180 FAIL; SMT-02 in the same window 245.5 °C, 61.8 s, 3/180; baseline 245.4 °C on both lines.

**Baseline window for both presets: hours 0-8** (240 boards per line), with no scenario and no unusual change.

## Scenarios

Scenarios occupy separate time windows and separate material batches.

| ID | True cause | Window `full` | Window `smoke` | Distractor to rule out |
|---|---|---|---|---|
| S1 | Recipe peak setpoint on `SMT-03` raised 245 → 252 °C, later reverted | h 30-38 | h 12-18 | New paste batch starts on **both** lines at about the same time; `SMT-02` stays normal |
| S2 | Defective solder paste batch used on **both** lines | h 54-62 | not included | A routine maintenance entry on one line |
| S3 | `SMT-02` oven fan degrades gradually; maintenance repairs it | h 78-110 | not included | A normal batch rollover in the same window (`SMT-02`, h88) |

Expected signatures:

| ID | Thermal metrics | QC | Other systems |
|---|---|---|---|
| S1 | `SMT-03` peak and time above liquidus shift up sharply | `SMT-03` defect rate rises (about 8 %) | `recipe` version change on `SMT-03` only |
| S2 | no change | void and solder-ball defects rise on both lines | both lines share the batch; batch later `QUARANTINED` |
| S3 | `SMT-02` peak drifts down, variance grows | defect rate rises late in the window | `fan_rpm` falls; maintenance alarm, then repair |

Phase 1 implements S1 (including its distractor). S2 is built in Phase 2 Step 4, S3 in Step 5.

**S2 as built (`full` only):**
- **Batch fields.** A `batch_starts` entry may carry the paste's latent behaviour and its quarantine (`preset.BatchStart`):
  - `void_shift_pct` adds to the mean void %;
  - `paste_defect_pct` is an extra failure probability with `SOLDER_BALL` or `EXCESS_VOIDING`;
  - `quarantine_at_h` is when QA quarantines the batch.

  These fields are never written to OLTP: ERP learns of the problem only through the quarantine.
- **Timeline:**
  - h52: `SP-0008` received (`RELEASED`).
  - h54: both lines switch to it (`IN_USE`). `void_shift_pct: 7`, `paste_defect_pct: 10`.
  - h62: QA sets it `QUARANTINED` (priority `P_BATCH_HOLD`, before the batch switch at the same time). Both lines move to the fresh shared `SP-0009`.
  - A quarantined batch is never marked `CONSUMED`. A board on a quarantined batch makes the generator raise, as a preset guard.
  - Batch codes after h50 moved up by 2. S1's `SP-0005` is unchanged.
- **Distractor:** routine `PREVENTIVE` maintenance on `SMT-02` only at h57 (`MNT-SMT02-0003`, "Reflow zone blower and fan guard inspection").
- **QC model:** the same draws in the same order, so boards on normal batches keep byte-identical values (the smoke digest is unchanged).
  - Failure: base 1 % → hot (by peak) → paste (by batch) → PASS.
  - Void: N(8 + shift, 2).
- **Generated signature** (h54-62 against baseline h0-8):

| Line | Fail rate | Paste defects | Mean void % | Mean peak / TAL |
|---|---|---|---|---|
| `SMT-02` | 9.58 % (23/240), baseline 1.25 % | 21 | 15.03, baseline 7.95 | 245.53 °C / 62.0 s, baseline 245.36 / 61.6 |
| `SMT-03` | 5.83 % (14/240), baseline 0.00 % | 14 | 15.07, baseline 8.07 | 245.54 °C / 62.0 s, baseline 245.45 / 61.8 |

- **Proof:**
  - `tests/test_scenario_s2.py`: shared batch, no thermal move, fail and void rise on both lines, `IN_USE → QUARANTINED` with no later use, a single-line distractor, free text clean;
  - `tests/test_gold_services_integration.py::test_quarantined_shared_batch_stands_out_on_every_line_that_used_it`: data-driven on Gold.
  - `smoke_e2e.py` check `S2 shared paste batch` (Step 6, `full`).
- **Rate choice:** `paste_defect_pct` is 10, not 6. At 6 this seed gives `SMT-03` only 3.75 % in the window, weaker than S1's signature. Kept in the Step 6 review (below).

**S3 as built (`full` only):**
- **Equipment state.** The preset section `fan_wear: [{line_code: SMT-02, start_h: 78, repair_h: 110, rpm_loss_pct: 20}]` (`preset.FanWear`). It is latent: nothing writes it to OLTP. Only its effects reach telemetry, QC and the maintenance log.
  - The generator's `_fan_loss` grows linearly from 0 at h78 to 0.20 just before h110, and is 0 from the repair on.
  - `profile.board_profile(..., fan_loss)`:
    - peak = setpoint + N(0, 1.2·(1 + 5·loss)) − 40·loss (°C);
    - `fan_rpm` = 2400·(1 − loss) + N(0, 12·(1 + 10·loss)).

    TAL falls with the peak. The constants are illustrative.
  - The draws are the same in number and order, so with `loss = 0` every value is exactly the same: the smoke digest and the S1/S2 values are unchanged.
- **QC model:** a cold branch after paste and before PASS, on the same single draw. Probability `0.12 · clamp((240 − peak) / 5)`, defects `COLD_JOINT` or `NON_WETTING`. Healthy boards (245 ± 1.2 °C) never reach it.
- **Timeline** (`SMT-02` only; `SMT-03` is the control line):
  - h78: the blower starts losing speed.
  - h88: routine batch rollover `SP-0010 → SP-0012` (the distractor). The drift had started before it and continues on the same batch.
  - h100: `MNT-SMT02-0006` `INSPECTION`, "Blower speed low alarm on reflow zones 6-7; blower checked and alarm reset" (20 min). The fan is not fixed.
  - h110: `MNT-SMT02-0007` `CORRECTIVE`, "Reflow zone 6-7 blower motor and bearing replaced" (45 min). Fan, peak and QC are normal again.
  - Preset changes: the SMT-02 rollover moved from h110 to h112, so the recovery does not coincide with a batch change (batch codes are unchanged). SMT-02 maintenance codes after h92.5 moved up by 2 (`MNT-SMT02-0003` of S2 is unchanged).
- **Generated signature** (`SMT-02`, against baseline h0-8: fan 2400 rpm, peak 245.36 °C sd 1.28, TAL 61.6 s, fail 1.25 %):

| SMT-02 hours | Mean fan (rpm) | Mean peak / sd (°C) | Fail rate | Cold defects |
|---|---|---|---|---|
| h78-86 | 2340 | 244.60 / 1.45 | 1.67 % | 0 |
| h102-110 | 1980 | 238.43 / 2.35 | 5.83 % (14/240) | 12 of 14 |
| h110-114 (after the repair) | 2400 | 245.35 / 1.31 | 0.83 % | 0 |

  - Fan by 4 h block: 2370, 2310, 2250, 2190, 2130, 2070, 2010, 1950.
  - SPC (peak, baseline-frozen limits): rules 2/3 cover ≥ 30 % of an hour's points from h84, rule 1 from h90. Rule 1 reaches 80-100 % from h99.
  - `SMT-03` over h78-110 stays at 2400 rpm and 245.3-245.5 °C, with no cold defect.
- **Proof:**
  - `tests/test_scenario_s3.py`: gradual fan fall and recovery; peak drift, spread and TAL; trend rules before rule 1 (computed in the test on baseline limits); cold failures late, not early; control line unchanged; alarm then repair on the affected line only; the rollover comes after the drift started; free text clean;
  - `tests/test_profile.py`: `fan_loss = 0` gives the default profile;
  - `tests/test_gold_services_integration.py::test_low_fan_hours_run_cold_until_a_corrective_repair_restores_the_fan`: data-driven on Gold;
  - `smoke_e2e.py` check `S3 fan drift and repair` (Step 6, `full`).

**Step 6 tuning review.** The constants were reviewed against the generated data and the e2e checks. **No value changed**: every scenario clears its threshold with margin on this seed (the data is deterministic). Changing a value would move ids or values for no gain.

| Constant (where) | Value | Measured against its threshold |
|---|---|---|
| S1 recipe change (`full.yaml`, `smoke.yaml`) | 245 → 252 °C | rule 1 on 100 % of the window points; Cpk −0.65 / −0.69 against > 1.0 on the control line |
| S2 `paste_defect_pct` / `void_shift_pct` (`full.yaml`) | 10 / 7 | defect 9.58 / 5.83 % against ≥ 4 %; void +7.1 / +7.0 against ≥ +4 |
| S3 `rpm_loss_pct` (`full.yaml`) | 20 | fan −19 % in the last 2 h against ≥ 15 % |
| S3 fan physics (`profile.py`) | 40 °C per unit loss, sigma gain 5 | trend rules lead rule 1 by 6 h against ≥ 3 h |
| Cold QC (`generator.py`) | 12 % at 235 °C, onset 240 °C | late fail 5.8 % against ≥ 4 %; early 1.7 % against < 3 %; no healthy board reaches it |
| Unreliable board (`fct_board_reflow`) | > 5 % temperature nulls | worst board 4.85 % on `full`, so `baseline_n` stays 240 |
| `capability_min_n` (`dbt_project.yml`) | 25 | the smallest window has 180 points |
| Faults (`faults:`) | 2 % duplicates, 1 % nulls, 5 % late QC at 2-12 h | user requirements and spec |

The Phase 3 incident thresholds (3 flagged points in 30 min, p-chart for 2 hours) are still proposed. They are tuned when Phase 3 builds incident detection.

S1 timelines as built: shared batch on both lines at h11.75 (`smoke`) / h29.75 (`full`); `SMT-03` recipe v2 (252 °C) at h12 / h30, v3 (245 °C) at h18 / h38. `smoke` also has own batches per line at h0 and h22 and maintenance at h20 and h21; `full` has per-line rollovers about every 12 h and daily maintenance (see the preset files).

## Injected data faults (Phase 2)

| Fault | Rate | How | Where it is handled |
|---|---|---|---|
| Duplicate events | 2 % of telemetry messages | the same message is produced twice | Silver dedup on `event_id` |
| Late QC records | 5 % of inspections, delayed 2-12 simulated hours | inserted later with the original `inspected_at_local` and a later `received_at_local` | incremental facts, completeness % |
| Nulls | 1 % of eligible non-key values (`board_temp_c`, `fan_rpm`, `void_pct`, `supplier`) | field set to null | flagged in Silver; board metrics marked unreliable if too many samples are missing |
| Time zone mismatch | all MES and QC rows (present from Phase 1) | stored as UTC+8 | Silver conversion |

The 2 % and 1 % rates are user requirements. The late-record share (5 %) and delay (2-12 h) are proposed values.

CDC topics can also repeat messages after a restart; the dedup rules cover that even though the simulator does not inject it.

**Built (Phase 2 Step 1): duplicates and nulls.**
- **Configuration:** the preset section `faults: {duplicate_telemetry_pct: 2, null_pct: 1}` in both presets (`preset.Faults`). Without the section nothing is injected, and the smoke stream is byte-identical to Phase 1 (`test_zero_faults_reproduce_the_phase1_stream` pins the digest).
- **Each fault has its own random generator,** so enabling one changes no process value, QC result, id or other fault:
  - nulls `seed|nulls|<board_code>` (per sample: `board_temp_c`, then `fan_rpm`), `seed|nulls|<inspection_code>` (`void_pct`), `seed|nulls|<batch_code>` (`supplier`);
  - duplicates `seed|duplicates|<board_code>`.
- **QC failure** still follows the board's true profile peak, not the nulled telemetry. `void_pct` is always drawn first, so the QC random stream is unchanged.
- **A duplicate** is an identical copy placed right after its original in `Telemetry.messages`. `writer.py` produces every message, so the copy gets its own Kafka offset, exactly like a producer retry.

| Preset | Duplicate messages | Null `board_temp_c` | Null `fan_rpm` | Null `void_pct` | Null `supplier` |
|---|---|---|---|---|---|
| `smoke` (237,600 samples) | 4,844 (2.04 %) | 2,428 | 2,396 | 12 of 1,440 | 0 of 5 |
| `full` (1,188,000 samples) | 23,913 | 12,075 | 11,841 | 66 of 7,200 | 0 |

- **Reliability:** at most 7 null temperatures on one board on `smoke` (4.24 %) and 8 on `full` (4.85 %), so no board crosses the 5 % unreliable threshold and `baseline_n` stays 240.
- **Pipeline:** Silver removes every duplicate (`stg_telemetry` keeps the earliest offset), keeps nulls as null, and the metrics skip null samples (each non-null sample covers until the next one). No dbt change was needed.
- **Verification:**
  - the counts live in `ground_truth.yaml` → `injected_faults`, kept equal to the generator by `tests/test_injected_faults.py`;
  - `smoke_e2e.py` (check `injected faults handled`) proves them in Bronze and Silver: distinct Bronze offsets minus Silver samples = duplicates, and the null counts match.

**Late records at maximum speed:** everything can land before the first pipeline run, hiding lateness. The simulator therefore supports `--hold-late` (keep late records back) and a later `--release-late`, so a test can run the pipeline in between.

**Built (Phase 2 Step 2): late QC.**
- **Configuration:** `late_qc_pct: 5` in the `faults:` section of both presets (`preset.Faults.late_qc_pct`, default 0).
- **Own random generator** `seed|late|<inspection_code>`:
  - first draw: is the record late (`< 5 %`);
  - second draw: the delay, a whole number of minutes, uniform over 120-720 (`LATE_QC_MIN_DELAY_MIN`, `LATE_QC_MAX_DELAY_MIN`).
- **What stays the same:** the inspection's id, code, result, defect, `void_pct` and `inspected_at_local`. Only `received_at_local` becomes inspection + delay, instead of + 1 min.
- **When it is written:** the generator pushes the row back into its event heap, so it is emitted (`Insert.late = True`) at its received time, still in simulated-time order. Records due after `duration_h` are still emitted, and the stream ends with the last one (`smoke` h33.6).
- **Isolation:** no other event changes (`test_late_qc_moves_only_the_entry_time`). Without the setting, the smoke stream keeps the Phase 1 digest.
- **Hold and release** (`writer.select_events`):
  - `--hold-late` writes everything except `Insert.late`;
  - `--release-late` regenerates the same stream and writes only those rows, at maximum speed. Their ids are deterministic, so they are the same rows.
  - Release refuses when OLTP has no boards or when any late id is already in `qc_inspection`. It loads the live board ids from OLTP for the reference check.
- **Lake:** the sink partitions QC by `received_at_local`, so late rows land in later hour partitions.

| Preset | Inspections | Late (`late_qc`) | Delay min-max |
|---|---|---|---|
| `smoke` | 1,440 | 69 (4.79 %) | 121-705 min |
| `full` | 7,200 | 348 (4.83 %) | 121-717 min |

- **Pipeline:**
  - `fct_qc_inspection` and `fct_board_reflow` are incremental by load time, so released records are picked up whatever their delay;
  - `fct_qc_inspection.is_late` flags them (more than 60 min);
  - `gold.mart_qc_completeness` shows the gap while they are held ([data-model.md](data-model.md#incremental-and-late-data)).
- **Verification:** `smoke_e2e.py --reset` holds, checks the held state, releases, then checks `late QC and completeness` and `incremental = full rebuild`.

## Ground truth

`scenarios/ground_truth.yaml` records, per scenario: id, line codes, window, true cause, distractor, affected metrics. It also records the counts of injected faults per preset (`injected_faults.smoke`, `injected_faults.full`).

Only tests and verification scripts read it. It must never be loaded into any database, shown in the dashboard or sent to an LLM. Free-text fields the simulator writes (`description`, `changed_by`) must stay realistic and must not name the scenario or its cause.
