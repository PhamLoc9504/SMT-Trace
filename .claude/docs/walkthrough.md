# Walkthrough: tự kiểm tra và theo dõi dữ liệu qua từng tầng

Status: đúng với Phase 1 đã hoàn tất (CDC, lake, Bronze, dbt Silver/Gold, DAG Airflow `smt_pipeline`, `mart_capability`, dashboard Streamlit ở A10, kiểm tra end-to-end `smoke_e2e.py` và CI ở Phần D).

Luồng dữ liệu:

```
OLTP ─Debezium─> Kafka ─lake-sink─> RustFS (Parquet) ─loader─> Bronze ─dbt─> Silver ─dbt─> Gold
                                          └──── Airflow smt_pipeline, mỗi 5 phút ────┘
```

Theo dõi một recipe và hai board qua mọi tầng (preset `smoke`):

| Đối tượng | Ý nghĩa |
|---|---|
| `RCP-X72-SMT03` | v1 → v2 (252 °C, h12) → v3 (245 °C, h18) |
| `X72-SMT03-000360` | reflow 11:59 UTC, recipe v1, peak 245.2 °C |
| `X72-SMT03-000361` | reflow 12:01 UTC, recipe v2, peak 251.2 °C (board đầu tiên của S1) |

Lưu ý: chạy bằng **PowerShell**; dùng `127.0.0.1`, không dùng `localhost`; dùng `curl.exe` (trong PowerShell `curl` là tên của lệnh khác). Lệnh Kafka có in thêm một dòng về KIP-848, bỏ qua được.

## Phần A — Xem dữ liệu ở từng tầng (không sửa gì)

### A0. Giao diện web

- RustFS console: http://127.0.0.1:9001 (đăng nhập bằng `RUSTFS_ACCESS_KEY` / `RUSTFS_SECRET_KEY` trong `.env`).
- Airflow: http://127.0.0.1:8080 → DAG `smt_pipeline` (hai task `load_bronze` → `run_dbt`). Bấm vào một run, chọn task, mở tab Logs để xem loader nạp bao nhiêu file và kết quả `dbt build`.
- Dashboard: http://127.0.0.1:8501 (xem A10).
- DBeaver: OLTP `127.0.0.1:5433` (db và user `oltp`), DWH `127.0.0.1:5434` (db và user `dwh`); mật khẩu trong `.env`.

```powershell
docker compose ps
docker stats --no-stream
```

### A1. OLTP chỉ giữ trạng thái hiện tại

```powershell
docker compose exec postgres-oltp psql -U oltp -d oltp -c "select recipe_code, recipe_version, peak_setpoint_c, effective_at_utc from recipe"
docker compose exec postgres-oltp psql -U oltp -d oltp -c "select board_code, reflow_start_local from mes_production where board_code in ('X72-SMT03-000360','X72-SMT03-000361')"
```

- SMT-03 chỉ còn **v3**: mỗi lần đổi recipe là update đè lên dòng cũ, nên v1 và v2 không còn trong OLTP.
- Giờ reflow là giờ nhà máy (UTC+8): 19:59 và 20:01.

### A2. Debezium

```powershell
curl.exe -s http://127.0.0.1:8083/connectors/smt-oltp/status
docker compose exec postgres-oltp psql -U oltp -d oltp -c "select slot_name, plugin, active from pg_replication_slots"
```

Connector và task đều phải `RUNNING`; slot `smt_oltp` có `active = t`.

### A3. Kafka còn giữ đủ lịch sử mà OLTP đã mất

```powershell
docker compose exec -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server localhost:19092 --topic smt.public.recipe --from-beginning --max-messages 4 --timeout-ms 15000 --formatter-property print.offset=true
docker compose exec -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server localhost:19092 --topic smt.telemetry.reflow --from-beginning --max-messages 3 --timeout-ms 15000
docker compose exec -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:19092 --describe --group smt-lake-sink
```

- Topic recipe có 4 message, mỗi message có `before` và `after`. Offset 2 và 3 là hai lần đổi v1 → v2 → v3.
- Thời gian trong message là epoch micro giây.
- `LAG = 0` ở mọi partition nghĩa là lake-sink đã đọc hết.

### A4. Lake (RustFS)

- Trong console, mở `smt-lake/recipe/`: có `dt=2026-01-05/hour=00`, `hour=12`, `hour=18`, ứng với ba lần recipe thay đổi (partition theo giờ nghiệp vụ, không theo giờ ghi).

```powershell
uv run --env-file .env python scripts/check_lake.py
docker compose logs lake-sink --tail 20
```

### A5. Bronze: JSON thô kèm nguồn gốc file và offset

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select source, count(*) files, sum(row_count) rows from bronze.load_manifest group by 1"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select _file_key, _kafka_offset, payload->>'op' op, payload->'after'->>'recipe_version' v from bronze.recipe order by _kafka_offset"
docker compose exec airflow airflow dags trigger smt_pipeline   # chạy lại: log của load_bronze báo "loaded 0 new file(s)"
```

### A6. Silver: ép kiểu, khử trùng, đổi sang UTC

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select board_code, reflow_start_utc from silver.stg_mes_production where board_code in ('X72-SMT03-000360','X72-SMT03-000361')"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select recipe_code, recipe_version, effective_at_utc, op, _source_lsn from silver.stg_recipe_history order by _source_lsn"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select count(*), count(distinct event_id) from silver.stg_telemetry"
```

19:59 và 20:01 giờ nhà máy thành **11:59 và 12:01 UTC**.

