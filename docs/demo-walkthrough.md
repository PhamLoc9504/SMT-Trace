# Demo walkthrough (about 20 minutes)

A linear script that shows SMT-Trace end to end on the `full` preset (5 simulated days, scenarios S1, S2 and S3). Commands are Windows PowerShell from the repository root. Each step says what to look at; **Ghi chú** lines are Vietnamese notes for the presenter.

All times in the data are **simulated** UTC. The preset starts at `2026-01-05 00:00`, so "h30" is `2026-01-06 06:00`.

## 0. Before the audience arrives (10-12 min, unattended)

```powershell
uv sync
uv run python scripts/generate_env.py   # first time only
# WARNING: deletes all local data, then replays full with late QC held back and released
uv run --env-file .env python scripts/smoke_e2e.py --reset --preset full
```

Expect `PASSED 18/18` at the end. Open the Airflow UI (http://127.0.0.1:8080) and Power BI Desktop with `bi/smt-trace.pbix` (or build it from [bi/README.md](../bi/README.md)).

> **Ghi chú:** `--reset` xoá toàn bộ dữ liệu local, dựng lại stack, phát lại preset `full` (giữ lại phiếu QC trễ, chạy DAG, rồi thả phiếu trễ và chạy DAG lần nữa), sau đó chạy 18 kiểm tra. Hãy chạy trước buổi demo vì mất khoảng 10 phút.

## 1. The problem (1 min)

Two reflow lines, one product. During the week, three deviations happen, each with a believable distractor:
- **S1:** a recipe change;
- **S2:** a bad paste batch;
- **S3:** a wearing oven blower.

The platform has to find the deviations from data alone and separate each cause from its distractor. The answers live in `scenarios/ground_truth.yaml`. Only the tests read that file; the warehouse, Power BI and the report never do.

> **Ghi chú:** nhấn mạnh rằng ground truth không bao giờ vào database, Power BI hay LLM. Pipeline chỉ dựa trên dữ liệu.

## 2. The pipeline is live (2 min)

```powershell
docker compose ps                                                     # 7 services, no dashboard (optional)
docker compose exec airflow airflow dags list-runs smt_pipeline -o plain | Select-Object -First 4
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select source, count(*) as files, sum(row_count) as rows from bronze.load_manifest group by 1 order by 1"
```

What to show: CDC changes and telemetry went OLTP → Kafka → Parquet lake → Bronze. 7200 boards and about 1.2 M telemetry rows. The DAG runs every 5 minutes.

> **Ghi chú:** dữ liệu đi qua Debezium → Kafka → RustFS (Parquet) → Bronze. Silver khử trùng và đổi sang UTC; Gold có SCD2, fact incremental và SPC với giới hạn đóng băng từ baseline h0-8.

## 3. Incidents detected from data (2 min)

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select incident_id, line_code, window_start_utc, window_end_utc, triggers, signal_metrics from gold.mart_incident order by window_start_utc, line_code"
```

Expect 4 rows: S1 on SMT-03 (h30-38), S2 on SMT-02 (h54-62) and SMT-03 (h54-58), S3 on SMT-02 (h84.5-110).
- **Process trigger:** SPC rule-1 or trend clusters within 30 min.
- **Quality trigger:** a QC p-chart in 2 h bins, 2 bins in a row.

> **Ghi chú:** không có sự cố giả ở baseline hay ở line đối chứng. Ngưỡng là dbt var `incident_*`, đã tinh chỉnh bằng dữ liệu (xem spc-and-evidence.md).

## 4. Three stories in the evidence (6 min)

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select incident_id, line_code, scope, category, metric_name, baseline_value, incident_value, delta, baseline_text, incident_text from gold.mart_incident_evidence where category in ('recipe','material','maintenance') or metric_name in ('peak_temp_c','defect_rate_pct','mean_void_pct','mean_fan_rpm') order by incident_id, category, line_code"
```

| Story | Look at | Conclusion |
|---|---|---|
| **S1** `INC-SMT-03-202601060600` | SMT-03 peak 245.45 → 252.48 °C, but control SMT-02 unchanged. Recipe `v2` (`v1 · 245 °C → v2 · 252 °C`) at 0 min. Batch `SP-0005` at -15 min on SMT-03 **and** -14 min on SMT-02 | The recipe is the cause. The batch is ruled out, because the control line used it and stayed normal |
| **S2** `INC-SMT-02-202601070600`, `INC-SMT-03-202601070600` | Defect rate 1.25 → 9.58 % (SMT-02) and 0.00 → 5.83 % (SMT-03), void about 8 → 15 %, thermal flat. `SP-0008` on both lines at 0 / +1 min, status `QUARANTINED`. `MNT-SMT02-0003` at +180 min | The shared paste batch is the cause. The maintenance came after the onset, on one line only |
| **S3** `INC-SMT-02-202601081228` | SMT-02 fan 2399.94 → 2111.70 rpm (about 1935 at the end) against SMT-03 -0.01. Peak 245.36 → 240.61, cold joints rise. `SP-0012` at +212 min. CORRECTIVE `MNT-SMT02-0007` at +1532 min (h110, the window end) | Equipment wear is the cause, and the repair ends the incident. The batch rollover is ruled out |

> **Ghi chú:** dòng "factor" có `incident_value` là số phút từ lúc khởi phát (âm là trước). Yếu tố bắt đầu sau khởi phát hơn 30 phút thì không thể là nguyên nhân. Mỗi sự cố có dòng cho **cả hai line**, nên luôn so được line bị ảnh hưởng với line đối chứng.

## 5. Power BI Desktop (4 min)

Refresh (Home → Refresh), then walk the 4 pages ([bi/README.md](../bi/README.md)):
1. **SPC Monitoring:** pick Peak temperature. The SMT-03 jump at h30-38 is red `Rule 1`. The SMT-02 drift from about h84 is amber `Rule 2-4` before turning red.
2. **Root Cause & Batches:**
   - The hourly defect % and fan speed. Mark the `SP-0008` rows (`is_shared`, `QUARANTINED`, 9.58 / 5.83 %).
   - The SMT-02 fan falls from h78 and jumps back at h110.
3. **Process Capability:** W2 (the S1 window). SMT-03 has Cpk -0.69 (band `< 1.00`) against SMT-02 at 1.359. Note that S3 does not show in Cpk: the drift spans one recipe window and Cpk uses within-window sigma.
4. **Incident Evidence & Data Quality:**
   - A slicer on `incident_label`. The factor table is sorted by `minutes_to_onset`, with `onset_timing`.
   - The data quality table: 23,913 duplicates dropped, 348 late QC arrived, completeness 100 %.

Reconciliation numbers: `bi_spc_series` 28,800 rows. Σ boards 7200, and Σ inspected 7200.

> **Ghi chú:** Power BI đọc các bảng phẳng `gold.bi_*` (chế độ Import, server `127.0.0.1:5434`, database `dwh`). Thời gian là UTC không múi giờ, không có UUID. Bảng được dbt swap nguyên khối nên refresh lúc nào cũng đọc được.

## 6. Grounded report, optional (2 min)

```powershell
docker compose --profile dev-ui up -d --wait dashboard
start http://127.0.0.1:8501
```

On the tab **Incident evidence**, pick the S3 incident:
- **Leading hypothesis:** equipment (fan down on SMT-02, control unchanged, CORRECTIVE repair at the window end).
- **Ruled out:** `SP-0012` (+212 min).
- Every sentence lists the evidence ids it cites, and "Show a cited evidence row" opens one.
- With `LLM_BASE_URL` and `LLM_MODEL` set, "Ask the LLM" sends only this incident's Gold rows. An answer with an uncited number or an unknown id is discarded, and the template report is shown with the reason.

> **Ghi chú:** validator kiểm mọi con số trong câu có khớp một trường của dòng được trích không (đúng số chữ số thập phân), và mọi id có tồn tại không. Mã như `SMT-03`, `SP-0008`, `v2` không bị coi là số.

```powershell
docker compose --profile dev-ui stop dashboard   # back to the headless stack
```

## 7. Backfill: reprocess a window idempotently (3 min)

```powershell
docker compose exec airflow airflow dags pause smt_pipeline
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14 --dry-run
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14   # again: same result
docker compose exec airflow airflow dags unpause smt_pipeline
docker compose exec airflow airflow dags trigger smt_pipeline
```

- The dry run lists 42 files (MES, QC, recipe, telemetry). Each real run reloads them in about 7 s.
- After the triggered DAG run, show that nothing moved:

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select count(*) from bronze.telemetry"   # 1211913, as before
uv run --env-file .env python scripts/smoke_e2e.py --preset full                                  # PASSED 18/18
```

The `incremental = full rebuild` check proves that the facts recomputed from the reloaded rows equal a full rebuild.

> **Ghi chú:** mỗi file được thay đúng trong một transaction (xoá manifest và dòng Bronze, COPY lại), nên chạy hai lần không nhân đôi dữ liệu. `_loaded_at` mới khiến fact incremental tính lại các board bị chạm (485 board ở cửa sổ S1). Nhớ tạm dừng DAG trong lúc backfill và unpause để run được trigger chạy.

## Wrap-up

- **Data engineering:** CDC with Debezium, at-least-once lake delivery, an idempotent manifest loader and backfill, SCD2 from CDC history, and incremental facts that equal a full rebuild.
- **Data quality:** injected duplicates, nulls and late records are all handled and measured. Every dbt run is audited.
- **Analytics:** frozen SPC limits, a data-driven incident trigger, and evidence with control lines.
- **AI with guardrails:** an LLM is optional and never trusted without citations that the validator accepts.
- **Spec limits** are illustrative SAC305 values, not mandated by IPC-7530.
