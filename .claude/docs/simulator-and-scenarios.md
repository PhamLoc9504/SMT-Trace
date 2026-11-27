# Simulator and scenarios

Status: planned design. Numeric values are starting points; tune them in Phase 1 and 2 and update this file.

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

## Injected data faults (Phase 2)

| Fault | Rate | How | Where it is handled |
|---|---|---|---|
| Duplicate events | 2 % of telemetry messages | the same message is produced twice | Silver dedup on `event_id` |
| Late QC records | 5 % of inspections, delayed 2-12 simulated hours | inserted later with the original `inspected_at_local` and a later `received_at_local` | incremental facts, completeness % |
| Nulls | 1 % of eligible non-key values (`board_temp_c`, `fan_rpm`, `void_pct`, `supplier`) | field set to null | flagged in Silver; board metrics marked unreliable if too many samples are missing |
| Time zone mismatch | all MES and QC rows (present from Phase 1) | stored as UTC+8 | Silver conversion |

The 2 % and 1 % rates are user requirements. The late-record share and delay are proposed values.

CDC topics can also repeat messages after a restart; the dedup rules cover that even though the simulator does not inject it.

**Late records at maximum speed:** everything can land before the first pipeline run, hiding lateness. The simulator therefore supports `--hold-late` (keep late records back) and a later `--release-late`, so a test can run the pipeline in between.

## Ground truth

`scenarios/ground_truth.yaml` records, per scenario: id, line codes, window, true cause, distractor, affected metrics, and the counts of injected faults.

Only tests and verification scripts read it. It must never be loaded into any database, shown in the dashboard or sent to an LLM. Free-text fields the simulator writes (`description`, `changed_by`) must stay realistic and must not name the scenario or its cause.