### A7. Gold: SCD2, fact và SPC

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select line_code, recipe_version, valid_from_utc, valid_to_utc, is_current from gold.dim_recipe order by 1, 3"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select board_code, recipe_version, batch_code, round(peak_temp_c::numeric,1) peak, tal_s from gold.fct_board_reflow where board_code in ('X72-SMT03-000360','X72-SMT03-000361')"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select line_code, metric_name, baseline_n, round(center::numeric,2) center, round(lcl::numeric,2) lcl, round(ucl::numeric,2) ucl from gold.spc_limits order by 2, 1"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select board_code, round(value::numeric,1) value, round(z::numeric,1) z, rule_1 from gold.spc_points where line_code='SMT-03' and metric_name='peak_temp_c' and reflow_start_utc between '2026-01-05 11:50+00' and '2026-01-05 12:10+00' order by reflow_start_utc"
```

- Board 360 gắn với v1, board 361 gắn với v2: board được ghép với version recipe có hiệu lực lúc nó reflow.
- Từ 12:01, `rule_1` bật liên tục.

### A8. Sơ đồ lineage bronze → silver → gold

```powershell
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt docs generate
docker compose cp airflow:/tmp/dbt/target/manifest.json dbt/target/manifest.json
docker compose cp airflow:/tmp/dbt/target/catalog.json dbt/target/catalog.json
uv run python scripts/build_dbt_docs.py
start .\dbt-docs.html
```

- Script in ra `every model, source, seed and column is documented`; nếu thiếu mô tả, nó liệt kê từng model hoặc cột còn thiếu.
- Đầu trang là Overview, ngay dưới là sơ đồ lineage: màu nâu là Bronze, xám là Silver, vàng là Gold, xanh là seed. Rê chuột lên một node để tô sáng toàn bộ upstream và downstream của nó; bấm vào node để nhảy tới thẻ của model đó. Nút "Actual size" hiện sơ đồ ở kích thước thật (cuộn ngang được).
- Mỗi thẻ có upstream/downstream, test, bảng cột (kiểu dữ liệu lấy từ database, mô tả, test của từng cột) và SQL gốc.
- Ô tìm kiếm lọc theo tên model hoặc tên cột (thử `batch_version_key`).
- `dbt-docs.html` chỉ để xem và đã nằm trong `.gitignore`. Mô tả gốc nằm trong các file yml và `dbt/models/docs.md`.

### A9. Điều kiện chốt baseline (offset liền mạch)

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select * from silver.int_lake_offset_prefix order by 1, 2"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select line_code, metric_name, baseline_n, _computed_at from gold.spc_limits order by 1, 2"
```

- `last_contiguous_offset` là offset cao nhất mà mọi offset từ 0 tới nó đều đã có trong Bronze. Sau khi chạy xong, nó bằng `max_loaded_offset` (không có lỗ hổng).
- `spc_limits` chỉ được chốt khi phần liền mạch này của **cả** MES và telemetry đã chứa một board bắt đầu sau h8 trên line đó. Vì vậy `baseline_n` luôn là **240**, kể cả khi chạy thời gian thực.

