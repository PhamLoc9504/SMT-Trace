# Simulator and scenarios

Status: S1 and the injected duplicate and null faults (Phase 2 Step 1) are built in `src/smt_trace/simulator/` and verified. Late QC, S2 and S3 are planned. Numeric values are starting points; tune them in Phase 2 and update this file.

## Code layout

| Module | Role |
|---|---|
| `preset.py` | loads `scenarios/<preset>.yaml` |
| `generator.py` | pure: preset in, `Insert` / `Update` / `Telemetry` events out, in simulated-time order |
| `profile.py` | thermal profile of one board |
| `repository.py` | the only OLTP writer (audit rules) |
| `writer.py` | one `UnitOfWork` per simulated hour, then telemetry produce and flush; refuses non-empty OLTP |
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
- **QC:** one inspection per board, 15 min after reflow, `received_at` 1 min later. FAIL probability is 1 % plus up to 7 % that scales with the board's measured peak from 247 to 252 °C. Hot failures use thermal defect codes. `void_pct` N(8, 2).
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
| S3 | `SMT-02` oven fan degrades gradually; maintenance repairs it | h 78-110 | not included | A normal batch rollover in the same window |

Expected signatures:

| ID | Thermal metrics | QC | Other systems |
|---|---|---|---|
| S1 | `SMT-03` peak and time above liquidus shift up sharply | `SMT-03` defect rate rises (about 8 %) | `recipe` version change on `SMT-03` only |
| S2 | no change | void and solder-ball defects rise on both lines | both lines share the batch; batch later `QUARANTINED` |
| S3 | `SMT-02` peak drifts down, variance grows | defect rate rises late in the window | `fan_rpm` falls; maintenance alarm, then repair |

Phase 1 implements S1 (including its distractor) only. S2 and S3 arrive in Phase 2.

S1 timelines as built: shared batch on both lines at h11.75 (`smoke`) / h29.75 (`full`); `SMT-03` recipe v2 (252 °C) at h12 / h30, v3 (245 °C) at h18 / h38. `smoke` also has own batches per line at h0 and h22 and maintenance at h20 and h21; `full` has per-line rollovers about every 12 h and daily maintenance (see the preset files).

## Injected data faults (Phase 2)

| Fault | Rate | How | Where it is handled |
|---|---|---|---|
| Duplicate events | 2 % of telemetry messages | the same message is produced twice | Silver dedup on `event_id` |
| Late QC records | 5 % of inspections, delayed 2-12 simulated hours | inserted later with the original `inspected_at_local` and a later `received_at_local` | incremental facts, completeness % |
| Nulls | 1 % of eligible non-key values (`board_temp_c`, `fan_rpm`, `void_pct`, `supplier`) | field set to null | flagged in Silver; board metrics marked unreliable if too many samples are missing |
| Time zone mismatch | all MES and QC rows (present from Phase 1) | stored as UTC+8 | Silver conversion |

The 2 % and 1 % rates are user requirements. The late-record share and delay are proposed values.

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

## Ground truth

`scenarios/ground_truth.yaml` records, per scenario: id, line codes, window, true cause, distractor, affected metrics. It also records the counts of injected faults per preset (`injected_faults.smoke`, `injected_faults.full`).

Only tests and verification scripts read it. It must never be loaded into any database, shown in the dashboard or sent to an LLM. Free-text fields the simulator writes (`description`, `changed_by`) must stay realistic and must not name the scenario or its cause.
