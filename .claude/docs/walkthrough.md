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

Script chỉ đọc, không sửa gì, chạy khoảng 10 giây. Nó in một bảng 9 dòng `CHECK | RESULT | DETAIL` rồi dòng `PASSED 9/9`; exit code 0 nghĩa là đạt.

| Dòng | Ý nghĩa |
|---|---|
| pipeline complete | mọi file trên lake đã vào Bronze (chạy loader lần nữa cũng nạp 0 file) và Gold có đủ 1440 board |
| spc_limits frozen | 8 dòng limit (2 line × 4 metric), mỗi dòng `baseline_n = 240` |
| S1 window, affected line | SMT-03 trong h12-18: cả 180 board đều chạy recipe v2 và đều bật rule 1 |
| S1 window, control line | SMT-02 trong cùng khoảng: 0/180 board bật rule 1 |
| capability (Cpk) | cửa sổ W2 của `mart_capability` trùng đúng h12-18; Cpk SMT-03 là -0.655 (< 0), SMT-02 là 1.386 (> 1.0) |
| shared batch ruled out | `SP-0003` bắt đầu trên cả hai line ngay trước h12 nhưng SMT-02 vẫn 0 % rule 1, nên loại được |
| injected faults handled | Silver giữ đúng 237.600 mẫu telemetry. Số offset khác nhau trong Bronze trừ đi số mẫu Silver đúng bằng số bản trùng đã chèn (4.844). Số null của `board_temp_c`, `fan_rpm`, `void_pct`, `supplier` khớp `ground_truth.yaml`: null được giữ nguyên, không bị điền giá trị |
| no foreign keys | không có FOREIGN KEY ở OLTP lẫn DWH |
| dashboard | health trả `ok`, trang chủ trả 200, code trong container trùng với repo (so SHA-256), `AppTest` render đủ 3 tab không lỗi |

- Kỳ vọng (cửa sổ S1, line bị ảnh hưởng, line đối chứng, thời điểm batch dùng chung) được đọc từ preset và `scenarios/ground_truth.yaml`. Script kiểm tra được phép đọc ground truth, nhưng không bao giờ ghi nó vào database, dashboard hay LLM.
- Nếu một dòng FAIL, cột DETAIL nói lý do (ví dụ "dashboard image is stale" → build lại image dashboard) và exit code là 1. Thiếu `--env-file .env` thì exit code là 2.
- Thử nhanh nhánh lỗi: `--preset smoke` trên dữ liệu `full` sẽ FAIL 5/9 (sai số board, sai cửa sổ, sai số lỗi chèn).

### D1b. Lỗi dữ liệu được chèn có chủ đích (Phase 2 Step 1)

Cả hai preset đều có mục `faults:`: 2 % message telemetry bị gửi hai lần, 1 % giá trị bị null (`board_temp_c`, `fan_rpm`, `void_pct`, `supplier`). Mỗi loại lỗi dùng bộ sinh ngẫu nhiên riêng, nên dữ liệu gốc (nhiệt độ, kết quả QC, id) không đổi. Bỏ mục `faults:` thì luồng dữ liệu giống hệt Phase 1, và test có khoá digest để chứng minh.

```powershell
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select count(*) bronze_rows, count(distinct (_kafka_partition, _kafka_offset)) offsets, count(distinct payload->>'event_id') event_ids from bronze.telemetry"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select count(*) samples, count(*) filter (where board_temp_c is null) null_temp, count(*) filter (where fan_rpm is null) null_fan from silver.stg_telemetry"
docker compose exec postgres-dwh psql -U dwh -d dwh -c "select board_code, sample_count, temp_null_count, round(missing_temp_pct::numeric,2) pct, is_reliable from gold.fct_board_reflow order by temp_null_count desc limit 3"
```

- Bronze có nhiều dòng hơn Silver: các bản trùng mang cùng `event_id` nhưng offset Kafka khác. Silver chỉ giữ bản có offset nhỏ nhất.
- Board có nhiều null nhất chỉ thiếu 7 mẫu (4.24 %), dưới ngưỡng 5 %, nên mọi board vẫn `is_reliable` và `baseline_n` vẫn là 240.

### D2. Chạy lại từ đầu bằng một lệnh

```powershell
uv run --env-file .env python scripts/smoke_e2e.py --reset
```

Lệnh này **xoá toàn bộ dữ liệu local** (`down -v`), sau đó:
1. build image và `up -d --wait`;
2. đăng ký Debezium và unpause DAG;
3. chạy simulator `smoke`, rồi `check_lake.py`;
4. trigger một run `smoke_e2e__<giờ UTC>` và đợi run đó `success`;
5. cuối cùng chạy 9 kiểm tra ở D1.

Đo được: 3.0-3.8 phút trên `smoke`, 5.8-6.6 phút trên `full`; kết quả giống hệt trước khi reset (dữ liệu tất định).

### D3. CI trên GitHub

`.github/workflows/ci.yml` chạy ở mỗi push và pull request, chỉ với hai container Postgres rỗng (không có Kafka, RustFS hay Airflow):
1. `ruff check .` và `pytest -m "not integration"`;
2. dựng OLTP từ `init.sql`, tạo bảng Bronze bằng `ensure_schema` của loader;
3. `dbt build` trên Bronze rỗng: chạy đủ seed, model, data test và 9 unit test;
4. `build_dbt_docs.py`: thiếu mô tả ở bất kỳ model hay cột nào là đỏ;
5. `check_schema.py`: có FOREIGN KEY là đỏ.

Cách chạy thử phần database của CI trên máy: xem [runbook → CI](runbook.md#ci-githubworkflowsciyml).