### A10. Capability và dashboard

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select line_code, window_seq w, recipe_version v, sample_n n, round(mean::numeric,2) mean, cp, cpk from gold.mart_capability where metric_name='peak_temp_c' order by 2, 1"
start http://127.0.0.1:8501
```

- `mart_capability` chia thời gian thành các **cửa sổ recipe**. Mỗi lần recipe đổi trên bất kỳ line nào là bắt đầu một cửa sổ mới, nên ở `smoke` có W1 h0-12, W2 h12-18 và W3 h18-hết. Cả hai line được đo trong cùng các cửa sổ: SMT-02 không đổi recipe nên là đối chứng cùng thời gian.
- Cửa sổ được cắt từ dữ liệu (`dim_recipe`), không lấy từ ground truth, và không mang nhãn "incident".
- Kết quả peak: SMT-03 Cpk 1.329 → **-0.655** (W2, v2 252 °C, mean 252.46 > USL 250) → 1.256. SMT-02 giữ 1.186 / 1.386 / 1.264.
- Dashboard có ba tab, chọn metric ở sidebar:
  1. **SPC charts (I-MR):**
     - mỗi line một I chart, với CL/UCL/LCL đóng băng, LSL/USL nét chấm và vạch đổi recipe;
     - điểm rule 1 là dấu `x` đỏ, rule 2-4 là hình thoi vàng;
     - bên dưới là MR chart.
  2. **Root cause timeline:**
     - các lane recipe, batch và bảo trì cho từng line, cùng tỉ lệ lỗi QC theo giờ;
     - bảng tỉ lệ tín hiệu theo line × recipe × batch: `SP-0003` dùng chung cho cả hai line, nhưng chỉ bật rule 1 khi SMT-03 chạy v2 (0 % trên SMT-02).
  3. **Capability:** thẻ Cpk theo line × cửa sổ (kèm delta so với W1), biểu đồ cột và bảng đầy đủ.
- RAM đo trên `smoke`: khoảng 65 MiB khi chưa ai mở trang, khoảng 131 MiB khi mở trình duyệt và bấm qua cả ba tab, peak 144 MiB (giới hạn 256 MiB):

```powershell
docker stats --no-stream smt-trace-dashboard-1
docker compose exec dashboard cat /sys/fs/cgroup/memory.peak
```

## Phần B — Tự tạo thay đổi và theo nó qua pipeline (hoàn tác được)

### B1. Xoá mềm một bản ghi QC

```powershell
docker compose exec postgres-oltp psql -U oltp -d oltp -c "update qc_inspection set is_delete = true, update_date = now(), update_by = 'manual-test' where inspection_code = 'QC-X72-SMT03-000361-1'"
# đợi khoảng 35 giây (lake-sink ghi file mỗi 30 giây)
docker compose exec -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-get-offsets.sh --bootstrap-server localhost:19092 --topic smt.public.qc_inspection
uv run --env-file .env python -m smt_trace.loader     # "loaded 1 new file(s)"
docker compose exec airflow /home/airflow/dbt-venv/bin/dbt build -s +fct_qc_inspection
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select count(*) from gold.fct_qc_inspection"    # 1439
```

- Offset của topic QC tăng thêm 1; `fct_qc_inspection` còn 1439 dòng.
- **Hoàn tác:** chạy lại lệnh `update` với `is_delete = false`, đợi khoảng 35 giây, rồi chạy loader và `dbt build`. Số dòng quay về 1440: bản ghi được khôi phục sẽ xuất hiện lại.
- `check_lake.py` vẫn pass sau thí nghiệm (số id không đổi).

### B2. Chạy lặp lại không bị trùng

- Loader chạy hai lần liên tiếp: lần hai nạp 0 file.
- `dbt build` chạy hai lần: `spc_limits` báo `INSERT 0 0` (limit không bị tính lại).

## Phần C — Chạy lại từ đầu, xem dữ liệu chảy thời gian thực

Phần này **xoá toàn bộ dữ liệu local**.

```powershell
docker compose down -v
docker compose up -d --wait
uv run --env-file .env python scripts/register_connector.py     # bắt buộc chạy trước simulator
docker compose run --rm simulator --preset smoke --speed 120    # terminal 1, khoảng 12 phút
```

Trong lúc simulator chạy:

- **Terminal 2:** `docker compose logs -f lake-sink`; khoảng 30 giây lại có một dòng "flushed ...".
- **Terminal 3 / Airflow UI:** DAG `smt_pipeline` tự chạy mỗi 5 phút (nhớ `airflow dags unpause smt_pipeline` ngay sau `register_connector.py`). Sau mỗi run, số board trong Gold tăng dần; chạy truy vấn ở A9 để xem offset liền mạch tăng theo.
- **Run đầu tiên sau khi dữ liệu vượt h8** (khoảng phút thứ 4 ở `--speed 120`): `spc_limits` có dữ liệu, `baseline_n = 240`, và từ đó không đổi (`_computed_at` giữ nguyên).
- **Khoảng phút thứ 6** (sau h12): các điểm của SMT-03 bắt đầu bật `rule_1`.
- **Khi xong:** 1440 board, 237.600 dòng telemetry, SMT-03 trong h12-18 có peak 252.5 °C và TAL 73.7 s. Chạy thêm `scripts/check_lake.py`, rồi trigger một run cuối để chắc chắn mọi file đã vào Bronze.

Trước Step 7 có một race: limit được chốt ngay khi một board MES vượt h8, trong khi telemetry của vài board cuối baseline có thể chưa vào Bronze. Từ Step 7, điều kiện offset liền mạch (A9) chặn trường hợp này.

## Phần D — Kiểm tra end-to-end và CI

### D1. Một lệnh kiểm tra toàn bộ câu chuyện S1

```powershell
uv run --env-file .env python scripts/smoke_e2e.py
```

Script chỉ đọc, không sửa gì, chạy khoảng 30 giây. Nó in một bảng 18 dòng `CHECK | RESULT | DETAIL`. Trên `smoke`, hai dòng S2 và S3 là `SKIP`, vì hai kịch bản này chỉ có ở `full`. SKIP không tính là lỗi, nên dòng cuối là `PASSED 16/16 (2 skipped)`. Trên `full` thì là `PASSED 18/18`. Exit code 0 nghĩa là đạt.

| Dòng | Ý nghĩa |
|---|---|
| pipeline complete | mọi file trên lake đã vào Bronze (chạy loader lần nữa cũng nạp 0 file) và Gold có đủ 1440 board |
| spc_limits frozen | 8 dòng limit (2 line × 4 metric), mỗi dòng `baseline_n = 240` |
| S1 window, affected line | SMT-03 trong h12-18: cả 180 board đều chạy recipe v2 và đều bật rule 1 |
| S1 window, control line | SMT-02 trong cùng khoảng: 0/180 board bật rule 1 |
| capability (Cpk) | cửa sổ W2 của `mart_capability` trùng đúng h12-18; Cpk SMT-03 là -0.655 (< 0), SMT-02 là 1.386 (> 1.0) |
| shared batch ruled out | `SP-0003` bắt đầu trên cả hai line ngay trước h12 nhưng SMT-02 vẫn 0 % rule 1, nên loại được |
| injected faults handled | Silver giữ đúng 237.600 mẫu telemetry. Số offset khác nhau trong Bronze trừ đi số mẫu Silver đúng bằng số bản trùng đã chèn (4.844). Số null của `board_temp_c`, `fan_rpm`, `void_pct`, `supplier` khớp `ground_truth.yaml`: null được giữ nguyên, không bị điền giá trị |
| late QC and completeness | `fct_qc_inspection` có đúng 1440 phiếu (mỗi board một phiếu), trong đó 69 phiếu `is_late` như `ground_truth.yaml`, trễ 120-720 phút; mọi giờ trong `mart_qc_completeness` đều 100 % |
| incremental = full rebuild | compile SQL `--full-refresh` của hai bảng fact, rồi so bằng `EXCEPT ALL` hai chiều với bảng thật (trong transaction chỉ đọc): 0 dòng khác nhau, tức chạy incremental cho kết quả giống hệt build lại từ đầu |
| data quality mart | `gold.mart_data_quality` khớp `ground_truth.yaml`: 4.844 bản trùng telemetry (cộng số dòng sink đọc lại, nếu có), số null, 69 phiếu trễ, độ đầy đủ 1440/1440, và đủ mốc thời gian độ mới cho 6 nguồn |
| dbt test results recorded | `gold.mart_dbt_test_run` có lần `dbt build` mới nhất và lần chạy Airflow mới nhất, cả hai `pass`, các số đếm cộng lại đúng bằng tổng số test |
| no foreign keys | không có FOREIGN KEY ở OLTP lẫn DWH (gồm cả schema `audit`) |
| dashboard | health trả `ok`, trang chủ trả 200, code trong container trùng với repo (so SHA-256), `AppTest` render đủ 4 tab không lỗi |

- Kỳ vọng (cửa sổ S1, line bị ảnh hưởng, line đối chứng, thời điểm batch dùng chung) được đọc từ preset và `scenarios/ground_truth.yaml`. Script kiểm tra được phép đọc ground truth, nhưng không bao giờ ghi nó vào database, dashboard hay LLM.
- Nếu một dòng FAIL, cột DETAIL nói lý do (ví dụ "dashboard image is stale" → build lại image dashboard) và exit code là 1. Thiếu `--env-file .env` thì exit code là 2.
- Thử nhanh nhánh lỗi: `--preset full` trên dữ liệu `smoke` sẽ có 8/13 dòng FAIL (sai số board, sai cửa sổ, sai số lỗi chèn, số phiếu QC trễ và các số trong mart chất lượng).

### D1b. Lỗi dữ liệu được chèn có chủ đích (Phase 2 Step 1)

Cả hai preset đều có mục `faults:`: 2 % message telemetry bị gửi hai lần, 1 % giá trị bị null (`board_temp_c`, `fan_rpm`, `void_pct`, `supplier`). Mỗi loại lỗi dùng bộ sinh ngẫu nhiên riêng, nên dữ liệu gốc (nhiệt độ, kết quả QC, id) không đổi. Bỏ mục `faults:` thì luồng dữ liệu giống hệt Phase 1, và test có khoá digest để chứng minh.

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select count(*) bronze_rows, count(distinct (_kafka_partition, _kafka_offset)) offsets, count(distinct payload->>'event_id') event_ids from bronze.telemetry"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select count(*) samples, count(*) filter (where board_temp_c is null) null_temp, count(*) filter (where fan_rpm is null) null_fan from silver.stg_telemetry"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select board_code, sample_count, temp_null_count, round(missing_temp_pct::numeric,2) pct, is_reliable from gold.fct_board_reflow order by temp_null_count desc limit 3"
```

- Bronze có nhiều dòng hơn Silver: các bản trùng mang cùng `event_id` nhưng offset Kafka khác. Silver chỉ giữ bản có offset nhỏ nhất.
- Board có nhiều null nhất chỉ thiếu 7 mẫu (4.24 %), dưới ngưỡng 5 %, nên mọi board vẫn `is_reliable` và `baseline_n` vẫn là 240.

### D1c. QC đến muộn và fact incremental (Phase 2 Step 2)

5 % phiếu QC (`late_qc_pct: 5`) được nhập vào hệ thống trễ 2-12 giờ mô phỏng:
- `inspected_at_local` giữ nguyên, chỉ `received_at_local` lùi về sau;
- id, kết quả và `void_pct` không đổi.

Ở `--speed max`, mọi thứ ghi xong trong vài giây, nên muốn thấy khoảng trống phải giữ chúng lại:

```powershell
docker compose run --rm simulator --preset smoke --hold-late      # ghi mọi thứ trừ 69 phiếu trễ
uv run --env-file .env python scripts/check_lake.py
docker compose exec airflow airflow dags trigger smt_pipeline     # đợi run xong (Airflow UI)
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select sum(boards_inspected) inspected, sum(boards_reflowed) reflowed, round(100.0*sum(boards_inspected)/sum(boards_reflowed),2) pct, count(*) filter (where completeness_pct < 100) hours_short from gold.mart_qc_completeness"
docker compose run --rm simulator --preset smoke --release-late   # chỉ ghi 69 phiếu đã giữ lại
uv run --env-file .env python scripts/check_lake.py
docker compose exec airflow airflow dags trigger smt_pipeline
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select count(*) inspections, count(*) filter (where is_late) late, min(lateness_min) filter (where is_late) min_late, max(lateness_min) max_late from gold.fct_qc_inspection"
```

- **Lúc đang giữ:** 1371/1440 board có kết quả QC (95,21 %), và một số giờ dưới 100 %. Sau khi thả: đủ 1440 phiếu, 69 phiếu `is_late`, mọi giờ 100 %.
- **Fact incremental (`delete+insert`):** `fct_board_reflow` và `fct_qc_inspection` không còn build lại toàn bộ.
  - Mỗi run lấy mốc `max(_loaded_at)` của chính bảng đó.
  - Run chỉ tính lại, trọn vẹn, những dòng bị "chạm" bởi dữ liệu Silver nạp sau mốc đó: phiếu QC mới, dòng MES mới, telemetry mới, hoặc thay đổi recipe/batch có thể đổi phiên bản SCD2 của board.
  - Mốc là **thời điểm nạp** (giờ thật), không phải giờ mô phỏng, nên dữ liệu trễ bao lâu cũng được bắt.
- **Kiểm chứng:** log dbt của run sau khi thả ghi `INSERT 0 69` ở `fct_qc_inspection`, không tính lại 1440 dòng. Check `incremental = full rebuild` chứng minh kết quả giống hệt build lại từ đầu.
- **`completeness_pct`** = board có ít nhất một phiếu QC / board đã reflow, theo line × giờ reflow. Muốn tính cho một khoảng dài hơn thì cộng các số đếm rồi chia, không lấy trung bình các phần trăm. Dashboard hiện tỉ lệ này khi rê chuột lên đường QC ở tab Timeline.
- **Stack dựng trước Step 2:** chạy một lần `dbt build --full-refresh -s fct_board_reflow fct_qc_inspection+` (pause DAG trước), vì hai bảng đặt `on_schema_change='fail'`.

### D1d. Chất lượng dữ liệu và lịch sử dbt test (Phase 2 Step 3)

Mở tab **Data quality** trên dashboard (http://127.0.0.1:8501):
- **Banner trên cùng:** lần `dbt build`/`dbt test` mới nhất. Xanh là `pass`, vàng là `warn`, đỏ là `fail` và liệt kê test hỏng. Banner cũng ghi chạy cách đây bao lâu và thuộc run Airflow nào.
- **4 ô số:** độ đầy đủ QC, số phiếu QC trễ, số bản trùng telemetry đã bỏ, số nhiệt độ bị null.
- **Bảng "Checks per source":** mỗi nguồn × mỗi kiểm tra, gồm số bị lỗi, trên tổng bao nhiêu, phần trăm và giải thích.
- **Bảng "Freshness":** mỗi nguồn có giờ nghiệp vụ mới nhất (mô phỏng), lần nạp Bronze mới nhất (giờ thật) và tuổi tính bằng phút. Tuổi được tính lúc xem, nên pipeline đứng thì con số này cứ tăng.
- **Mục "Recent dbt runs":** 20 lần chạy gần nhất.

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select source, check_name, observed_n, total_n, pct from gold.mart_data_quality order by 1, 2"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select finished_at, dag_run_id, status, tests_total, tests_pass, tests_fail, failed_tests from gold.mart_dbt_test_run order by finished_at desc limit 5"
```

- **`mart_data_quality`** chỉ tính từ Bronze, Silver và Gold, không bao giờ đọc ground truth.
  - `duplicate_rows` = số dòng Bronze mà Silver bỏ đi vì là bản sao.
  - Các kiểm tra null, `late_records` và `completeness` đọc từ fact và mart.
- **Lịch sử test** do hook `on-run-end` của dbt ghi vào `audit.dbt_test_run`, mỗi lần `dbt build` hoặc `dbt test` một dòng:
  - gồm số test theo trạng thái, trạng thái tổng và tên test hỏng;
  - `dag_run_id` lấy từ biến môi trường Airflow;
  - chạy dbt bằng tay hay trên CI cũng được ghi, chỉ là không có `dag_run_id`;
  - `compile` và `docs generate` không ghi gì.
- Dashboard đọc lịch sử này qua view `gold.mart_dbt_test_run`, nên vẫn chỉ đọc Gold.
- **Thử nhánh lỗi** (chỉ trên database tạm, đừng làm trên DWH thật): chèn trùng một dòng vào `gold.dim_line`, rồi chạy `dbt test -s dim_line`. Bảng audit sẽ có một dòng `fail` với `failed_tests = {"fail: unique_dim_line_line_code (1)"}`.

### D1e. Kịch bản S2: lô kem hàn lỗi trên cả hai line (Phase 2 Step 4, chỉ có ở `full`)

Ở h54, cả `SMT-02` và `SMT-03` cùng chuyển sang lô `SP-0008`.
- Lô này có lỗi ẩn: void nhiều hơn và hay tạo bi hàn. ERP không biết điều này, preset chỉ ghi nó như một tính chất vật lý của kem.
- Ở h62, QA chuyển lô sang `QUARANTINED`, và cả hai line chuyển sang lô mới `SP-0009`.
- Yếu tố gây nhiễu: một lần bảo trì định kỳ chỉ trên `SMT-02` lúc h57.

```powershell
uv run --env-file .env python scripts/smoke_e2e.py --reset --preset full   # xoá dữ liệu local, replay full
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select batch_code, status, valid_from_utc, valid_to_utc from gold.dim_material_batch where batch_code = 'SP-0008' order by valid_from_utc"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select b.line_code, b.batch_code, count(*) boards, round(100.0*count(*) filter (where q.result='FAIL')/count(*),2) defect_pct, count(*) filter (where q.defect_code in ('SOLDER_BALL','EXCESS_VOIDING')) paste, round(avg(q.void_pct),2) void from gold.fct_qc_inspection q join gold.fct_board_reflow b using (board_id) where b.batch_code in ('SP-0007','SP-0008','SP-0009') group by 1,2 order by 1,2"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select maintenance_code, line_code, started_at_utc, description from gold.fct_maintenance_event where started_at_utc between '2026-01-07 06:00+00' and '2026-01-07 14:00+00'"
```

**Cách đọc:**
- **Lịch sử trạng thái:** `RELEASED` (h52) → `IN_USE` (h54) → `QUARANTINED` (h62). Lô không bao giờ chuyển sang `CONSUMED`.
- **QC:** `SP-0008` có tỉ lệ lỗi và void cao trên cả hai line, trong khi các lô khác quanh 1 % lỗi và 8 % void.
- **Nhiệt độ** (peak, TAL) không đổi. Tab SPC và Capability không có tín hiệu nào trong h54-62.
- **Bảo trì** chỉ có trên một line, trong khi cả hai line cùng xấu đi, nên loại được bảo trì. Lô dùng chung trên mọi line bị ảnh hưởng là yếu tố được ủng hộ.

**Trên dashboard, tab Root cause timeline:**
- làn batch ghi `SP-0008 (shared) · QUARANTINED`;
- làn maintenance có một mốc trên `SMT-02`;
- bảng mới **"QC by line and batch"** so cùng một lô giữa các line.

**Ground truth của S2** nằm trong `scenarios/ground_truth.yaml`. Chỉ test đọc file này, gồm `tests/test_scenario_s2.py` và test Gold trong `test_gold_services_integration.py`. Từ Step 6, `smoke_e2e --preset full` kiểm tra S2 bằng dòng `S2 shared paste batch`.

### D1f. Kịch bản S3: quạt lò `SMT-02` mòn dần rồi được sửa (Phase 2 Step 5, chỉ có ở `full`)

Từ h78, quạt (blower) lò của `SMT-02` quay chậm dần, tới khoảng h110 thì mất khoảng 20 % tốc độ.
- Khí nóng thổi yếu đi, nên peak của board tụt dần và dao động rộng hơn. Từ khoảng h96, lỗi hàn nguội (`COLD_JOINT`, `NON_WETTING`) bắt đầu tăng.
- h100: có cảnh báo tốc độ quạt thấp (`INSPECTION`). Kỹ thuật kiểm tra rồi reset cảnh báo, nhưng không sửa.
- h110: bảo trì `CORRECTIVE` thay motor và bạc đạn quạt. Mọi thứ trở lại bình thường.
- Yếu tố gây nhiễu: `SMT-02` đổi lô kem định kỳ lúc h88 (`SP-0010 → SP-0012`), giữa lúc peak đang tụt.
- `SMT-03` là line đối chứng, không bị gì.

Mức mòn của quạt chỉ nằm trong preset (`fan_wear`), như một tính chất vật lý của thiết bị. Không bảng OLTP nào ghi nó. Hệ thống chỉ thấy hậu quả: `fan_rpm` trong telemetry, kết quả QC và nhật ký bảo trì.

```powershell
uv run --env-file .env python scripts/smoke_e2e.py --reset --preset full   # xoá dữ liệu local, replay full
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select line_code, date_trunc('hour', reflow_start_utc) hour_utc, round(avg(mean_fan_rpm)) fan, round(avg(peak_temp_c)::numeric,2) peak, round(avg(tal_s)::numeric,1) tal from gold.fct_board_reflow where reflow_start_utc between '2026-01-08 04:00+00' and '2026-01-09 18:00+00' group by 1,2 order by 1,2"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select floor(extract(epoch from reflow_start_utc - '2026-01-05 00:00+00')/3600/4)*4 as h, count(*) n, count(*) filter (where rule_1) r1, count(*) filter (where rule_2) r2, count(*) filter (where rule_3) r3, count(*) filter (where rule_4) r4 from gold.spc_points where metric_name='peak_temp_c' and line_code='SMT-02' and reflow_start_utc between '2026-01-08 06:00+00' and '2026-01-09 18:00+00' group by 1 order by 1"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select maintenance_code, line_code, event_type, started_at_utc, description from gold.fct_maintenance_event where started_at_utc between '2026-01-08 06:00+00' and '2026-01-09 14:00+00' order by started_at_utc"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select b.line_code, b.batch_code, min(b.reflow_start_utc), round(100.0*count(*) filter (where q.result='FAIL')/count(*),2) defect_pct, count(*) filter (where q.defect_code in ('COLD_JOINT','NON_WETTING')) cold from gold.fct_board_reflow b join gold.fct_qc_inspection q using (board_id) where b.reflow_start_utc >= '2026-01-08 00:00+00' group by 1,2 order by 1,3"
```

**Cách đọc** (h78 = `2026-01-08 06:00` UTC, h110 = `2026-01-09 14:00` UTC):
- **Quạt `SMT-02`** giảm đều khoảng 60 rpm mỗi 4 giờ: 2400 → khoảng 1950 rpm lúc h109. Từ h110 nó về lại 2400. `SMT-03` luôn ở 2400.
- **Peak `SMT-02`:** 245.4 °C ở baseline, khoảng 238.4 °C trong h102-110 (độ lệch chuẩn 1.28 → 2.35). TAL giảm từ 61.6 xuống khoảng 50 s.
- **SPC:** rule 2-4 (điểm vàng) xuất hiện trước, khoảng từ h82. Rule 1 (điểm đỏ) chỉ áp đảo từ h90. Đây là dấu hiệu của trôi dần, không phải nhảy bậc như S1.
- **QC:** tỉ lệ lỗi dưới 2 % đầu cửa sổ, tăng lên 4-6 % từ h96, phần lớn là hàn nguội. Sau khi sửa thì về khoảng 0-1 %.
- **Loại trừ yếu tố gây nhiễu:**
  - peak đã tụt trước lúc đổi lô ở h88, và vẫn tiếp tục tụt trên cùng lô `SP-0012`;
  - nó hồi phục ở h110 khi lô chưa đổi (lô tiếp theo bắt đầu ở h112);
  - cảnh báo h100 chỉ được reset nên không thay đổi gì. Chỉ lần sửa `CORRECTIVE` mới khôi phục.
- **Capability không bắt được S3:** Cpk của `SMT-02` W3 là 1.397. Sigma tính từ moving range chỉ đo dao động ngắn hạn, nên trôi chậm hầu như không làm nó lớn lên. Hãy xem I chart và timeline.

**Trên dashboard, tab Root cause timeline:**
- hàng mới **"Oven fan speed per reflow hour"**: đường `SMT-02` dốc xuống rồi nhảy lên lại ở h110;
- làn maintenance của `SMT-02` có mốc `INSPECTION` (h100) và `CORRECTIVE` (h110).

**Ground truth của S3** chỉ được đọc bởi `tests/test_scenario_s3.py`. Test Gold `test_low_fan_hours_run_cold_until_a_corrective_repair_restores_the_fan` thì chỉ so dữ liệu với dữ liệu, không đọc ground truth. Từ Step 6, `smoke_e2e --preset full` kiểm tra S3 bằng dòng `S3 fan drift and repair`.

### D1g. Phát hiện sự cố, bằng chứng và báo cáo (Phase 3)

Sự cố được dbt phát hiện **chỉ từ dữ liệu Gold**, không đọc file kịch bản. Có hai trigger:
- **Quy trình:** trên một line và một metric, trong 30 phút có ≥ 3 điểm vi phạm rule 1, hoặc ≥ 8 điểm vi phạm rule 2/3.
- **Chất lượng:** tỉ lệ lỗi QC theo bin 2 giờ vượt giới hạn p-chart ở 2 bin liên tiếp. `p0` gộp cả hai line trong baseline, vì SMT-03 có 0 lỗi trong baseline.

Các tín hiệu cách nhau ≤ 120 phút được gộp thành một sự cố.

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select incident_id, window_start_utc, window_end_utc, triggers, signal_metrics, status from gold.mart_incident order by 2"
```

Kết quả: `full` có 4 dòng (S1 trên SMT-03; S2 trên cả SMT-02 và SMT-03; S3 trên SMT-02 từ h84,5 đến h110). `smoke` có 1 dòng (S1, SMT-03 h12-18). Mã `INC-<line>-<yyyymmddHHMM>` chỉ phụ thuộc dữ liệu Gold, nên chạy incremental hay full rebuild đều ra cùng mã.

Bằng chứng ở dạng dài, mỗi dòng một mục, cho **mọi line** của sản phẩm. Line bị ảnh hưởng nằm cạnh line đối chứng:

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select line_code, scope, category, metric_name, baseline_value, incident_value, delta, baseline_text, incident_text, incident_n from gold.mart_incident_evidence where incident_id = 'INC-SMT-03-202601060600' and (category in ('recipe','material','maintenance') or metric_name in ('peak_temp_c','defect_rate_pct','mean_fan_rpm')) order by category, line_code"
```

Cách đọc kết quả (S1 trên `full`):
- **Dòng metric** so cửa sổ baseline (h0-8) với cửa sổ sự cố: `peak_temp_c` của SMT-03 tăng 245.45 → 252.48 °C, còn SMT-02 (control) gần như không đổi.
- **Dòng yếu tố** (`recipe`, `material`, `maintenance`) có `incident_value` = số phút từ lúc bắt đầu sự cố tới lúc yếu tố bắt đầu (âm là trước). `recipe v2` ở 0 phút; lô `SP-0005` ở -15 phút trên SMT-03 và -14 phút trên SMT-02.
- `completeness_pct` là độ phủ QC của line trong cửa sổ. Dưới 100 % nghĩa là còn phiếu QC trễ chưa về.

**Báo cáo** nằm ở tab **Incident evidence** trên dashboard (chọn sự cố, kéo xuống "Investigation report"):
- **Template** (mặc định): tất định, không cần mạng. Yếu tố là ứng viên nếu nó bắt đầu trên line bị ảnh hưởng không quá 30 phút sau lúc khởi phát.
  - Bị **loại** nếu line đối chứng cũng có yếu tố đó mà không có sự cố, hoặc nó chỉ có ở một phần các line bị ảnh hưởng, hoặc nó bắt đầu sau lúc khởi phát.
  - Kết quả trên `full`: S1 xếp đầu là recipe, loại batch `SP-0005`. S2 là lô `SP-0008` (cả hai line, QUARANTINED), loại bảo trì `MNT-SMT02-0003` (+180 phút). S3 là thiết bị (quạt -288.24 rpm, line đối chứng không đổi, có sửa CORRECTIVE đúng cuối cửa sổ), loại lô `SP-0012` (+212 phút).
- **Mỗi câu** đều kèm danh sách `evidence_id`; chọn một id ở ô "Show a cited evidence row" để xem đúng dòng dữ liệu đó.
- **Validator** kiểm từng câu:
  - mọi id phải tồn tại;
  - mọi con số phải khớp một trường số của dòng được trích, đúng số chữ số thập phân đã viết;
  - các mã như `SMT-03`, `SP-0008`, `v2` không bị coi là số.
- **LLM** (tuỳ chọn): đặt `LLM_BASE_URL`, `LLM_MODEL` (và `LLM_API_KEY` nếu cần) trong `.env`, rồi `docker compose up -d --wait dashboard`. Sẽ có nút "Ask the LLM".
  - Câu trả lời chỉ được hiện (nhãn "LLM output") khi qua validator. Nếu không, trang hiện báo cáo template kèm lý do.
  - Chỉ dữ liệu Gold của sự cố đang chọn được gửi đi; ground truth thì không bao giờ.

`smoke_e2e` có hai dòng kiểm tra cho phần này:
- `incidents match scenarios`: mỗi kịch bản có đúng một sự cố trên mỗi line bị ảnh hưởng, không có sự cố ở line đối chứng hay ngoài kịch bản.
- `incident report grounded`: báo cáo template có 0 lỗi validator, xếp đầu đúng `true_cause_category` và loại `distractor_category`.

### D1h. Kết nối Power BI Desktop và kiểm tra (bước Power BI)

Từ bước này, **Power BI Desktop** (chạy trên Windows, chế độ Import) là lớp BI chính. Stack mặc định (`docker compose up -d --wait`) chỉ còn là nền tảng dữ liệu, không còn container dashboard. Streamlit chuyển sang profile tuỳ chọn `dev-ui`.

**1. Kiểm tra dữ liệu đã sẵn sàng.** Sáu bảng `gold.bi_*` do dbt dựng lại ở mỗi run:

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select table_name, count(*) as columns, count(*) filter (where data_type = 'uuid') as uuid_cols, count(*) filter (where data_type = 'timestamp with time zone') as tz_cols from information_schema.columns where table_schema = 'gold' and table_name like 'bi\_%' group by 1 order by 1"
```

Kết quả mong đợi: 6 bảng, `uuid_cols` và `tz_cols` đều bằng 0. Nghĩa là chỉ có mã nghiệp vụ, và thời gian là UTC không kèm múi giờ, nên Power BI không tự đổi sang giờ máy.

| Bảng | Một dòng là | Dùng cho trang |
|---|---|---|
| `bi_spc_series` | một board × một metric: giá trị, CL/UCL/LCL, MR, spec, `signal_rule` | SPC Monitoring |
| `bi_timeline_hourly` | một line × một giờ: QC, độ đầy đủ, quạt, recipe, batch, bảo trì | Root Cause & Batches |
| `bi_batch_qc_summary` | một line × một batch: tỉ lệ lỗi, void, `is_shared`, `is_quarantined` | Root Cause & Batches |
| `bi_capability_windows` | một line × metric × cửa sổ recipe: Cp/Cpk, `capability_band` | Process Capability |
| `bi_incident_evidence` | một dòng bằng chứng kèm thông tin sự cố, `onset_timing` | Incident Evidence |
| `bi_data_quality_summary` | một nguồn × một kiểm tra, kèm trạng thái dbt run gần nhất | Data Quality |

**2. Kết nối** (chi tiết ở `bi/README.md`):
1. Get Data → **PostgreSQL database**.
2. Server: `127.0.0.1:5434`, không dùng `localhost` vì nó thử IPv6 trước và bị treo. Database: `dwh`. Chế độ: **Import**.
3. Credentials: chọn **Database**, user `dwh`, mật khẩu là `POSTGRES_DWH_PASSWORD` trong `.env`.
4. Postgres local không có SSL, nên chọn kết nối không mã hoá (hoặc bỏ "Encrypt connection" trong Data source settings).
5. Trong Navigator, chọn 6 bảng `gold.bi_*` và `gold.dim_line` → Load.
6. Model view: tắt auto-detect, rồi nối `dim_line[line_code]` 1:* tới `line_code` của từng bảng (single direction).

**3. Đối chiếu số liệu trong Power BI với Gold** (trên `full`):
- Card `COUNTROWS(bi_spc_series)` = 28800; trên `smoke` là 5760.
- `SUM(bi_timeline_hourly[boards])` = 7200 và `SUM(boards_inspected)` = 7200.
- Lọc `bi_batch_qc_summary` theo `batch_code = SP-0008`: hai dòng (SMT-02 9.58 %, SMT-03 5.83 %), `is_shared` = true, `current_status` = QUARANTINED.
- Lọc `bi_capability_windows` theo metric peak, `window_label` W2: SMT-03 có Cpk -0.69 (band `< 1.00`), SMT-02 1.359.
- Slicer `incident_label` có 4 sự cố. Chọn sự cố S3 (`INC-SMT-02-202601081228`): dòng factor `SP-0012` có `onset_timing` = `after onset` (+212 phút), `MNT-SMT02-0007` CORRECTIVE ở +1532 phút.

Script `smoke_e2e` tự làm phần đối chiếu này (dòng `Power BI tables (gold.bi_*)`), và không cần container dashboard.

**4. Lưu file:** File → Save as `bi/smt-trace.pbix`; File → Export → PDF thành `bi/smt-trace.pdf`. Refresh sau khi DAG chạy xanh. Bảng được swap nguyên khối, nên refresh giữa lúc dbt đang chạy vẫn đọc được bản trước. Báo cáo AI đã kiểm chứng vẫn nằm trong Streamlit (`docker compose --profile dev-ui up -d --wait dashboard`, tab Incident evidence).

### D1i. Backfill: nạp lại một khoảng giờ từ lake (Phase 4)

Lệnh backfill nạp lại các file Parquet của lake vào Bronze, lọc theo **giờ partition** (giờ mô phỏng UTC) và theo nguồn. Chạy bao nhiêu lần cũng cho cùng kết quả:

```powershell
docker compose exec airflow airflow dags pause smt_pipeline
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14 --dry-run   # chỉ liệt kê file
uv run --env-file .env python -m smt_trace.backfill --from 2026-01-06T06 --to 2026-01-06T14             # nạp lại
docker compose exec airflow airflow dags unpause smt_pipeline
docker compose exec airflow airflow dags trigger smt_pipeline
```

- **Cơ chế:** mỗi file được nạp lại trong **một transaction**, gồm xoá dòng manifest, xoá các dòng Bronze của file đó, COPY lại, rồi ghi lại manifest. Bronze vì vậy có đúng các dòng cũ, không bao giờ nhân đôi, chỉ có `_loaded_at` mới.
- **Gold được tính lại:** ở `dbt build` tiếp theo, các dòng này nằm trên watermark nên fact incremental tính lại đúng các board và phiếu QC bị chạm (`delete+insert`).
- **Phải tạm dừng DAG** để chỉ có một tiến trình ghi. Một run được trigger khi DAG đang pause sẽ đứng ở `queued` cho tới khi unpause.
- **Đã kiểm trên `full`:**
  - Backfill cửa sổ S1 hai lần (42 file, khoảng 7 giây mỗi lần), rồi chạy một DAG run (93 giây, tính lại 485 board).
  - Số dòng Bronze, manifest và dấu vân tay md5 của mọi fact, mart và bảng `bi_*` đều giống hệt trước khi backfill.
  - `smoke_e2e --preset full` vẫn đạt 18/18.

Kịch bản demo đầy đủ khoảng 20 phút (tiếng Anh, có ghi chú tiếng Việt): [docs/demo-walkthrough.md](../../docs/demo-walkthrough.md).

### D2. Chạy lại từ đầu bằng một lệnh

```powershell
uv run --env-file .env python scripts/smoke_e2e.py --reset
```

Lệnh này **xoá toàn bộ dữ liệu local** (`--profile dev-ui down -v`), sau đó:
1. build image và `up -d --wait`;
2. đăng ký Debezium và unpause DAG;
3. chạy simulator `smoke --hold-late`, rồi `check_lake.py`;
4. trigger một run `smoke_e2e__<giờ UTC>` và đợi run đó `success`;
5. kiểm tra trạng thái đang giữ: thiếu đúng số phiếu trễ, độ đầy đủ dưới 100 %;
6. `--release-late`, `check_lake.py`, rồi run thứ hai `..._late` (đi đường incremental);
7. cuối cùng chạy 18 kiểm tra (trên `smoke` có 16 đạt và 2 SKIP cho S2/S3). Không cần container dashboard: phần HTTP của dòng `dashboard` chỉ chạy khi profile `dev-ui` đang bật.

Đo được: 5,5-6 phút trên `smoke`, 8,3-11 phút trên `full` (giữ, hai run DAG, thả); kết quả giống hệt trước khi reset (dữ liệu tất định).

### D3. CI trên GitHub

`.github/workflows/ci.yml` chạy ở mỗi push và pull request, chỉ với hai container Postgres rỗng (không có Kafka, RustFS hay Airflow):
1. `ruff check .` và `pytest -m "not integration"`;
2. dựng OLTP từ `init.sql`, tạo bảng Bronze bằng `ensure_schema` của loader;
3. `dbt build` trên Bronze rỗng: chạy đủ seed, model, data test và 14 unit test;
4. `build_dbt_docs.py`: thiếu mô tả ở bất kỳ model hay cột nào là đỏ;
5. `check_schema.py`: có FOREIGN KEY là đỏ.

Cách chạy thử phần database của CI trên máy: xem [runbook → CI](runbook.md#ci-githubworkflowsciyml).
