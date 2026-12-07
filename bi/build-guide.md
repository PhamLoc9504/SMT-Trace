# Giáo trình thực hành: dựng báo cáo Power BI cho SMT-Trace

Tài liệu này dẫn bạn từng bước dựng file `bi/smt-trace.pbix` từ đầu, kể cả khi bạn chưa từng dùng Power BI.
Bạn sẽ kết nối vào kho dữ liệu của dự án, nối các bảng, viết vài công thức (DAX), rồi vẽ 4 trang báo cáo.

- Tên bảng và cột lấy từ `dbt/models/gold/bi_*.sql`. Measure mẫu nằm trong [`measures.dax`](measures.dax).
- Tóm tắt kết nối và mô hình: [`README.md`](README.md).
- Thời gian: khoảng 3-4 giờ cho lần đầu (chuẩn bị 30 phút, mô hình 30 phút, mỗi trang 30-45 phút).
- Power BI Desktop chỉ chạy trên Windows. Bản miễn phí là đủ, không cần tài khoản Power BI Service.

Cách đọc ký hiệu: `Home > Get data` nghĩa là bấm thẻ **Home**, rồi nút **Get data**. Tên nút giữ tiếng Anh như giao diện.
Khung bắt đầu bằng **Bạn sẽ thấy** là kết quả để tự kiểm tra. Nếu không thấy giống vậy, dừng lại và xem mục 8 trước khi làm tiếp.

---

## Mục lục

0. Bạn sẽ làm ra cái gì
1. Kiến thức nền (đọc một lần, 15 phút)
2. Chuẩn bị dữ liệu
3. Kết nối PostgreSQL
4. Dựng mô hình dữ liệu
5. Bốn trang báo cáo
6. Hoàn thiện và lưu
7. Kiểm chứng số liệu
8. Xử lý lỗi thường gặp
9. Bài tập mở rộng
10. Câu hỏi tự kiểm tra

---

## 0. Bạn sẽ làm ra cái gì

Một báo cáo 4 trang trả lời lần lượt 4 câu hỏi của kỹ sư dây chuyền SMT:

| Trang | Câu hỏi | Dữ liệu |
|---|---|---|
| 1. SPC Monitoring | Quá trình lò reflow có đang ổn định không? Điểm nào vượt giới hạn? | `bi_spc_series` |
| 2. Root Cause & Batches | Khi lỗi tăng, có gì thay đổi cùng lúc (recipe, lô kem hàn, quạt, bảo trì)? | `bi_timeline_hourly`, `bi_batch_qc_summary` |
| 3. Process Capability | Quá trình có đáp ứng được giới hạn spec không (Cpk)? | `bi_capability_windows` |
| 4. Incident Evidence & Data Quality | Mỗi sự cố có bằng chứng gì, và dữ liệu có đáng tin không? | `bi_incident_evidence`, `bi_data_quality_summary` |

Nguyên tắc của dự án áp dụng cho báo cáo (đừng phá vỡ):

- **Chỉ đọc dữ liệu Gold.** Không bao giờ dùng `scenarios/ground_truth.yaml`: file này chứa "đáp án" của các kịch bản và không được vào database, dashboard hay LLM (Rule 8). Báo cáo của bạn phải tự tìm ra sự cố từ dữ liệu.
- **Chỉ nêu quan sát, không kết luận nguyên nhân.** Ví dụ viết "lô `SP-0008` bị cách ly và tỷ lệ lỗi tăng cùng lúc", không viết "`SP-0008` là nguyên nhân".
- **`lsl`, `usl` và các mốc Cpk 1.00 / 1.33 là giá trị minh họa** cho kem hàn SAC305, không phải giá trị bắt buộc của IPC-7530 (Rule 11). Ghi chú này lên trang Capability.
- Báo cáo sự cố do AI viết và đã được kiểm chứng nằm ở ứng dụng Streamlit tùy chọn (profile `dev-ui`), không làm trong Power BI.

---

## 1. Kiến thức nền

### 1.1 Power BI Desktop làm gì

Power BI Desktop là phần mềm trên máy bạn, có ba "khung nhìn" chọn ở thanh dọc bên trái:

| Khung nhìn | Dùng để |
|---|---|
| **Report view** (biểu đồ) | Vẽ trang báo cáo. Đây là nơi bạn ở lâu nhất. |
| **Table view** (bảng) | Xem dữ liệu từng bảng, kiểm tra kiểu cột. |
| **Model view** (sơ đồ) | Nối các bảng bằng quan hệ (relationship), tạo measure. |

Bên phải màn hình Report view có 3 ngăn: **Filters** (bộ lọc), **Visualizations** (chọn loại biểu đồ, kéo trường vào ô, định dạng), **Data** (danh sách bảng và cột). Bạn sẽ dùng ngăn **Visualizations** và **Data** liên tục: kéo cột từ **Data** vào các ô như **X-axis**, **Y-axis**, **Legend**, **Values**.

### 1.2 Import hay DirectQuery

- **Import**: Power BI sao chép dữ liệu về file `.pbix`. Nhanh, dùng được khi mất kết nối, nhưng muốn dữ liệu mới phải bấm **Refresh**.
- **DirectQuery**: mỗi lần bấm là một câu truy vấn gửi lên database. Chậm hơn và hạn chế DAX.

Dự án dùng **Import**. Điều này có nghĩa báo cáo chỉ đổi khi bạn bấm `Home > Refresh`.

### 1.3 Bảng sự kiện (fact), bảng danh mục (dimension), quan hệ

- Bảng **fact** có nhiều hàng, mỗi hàng là một sự kiện. Ví dụ `bi_spc_series`: mỗi hàng là một board ở một metric.
- Bảng **dimension** ít hàng, mô tả. Ví dụ `dim_line`: chỉ 2 hàng (`SMT-02`, `SMT-03`).
- **Relationship** (quan hệ) nối cột chung. Ở đây `dim_line[line_code]` nối với `line_code` của các bảng fact. Kiểu **một-nhiều** (1:*): một dòng chuyền có nhiều hàng fact. Nhờ quan hệ, khi bạn chọn "SMT-02" ở slicer, mọi bảng fact tự lọc theo.

### 1.4 Measure và calculated column

- **Measure**: công thức tính lại theo ngữ cảnh lọc (trang nào, slicer nào). Ví dụ "tỷ lệ lỗi" phải đổi khi bạn chọn dòng khác.
- **Calculated column**: thêm một cột cố định vào bảng. Dự án này **không cần** cột tính toán, vì dbt đã làm sẵn.

Công thức viết bằng ngôn ngữ **DAX**. Bạn gặp 5 hàm chính:

| Hàm | Ý nghĩa |
|---|---|
| `SUM(cột)` | cộng các giá trị trong ngữ cảnh lọc hiện tại |
| `COUNTROWS(bảng)` | đếm số hàng |
| `DIVIDE(a, b)` | a / b, trả về trống (BLANK) thay vì lỗi khi b = 0 |
| `CALCULATE(biểu thức, điều kiện)` | tính biểu thức sau khi thêm điều kiện lọc |
| `SELECTEDVALUE(cột, mặc định)` | giá trị duy nhất đang chọn, hoặc giá trị mặc định nếu có nhiều/không có |

### 1.5 Bối cảnh sản xuất (đủ để đọc báo cáo)

- **Reflow oven** (lò hàn reflow): bo mạch đi qua lò, nhiệt độ lên đến đỉnh rồi giảm. Dự án có 2 dây chuyền `SMT-02`, `SMT-03` làm cùng sản phẩm `PCB-X72`, hàn bằng kem hàn SAC305.
- Mỗi board có 4 chỉ số nhiệt (gọi là metric):
  - `peak_temp_c`: nhiệt độ đỉnh (spec minh họa 235-250 °C);
  - `tal_s`: thời gian ở trên nhiệt độ nóng chảy 217 °C (45-90 s);
  - `soak_time_s`: thời gian ngâm nhiệt (60-120 s);
  - `ramp_rate_c_per_s`: tốc độ tăng nhiệt, tối đa 3.0 °C/s.
- **SPC** (kiểm soát quá trình bằng thống kê): lấy 8 giờ đầu làm **baseline** (giai đoạn "bình thường"), tính một lần đường giữa (center) và hai giới hạn kiểm soát UCL / LCL (± 3 sigma), rồi **đóng băng** các giá trị này. Các board sau đó được so với giới hạn đã đóng băng.
  - **Rule 1**: một điểm vượt ra ngoài UCL/LCL. Tín hiệu mạnh nhất.
  - **Rule 2-4**: các mẫu yếu hơn nhưng đáng chú ý (2 trong 3 điểm quá 2 sigma, 4 trong 5 điểm quá 1 sigma, 8 điểm liên tiếp cùng một phía). Chúng thường báo trước một xu hướng trôi.
  - **I-MR chart**: biểu đồ I vẽ giá trị từng board; biểu đồ MR vẽ chênh lệch giữa hai board liên tiếp (moving range).
- **Cp / Cpk** (năng lực quá trình): so độ rộng spec với độ phân tán của quá trình. Cpk dưới 1.00 là kém, từ 1.33 trở lên là tốt (các mốc này chỉ để minh họa). Cpk âm nghĩa là giá trị trung bình đã nằm ngoài spec.
- **Incident** (sự cố): khoảng thời gian dữ liệu có tín hiệu bất thường kéo dài, do dự án tự phát hiện từ Gold. **Evidence** (bằng chứng): các số đo và yếu tố (recipe, lô vật liệu, bảo trì) bao quanh sự cố, kèm thời điểm so với lúc sự cố bắt đầu.

### 1.6 Ba kịch bản trong dữ liệu `full`

Bạn sẽ thấy các kịch bản này hiện ra trên biểu đồ. Đừng tìm trong `ground_truth.yaml`; hãy tự nhìn trên báo cáo rồi đối chiếu ở mục 7.

| | Dấu hiệu bạn sẽ thấy |
|---|---|
| S1 | `SMT-03` có điểm nhiệt đỉnh vượt UCL liên tục từ giờ 30 đến 38 |
| S2 | Lô kem hàn `SP-0008` dùng chung cả hai dòng, bị cách ly, lỗi và rỗng khí (void) tăng ở cả hai dòng |
| S3 | `SMT-02` có tốc độ quạt giảm dần từ giờ 78 đến 110, nhiệt đỉnh trôi, lỗi tăng muộn |

### 1.7 Bảng thuật ngữ

| Tiếng Anh | Tiếng Việt |
|---|---|
| baseline | giai đoạn nền (bình thường) để tính giới hạn |
| control limit (UCL / LCL) | giới hạn kiểm soát trên / dưới |
| spec limit (USL / LSL) | giới hạn spec trên / dưới (yêu cầu sản phẩm) |
| moving range | độ chênh giữa hai điểm liên tiếp |
| defect rate | tỷ lệ lỗi (số board FAIL / số board được kiểm QC) |
| completeness | độ đầy đủ QC (board đã QC / board đã reflow) |
| slicer | bộ lọc nhấp chọn trên trang |
| measure | công thức tính theo ngữ cảnh lọc |
| small multiples | chia một biểu đồ thành nhiều biểu đồ nhỏ theo một trường |
| conditional formatting | tô màu theo điều kiện |

---

## 2. Chuẩn bị dữ liệu

Báo cáo chỉ có nội dung khi kho dữ liệu (warehouse) đã có dữ liệu `full`.

1. **Cài Power BI Desktop**: tải từ Microsoft Store hoặc trang chính thức của Microsoft. Mở thử để chắc nó chạy.
2. **Khởi động stack.** Trong PowerShell, ở thư mục dự án:
   ```powershell
   docker compose up -d --wait
   ```
3. **Replay dữ liệu `full`** (S1, S2, S3). Làm theo [runbook](../.claude/docs/runbook.md): đăng ký Debezium, chạy simulator preset `full`, rồi bỏ tạm dừng DAG `smt_pipeline`:
   ```powershell
   uv run --env-file .env python scripts/register_connector.py
   docker compose run --rm simulator --preset full
   docker compose exec airflow airflow dags unpause smt_pipeline
   docker compose exec airflow airflow dags trigger smt_pipeline
   ```
4. **Chờ DAG chạy xanh ít nhất một lần.** Mỗi lần chạy mất 2-5 phút. Xem trạng thái:
   ```powershell
   docker compose exec airflow airflow dags list-runs smt_pipeline
   ```
   Cột trạng thái phải là `success`.
5. **Kiểm tra toàn bộ:**
   ```powershell
   uv run --env-file .env python scripts/smoke_e2e.py
   ```
   Dòng **Power BI tables (gold.bi_\*)** phải đạt. Trên `full` toàn bộ 18 check đạt.
6. **Lấy mật khẩu** để dùng ở bước kết nối: mở file `.env` ở thư mục dự án, tìm dòng `POSTGRES_DWH_PASSWORD=...` và `POSTGRES_DWH_USER=...` (mặc định user là `dwh`). Không chia sẻ hay commit file này.
7. **Đếm nhanh số hàng** để sau này đối chiếu:
   ```powershell
   docker compose exec postgres-dwh psql -U dwh -d dwh -c "select 'bi_spc_series', count(*) from gold.bi_spc_series union all select 'bi_timeline_hourly', count(*) from gold.bi_timeline_hourly union all select 'bi_incident_evidence', count(*) from gold.bi_incident_evidence"
   ```
   Trên `full`, `bi_spc_series` có **28800** hàng. Trên `smoke` là 5760.

> **Lưu ý.** Nếu bạn chạy `docker compose down -v` hoặc `smoke_e2e.py --reset`, toàn bộ dữ liệu bị xóa. Phải replay và chờ DAG xanh lại trước khi Refresh trong Power BI.

---

## 3. Kết nối PostgreSQL

1. Mở Power BI Desktop. Đóng màn hình chào nếu có. Trên thanh Home, bấm **Get data** rồi chọn **PostgreSQL database**. Nếu không thấy trong danh sách ngắn, bấm **More...**, gõ `postgres` vào ô tìm và chọn **PostgreSQL database**, bấm **Connect**.
2. Điền hộp thoại:
   - **Server**: `127.0.0.1:5434`
   - **Database**: `dwh`
   - **Data Connectivity mode**: chọn **Import**
   - Bấm **OK**.

   > **Vì sao `127.0.0.1` mà không phải `localhost`?** `localhost` có thể được đổi thành địa chỉ IPv6 trước, và kết nối bị treo. `127.0.0.1` là IPv4, luôn chạy ngay. Cổng `5434` là cổng warehouse (`POSTGRES_DWH_PORT`) mà Docker mở ra máy bạn.
3. Hộp thoại đăng nhập hiện ra. Chọn thẻ **Database** (không phải Windows). Nhập **User name** `dwh` và **Password** lấy từ `.env`. Bấm **Connect**.
4. Nếu có thông báo về **Encryption support** hoặc "remote certificate is invalid": bấm **OK** để kết nối không mã hóa. Postgres chạy cục bộ không có SSL, nên đây là bình thường. (Nếu lỗi cứ lặp lại: `File > Options and settings > Data source settings`, chọn nguồn, **Edit Permissions**, bỏ chọn **Encrypt connections**.)
5. Cửa sổ **Navigator** liệt kê các schema. Mở schema **gold**. Gõ `bi_` vào ô tìm cho nhanh. Đánh dấu **đúng 7 bảng** sau (không chọn bảng khác):

   | Bảng | Mỗi hàng là gì |
   |---|---|
   | `gold.bi_spc_series` | một board × một metric (điểm SPC) |
   | `gold.bi_timeline_hourly` | một dòng × một giờ reflow |
   | `gold.bi_batch_qc_summary` | một dòng × một lô kem hàn |
   | `gold.bi_capability_windows` | một dòng × metric × cửa sổ recipe |
   | `gold.bi_incident_evidence` | một hàng bằng chứng của một sự cố |
   | `gold.bi_data_quality_summary` | một nguồn dữ liệu × một check chất lượng |
   | `gold.dim_line` | danh mục 2 dây chuyền |

6. Bấm **Load** (không bấm Transform Data). Các bảng đã được dbt đặt kiểu và nhãn sẵn nên không cần Power Query.

**Bạn sẽ thấy** ở ngăn **Data** bên phải 7 bảng, tên không còn tiền tố `gold.` (ví dụ `bi_spc_series`).

### 3.1 Kiểm tra sau khi load

- Mở **Table view** (biểu tượng bảng). Chọn `bi_spc_series`. Thanh dưới cùng ghi số hàng, kỳ vọng 28800 trên `full`.
- **Về thời gian:** mọi cột kết thúc bằng `_utc` là `timestamp without time zone` và **đã là UTC**. Đừng đổi sang múi giờ khác hay "Date/Time/Timezone" trong Power Query, nếu không giờ sẽ lệch. Hai ngoại lệ là giờ thật (wall clock): `last_loaded_at_utc` và `latest_dbt_finished_at_utc`. Các cột `_utc` còn lại là giờ **mô phỏng**.
- `sim_hour` là số giờ mô phỏng tính từ đầu baseline. Dùng nó để vẽ trục "h30", dễ đọc hơn ngày giờ.
- Không có cột UUID nào. Mọi thứ nối và hiển thị bằng mã (`line_code`, `batch_code`...).

---

## 4. Dựng mô hình dữ liệu

### 4.1 Tắt tự dò quan hệ

Power BI hay tự nối các bảng có cột cùng tên, và sẽ nối nhầm các bảng fact với nhau.

1. `File > Options and settings > Options`.
2. Ở cột trái, mục **CURRENT FILE**, chọn **Data Load**.
3. **Bỏ chọn** "Autodetect new relationships after data is loaded". Bấm **OK**.

### 4.2 Tạo 5 quan hệ bằng tay

1. Mở **Model view** (biểu tượng sơ đồ). Bạn thấy 7 hộp bảng.
2. Kéo cột `line_code` của hộp `dim_line` thả lên cột `line_code` của `bi_spc_series`. Một cửa sổ **Create relationship** mở ra (hoặc một đường nối xuất hiện, nhấp đôi vào để mở).
3. Kiểm tra:
   - **Cardinality**: `One to many (1:*)`, một ở phía `dim_line`.
   - **Cross filter direction**: `Single`.
   - **Make this relationship active**: được chọn.
4. Bấm **Save** (hoặc OK).
5. Lặp lại cho 4 bảng còn lại, luôn từ `dim_line[line_code]`:
   - `bi_timeline_hourly[line_code]`
   - `bi_batch_qc_summary[line_code]`
   - `bi_capability_windows[line_code]`
   - `bi_incident_evidence[line_code]`
6. **Không nối** `bi_data_quality_summary` với bảng nào: nó ở mức nguồn × check, không có `line_code`.

Sơ đồ đúng:

```
dim_line (line_code, line_name)
   ├─1:*─ bi_spc_series
   ├─1:*─ bi_timeline_hourly
   ├─1:*─ bi_batch_qc_summary
   ├─1:*─ bi_capability_windows
   └─1:*─ bi_incident_evidence
bi_data_quality_summary   (đứng riêng)
```

**Bạn sẽ thấy** `dim_line` ở giữa với 5 đường nối ra, mỗi đường ghi `1` ở phía `dim_line` và `*` ở phía bảng fact. Tuyệt đối không có đường nào giữa hai bảng fact.

> **Vì sao chỉ một chiều (single)?** Lọc chảy từ `dim_line` xuống các bảng fact. Nếu mở hai chiều, một slicer ở bảng này có thể lọc bảng khác theo kiểu bất ngờ và gây số liệu sai khó phát hiện.

### 4.3 Kiểm tra kiểu cột

Vào **Table view**, nhấp vào một cột rồi nhìn thẻ **Column tools** để xem **Data type**. Sửa khi sai (hiếm khi cần):

| Kiểu | Cột |
|---|---|
| True/False | `rule_1`, `rule_2`, `rule_3`, `rule_4`, `is_signal`, `has_quarantined_batch`, `has_maintenance`, `is_shared`, `is_quarantined` |
| Whole number | `signal_severity` (0 / 1 / 2), `boards`, `boards_inspected`, `boards_failed`, `fails`, `paste_defects`, `window_seq` |
| Decimal number | `value`, `center`, `ucl`, `lcl`, `lsl`, `usl`, `mr_bar`, `mr_ucl`, `sim_hour`, `defect_pct`, `mean_fan_rpm`, `cpk`, `cp` |
| Text | `signal_rule`, `status`, `onset_timing`, `capability_band`, `latest_dbt_status`, `scope`, `row_type` |
| Date/Time | mọi cột `*_utc` |

### 4.4 Tạo bảng chứa measure

1. `Home > Enter data`. Trong cửa sổ hiện ra, đặt **Name** ở dưới là `_Measures`, không nhập gì vào bảng, bấm **Load**. Dấu gạch dưới làm bảng này nổi lên đầu danh sách.
2. Chọn bảng `_Measures` trong ngăn **Data**. Bấm `Home > New measure` (hoặc nhấp phải vào bảng, **New measure**).
3. Thanh công thức hiện ra. Xóa nội dung mặc định, dán **một** measure (từng measure một trong [`measures.dax`](measures.dax)), nhấn **Enter**.
4. Lặp lại cho tất cả measure. Nhóm theo trang:

| Trang | Measure |
|---|---|
| 1 | `SPC points`, `Rule 1 count`, `Signal %` |
| 2 | `Defect %`, `QC completeness %`, `Batch defect %`, `Paste defect %`, `Quarantined batches` |
| 3 | `Min Cpk`, `Windows below 1.00` |
| 4 | `Incidents`, `Factor rows near onset`, `DQ issues`, `Latest dbt status`, `Latest dbt tests failed` |

Ngoài ra, thêm **hai measure sau** cho trang 1 (chúng chưa có trong `measures.dax`). Chúng chỉ trả về giá trị tại các điểm tín hiệu, để vẽ chấm đỏ và chấm hổ phách đè lên đường dữ liệu:

```DAX
Value Rule 1 =
CALCULATE ( MAX ( bi_spc_series[value] ), bi_spc_series[signal_rule] = "Rule 1" )

Value Rule 2-4 =
CALCULATE ( MAX ( bi_spc_series[value] ), bi_spc_series[signal_rule] = "Rule 2-4" )
```

5. Với mỗi measure phần trăm, chọn measure rồi vào thẻ **Measure tools** để đặt **Format** là Decimal number và 1-2 chữ số thập phân.

### 4.5 Hiểu các measure (đọc để biết bạn vừa dán gì)

- `Defect %` = (tổng board FAIL) ÷ (tổng board đã QC) × 100. Dùng `SUM` rồi `DIVIDE`.
- `Signal %` = số điểm có `is_signal = TRUE` ÷ tổng số điểm × 100. `FILTER` giữ lại các hàng thỏa điều kiện trước khi đếm.
- `Rule 1 count` dùng `CALCULATE` để đếm hàng mà `signal_rule = "Rule 1"`.
- `Latest dbt status` dùng `SELECTEDVALUE`: cột này lặp ở mọi hàng, nên nếu chỉ có một giá trị khác nhau nó trả giá trị đó, nếu không thì trả `"none recorded"`.
- `Factor rows near onset` đếm các hàng `row_type = "factor"` có `onset_timing` thuộc `"before onset"` hoặc `"≤ 30 min after"`. Yếu tố `"after onset"` bắt đầu sau khi sự cố đã xảy ra nên không thể là điểm khởi phát. Chú ý: nó đếm **hàng** (mỗi dòng chuyền một hàng), không đếm số yếu tố khác nhau.

> **Quy tắc quan trọng: cộng số đếm rồi mới chia, không bao giờ lấy trung bình các cột phần trăm theo giờ.**
> Ví dụ: giờ A có 1 lỗi / 2 board (50 %), giờ B có 3 lỗi / 100 board (3 %). Trung bình hai phần trăm cho 26.5 %, nhưng tỷ lệ đúng là 4 / 102 = 3.9 %. Cột `defect_pct`, `completeness_pct`, `peak_signal_pct` là phần trăm theo giờ, hãy dùng chúng để vẽ từng giờ, còn khi gộp nhiều giờ thì dùng measure.

### 4.6 Tự kiểm tra mô hình

1. Quay về **Report view**, thêm một **Card** (biểu tượng ô số). Kéo measure `SPC points` vào ô **Fields**.
2. **Bạn sẽ thấy** `28,800` trên `full`. Nếu thấy số khác, hoặc thấy lặp lại bất thường, xem lại quan hệ ở 4.2.
3. Xóa card thử này.

---

## 5. Bốn trang báo cáo

Mỗi trang dùng một mẫu: **Mục tiêu**, **Các bước**, **Bạn sẽ thấy**, **Cách đọc**, **Cạm bẫy**.

Mẹo chung:

- Thêm trang mới: dấu **+** ở thanh dưới cùng. Đổi tên trang: nhấp đúp vào tên tab.
- Thêm biểu đồ: nhấp vào khoảng trống của trang rồi chọn biểu tượng trong ngăn **Visualizations**.
- Đổi cách tính của một trường (Sum, Average, Max...): trong ô fields nhấp mũi tên xuống bên cạnh tên trường. Với cột đã là một giá trị mỗi hàng (như `value`) hãy chọn **Average** hoặc **Max**, đừng để **Sum** khi gộp nhiều hàng.
- Định dạng: biểu tượng **Format visual** (cây cọ) trong ngăn **Visualizations**.
- Nút **Analytics** (biểu tượng kính lúp) cạnh cây cọ: thêm đường hằng số (Constant line) hay đường trung bình.

### 5.1 Trang 1: SPC Monitoring

**Mục tiêu.** Cho thấy từng metric của từng dòng theo thời gian so với giới hạn kiểm soát đóng băng, và tô điểm tín hiệu.

**Bảng dùng:** `bi_spc_series` (mỗi hàng là một điểm SPC), `dim_line`.

**Các bước:**

1. Đặt tên trang `SPC Monitoring`.
2. **Slicer metric.** Thêm **Slicer**. Kéo `metric_label` vào **Field**. Format visual > Slicer settings > Options > **Style**: Dropdown, và bật **Single select** (bắt buộc: mỗi biểu đồ chỉ nên hiển thị một metric, vì các metric có đơn vị khác nhau). Chọn **Peak temperature (°C)**.
3. **Slicer dòng.** Thêm slicer thứ hai, kéo `dim_line[line_name]`. Style: Tile hoặc Vertical list, để nhiều lựa chọn (không bật Single select).
4. **Biểu đồ I (individuals).** Thêm **Line chart**:
   - **X-axis**: `sim_hour`. Nếu Power BI tự tạo cây ngày, đổi X-axis type thành **Continuous** (Format visual > X-axis > Type).
   - **Y-axis** (kéo theo thứ tự này): `value`, `center`, `ucl`, `lcl`, `lsl`, `usl`, và hai measure `Value Rule 1`, `Value Rule 2-4`. Với các cột `value`, `center`..., `usl` đặt cách tính **Average**.
   - **Small multiples**: kéo `line_code` vào ô **Small multiples** để mỗi dòng có một biểu đồ riêng.
5. **Định dạng đường.** Format visual > **Lines**: chọn từng series và chỉnh:
   - `value`: nét liền 1.5 px, màu của dòng (`SMT-02` xanh dương `#2563EB`, `SMT-03` cam `#EA580C`).
   - `center`: nét liền đen `#0F172A`.
   - `ucl`, `lcl`: nét đứt (dashed), xám đá `#475569`.
   - `lsl`, `usl`: nét chấm (dotted) 2 px, tím `#7C3AED` (đỏ để dành cho Rule 1).
   - Bật **Legend** ở trên, và đổi tên series (nhấp đúp tên trường trong ô Y-axis): Value, Centre, UCL, LCL, LSL (illustrative), USL (illustrative).
   - `Value Rule 1` và `Value Rule 2-4`: đặt **Stroke width** = 0 (không vẽ đường), bật **Markers** (Format visual > Markers > Show), rồi đặt **Marker shape** khác nhau: `Value Rule 1` hình **X** (hoặc tam giác) màu đỏ, `Value Rule 2-4` hình **thoi** màu hổ phách.

   > Ngoài màu, hãy dùng hình khác nhau cho điểm tín hiệu, để người mù màu vẫn phân biệt được.
6. **Biểu đồ MR.** Thêm một **Line chart** thứ hai bên dưới: **X-axis** `sim_hour`; **Y-axis** `moving_range` (Average), `mr_bar` (Average), `mr_ucl` (Average); **Small multiples** `line_code` (hoặc, như tệp `.pbip`, một biểu đồ cho mỗi dòng với bộ lọc visual `line_code`). Đặt `moving_range` màu của dòng, `mr_bar` nét liền đen, `mr_ucl` nét đứt xám đá. `mr_ucl = 3.267 × mr_bar`.

   > **Không** kéo `line_code` vào **Legend** khi Y-axis có nhiều trường: Power BI báo "There's too many columns in the Legend bucket". Dùng small multiples hoặc bộ lọc visual.
7. **Thẻ (card).** Thêm 3 card: `SPC points`, `Rule 1 count`, `Signal %`.
8. **Chú giải.** Thêm **Text box** (Insert > Text box): "Giới hạn kiểm soát được tính một lần từ baseline và đóng băng. `lsl` / `usl` là giá trị minh họa SAC305, không do IPC-7530 quy định."

**Bạn sẽ thấy** (metric `Peak temperature (°C)` trên `full`):

- `SMT-03`, giờ 30-38 (S1): hầu như toàn bộ điểm là X đỏ, giá trị nhảy lên quanh 252 °C, vượt UCL.
- `SMT-02`: bắt đầu có điểm thoi hổ phách quanh giờ 82, rồi chuyển sang X đỏ từ quanh giờ 90 (S3). Đường `value` trôi xuống dần.
- Biểu đồ MR của `SMT-02` rộng ra trong giai đoạn trôi.
- Chọn metric `Ramp rate (°C/s)`: không có `lsl` (chỉ có giới hạn trên), nên không có đường `lsl`.

**Cách đọc.**

- Vài điểm lẻ tẻ chạm Rule 2-4 ở một quá trình ổn định là bình thường. Điều đáng chú ý là **một cụm liên tục**.
- `No limits` trong `signal_rule` nghĩa là điểm chưa có giới hạn vì baseline chưa được đóng băng. Điểm đó không bị đếm là tín hiệu.
- Thứ tự của sự việc: trôi nhẹ (Rule 2-4) trước, vượt hẳn (Rule 1) sau, là dấu hiệu của sự suy giảm dần, khác với bước nhảy đột ngột ở S1.

**Cạm bẫy.**

- Quên bật **Single select** cho `metric_label`: biểu đồ cộng trung bình của nhiều metric khác đơn vị, vô nghĩa.
- Không dùng small multiples hoặc slicer dòng: hai dòng bị gộp thành một đường trung bình.
- Để cách tính `Sum` cho `value`: nếu một điểm trục X có nhiều hàng thì số bị cộng dồn.

### 5.2 Trang 2: Root Cause & Batches

**Mục tiêu.** Đặt cạnh nhau tỷ lệ lỗi, tốc độ quạt, tín hiệu nhiệt đỉnh theo giờ, cùng các sự kiện (recipe, lô, bảo trì), để người xem thấy cái gì đổi cùng lúc với lỗi.

**Bảng dùng:** `bi_timeline_hourly` (mỗi hàng là một dòng × một giờ), `bi_batch_qc_summary` (mỗi hàng là một dòng × một lô).

**Các bước:**

1. Thêm trang `Root Cause & Batches`.
2. **Slicer dòng**: `dim_line[line_name]`.
3. **Ba biểu đồ đường xếp dọc**, cùng trục X `sim_hour` và **Legend** là `line_name`:
   - Biểu đồ A: **Y-axis** là measure `Defect %`. Tiêu đề "Tỷ lệ lỗi QC (%) theo giờ".
   - Biểu đồ B: **Y-axis** `mean_fan_rpm` (Average). Tiêu đề "Tốc độ quạt trung bình (rpm)".
   - Biểu đồ C: **Y-axis** `peak_signal_pct` (Average). Tiêu đề "% điểm có tín hiệu SPC (nhiệt đỉnh)".

   Đặt màu cố định cho hai dòng: SMT-02 xanh dương, SMT-03 cam (Format visual > Lines > Colors, hoặc Visuals > Data colors).
4. **Bảng theo giờ.** Thêm **Table** với: `reflow_hour_utc`, `line_code`, `recipe_labels`, `batch_codes`, `has_quarantined_batch`, `maintenance_codes`, `maintenance_types`. Để thấy riêng các mốc bảo trì, dùng ngăn **Filters** (cho visual này): kéo `has_maintenance` vào **Filters on this visual**, chọn `True`.
5. **Bảng theo lô.** Thêm **Table** với: `line_code`, `batch_code`, `boards_inspected`, `fails`, measure `Batch defect %` (hoặc cột `defect_pct`), `paste_defects`, `mean_void_pct`, `lines_using_batch`, `is_shared`, `current_status`.
6. **Tô màu có điều kiện** cho bảng lô: Format visual > **Cell elements**. Chọn **Series** là `batch_code`, bật **Background color**, nhấp **fx**:
   - **Format style**: `Rules`; **Based on field**: `is_quarantined` (hoặc cột `current_status`).
   - Đặt quy tắc: nếu giá trị bằng `QUARANTINED` thì nền hổ phách nhạt. (Với `is_quarantined` kiểu True/False, chọn "Field value" hoặc đổi sang dùng `current_status` text cho dễ.)
7. **Thẻ.** Thêm card `Quarantined batches` và `QC completeness %`.

**Bạn sẽ thấy** (trên `full`):

- Lô `SP-0008`: `lines_using_batch = 2`, `is_shared = True`, `current_status = QUARANTINED`. Tỷ lệ lỗi **9.58 %** trên `SMT-02` và **5.83 %** trên `SMT-03`, `mean_void_pct` khoảng 15 %. Mọi lô khác khoảng 1 % lỗi, 8 % void (S2).
- Biểu đồ quạt: `SMT-02` giảm từ khoảng **2400** xuống khoảng **1950 rpm** trong giờ 78-110 rồi quay lại 2400 sau mốc bảo trì CORRECTIVE; `SMT-03` phẳng (S3).
- Tỷ lệ lỗi `SMT-02` tăng lên 4-6 % từ khoảng giờ 96 (S3). Lô `SP-0012` bắt đầu ở giờ 88, **sau khi** quạt đã giảm.

**Cách đọc.**

- Hỏi: yếu tố nào bắt đầu **trước** khi lỗi tăng? Một yếu tố xuất hiện sau thì không thể là nơi khởi phát (ví dụ lô `SP-0012` ở S3).
- Bảo trì INSPECTION (kiểm tra) không đổi gì, khác với CORRECTIVE (sửa).

**Cạm bẫy.**

- Lấy trung bình cột `defect_pct` khi gộp nhiều giờ: dùng measure `Defect %`.
- Bảng lô và bảng giờ dùng chung slicer dòng nhờ quan hệ `dim_line`. Nếu số liệu không đổi khi chọn dòng, quan hệ bị thiếu.
- Trang này chỉ nêu quan sát. Việc một lô "dùng chung" hay "bị cách ly" không tự nó chứng minh nguyên nhân.

### 5.3 Trang 3: Process Capability

**Mục tiêu.** So Cpk giữa các dòng và các cửa sổ recipe, xem quá trình có nằm trong spec không.

**Bảng dùng:** `bi_capability_windows` (mỗi hàng là một dòng × metric × cửa sổ recipe).

**Các bước:**

1. Thêm trang `Process Capability`.
2. **Slicer metric**: `metric_label`, Dropdown, **Single select**, mặc định `Peak temperature (°C)`. (Bắt buộc, vì mỗi metric có Cpk riêng.)
3. **Clustered column chart**: **X-axis** `window_label`, **Y-axis** `cpk` (Average), **Legend** `line_code`.
   - Thêm đường hằng số: ngăn **Analytics > Constant line > Add line**, **Value** = 1, tên "Cpk 1.00 (minh họa)". Thêm một đường nữa **Value** = 1.33 "Cpk 1.33 (minh họa)".
   - Bật **Data labels** để thấy số trên cột.
4. **Matrix.** Thêm **Matrix**:
   - **Rows**: `metric_label`, rồi `window_label`.
   - **Columns**: `line_code`.
   - **Values**: `cpk` (Average).
   - Tô màu: Format visual > Cell elements > **Background color** > fx > **Format style** `Rules` > **Based on** `capability_band`... Vì `capability_band` là text, chọn **Format style: Field value** hoặc tạo quy tắc theo `cpk` (số): `< 1.00` đỏ nhạt, `1.00 đến < 1.33` hổ phách nhạt, `≥ 1.33` xanh nhạt. Ô trống (mẫu quá nhỏ) để xám.
5. **Thẻ**: `Min Cpk`, `Windows below 1.00`.
6. **Chú giải**: Text box "Giới hạn spec là giá trị minh họa cho SAC305, không do IPC-7530 quy định. Cửa sổ capability cắt theo thay đổi recipe, không theo sự cố."

**Bạn sẽ thấy** (metric nhiệt đỉnh, `full`):

- `SMT-03`, cửa sổ W2 (giờ 30-38, recipe v2): Cpk khoảng **-0.690** (trung bình khoảng 252.48 °C, vượt USL 250, nên âm).
- `SMT-02`, cùng cửa sổ: khoảng **1.359**.
- S3 (quạt suy giảm) **không** hiện rõ ở Cpk: sigma được tính từ moving range (biến động ngắn hạn), nên một đợt trôi chậm gần như không làm nó đổi. Muốn thấy S3 hãy xem trang 1 và 2.

**Cách đọc.**

- Cpk âm: giá trị trung bình đã nằm ngoài spec. Cpk 1.00-1.33: tạm chấp nhận. Từ 1.33 trở lên: tốt. Các mốc này là minh họa.
- `cp` và `cpl` rỗng với `ramp_rate_c_per_s` (chỉ có giới hạn trên); khi đó `cpk = cpu`.
- `cpk` rỗng khi mẫu quá nhỏ, band ghi `n too small`.

**Cạm bẫy.**

- Không chọn metric: Average gộp nhiều metric thành một số vô nghĩa.
- Kết luận "S3 không có vấn đề" vì Cpk tốt: sai. Cpk không bắt được trôi chậm.

### 5.4 Trang 4: Incident Evidence & Data Quality

**Mục tiêu.** Với mỗi sự cố, liệt kê bằng chứng: số đo so với baseline và các yếu tố kèm thời điểm so với lúc khởi phát. Thêm khối kiểm tra chất lượng dữ liệu.

**Bảng dùng:** `bi_incident_evidence`, `bi_data_quality_summary`.

**Các bước:**

1. Thêm trang `Incident Evidence & Data Quality`.
2. **Slicer sự cố.** Thêm **Slicer** với `incident_label`, Style Dropdown, **Single select**. Trên `full` có 4 sự cố.

   > **Lọc theo `incident_label`, không theo slicer dòng.** Trong bảng này, `line_code` là dòng mà hàng **mô tả** (có hàng cho dòng bị ảnh hưởng và hàng cho dòng đối chứng), còn `incident_line_code` mới là dòng đã phát hiện sự cố.
3. **Matrix cho số đo.** Thêm **Matrix**:
   - **Rows**: `category_label`, rồi `metric_name`.
   - **Columns**: `line_code`, rồi `scope` (`affected` = dòng bị ảnh hưởng, `control` = dòng đối chứng).
   - **Values**: `baseline_display`, `incident_display`, `delta`. Với hai trường text, chọn cách tính **First**.
   - Dùng ngăn **Filters on this visual**: `row_type` = `metric`.
4. **Bảng yếu tố.** Thêm **Table**:
   - Cột: `category_label`, `metric_name`, `incident_text`, `minutes_to_onset`, `onset_timing`, `line_code`.
   - Filter on this visual: `row_type` = `factor`.
   - Sắp theo `minutes_to_onset` tăng dần (nhấp tiêu đề cột).
   - Tô màu `onset_timing`: `before onset` và `≤ 30 min after` màu nổi, `after onset` màu xám.
5. **Thẻ**: `Incidents`, `Factor rows near onset`, và một card với `completeness_pct` (cách tính **Minimum**), tiêu đề "QC completeness trong cửa sổ (%)". Dưới 100 nghĩa là QC chưa đủ: thêm chú thích.
6. **Khối Data quality.** Thêm **Table** từ `bi_data_quality_summary`: `source`, `check_name`, `observed_n`, `total_n`, `pct`, `status`. Tô nền theo `status`: `issue` hổ phách, `clean` xanh, `info` xám.
7. **Thẻ dbt.** Thêm 2 card: `Latest dbt status` và `Latest dbt tests failed`.

**Bạn sẽ thấy** (`full`):

- 4 sự cố: `INC-SMT-03-202601060600`, `INC-SMT-02-202601070600`, `INC-SMT-03-202601070600`, `INC-SMT-02-202601081228` (xuất hiện trong `incident_label`).
- Chọn sự cố S1 (`SMT-03`): nhiệt đỉnh `SMT-03` khoảng 245.45 → 252.48 °C, trong khi `SMT-02` (control) gần như không đổi. Recipe `v2` ở 0 phút. Lô `SP-0005` ở khoảng -15 phút trên **cả hai** dòng.
- Chọn sự cố S2: tỷ lệ lỗi 1.25 → 9.58 % (`SMT-02`) và 0.00 → 5.83 % (`SMT-03`). Lô `SP-0008` ở 0 / +1 phút, bảo trì `MNT-SMT02-0003` ở +180 phút (`after onset`).
- Chọn sự cố S3 (`SMT-02`): quạt 2399.94 → 2111.70 rpm, `SMT-03` gần như 0 thay đổi. Lô `SP-0012` ở +212 phút (`after onset`).

**Cách đọc.**

- `minutes_to_onset` âm là yếu tố bắt đầu **trước** sự cố. Dương lớn là bắt đầu **sau** nên không thể khởi phát.
- So `affected` với `control`: một yếu tố cũng có ở dòng đối chứng (không có sự cố) thì khó là nguyên nhân (S1: `SP-0005`).
- **Về Data quality:** `pct` thường là tỷ lệ hàng lỗi, nhưng với check `completeness` thì `pct` là tỷ lệ board đã QC (100 là tốt) và `observed_n` là số board đã QC. Check `freshness` không có `observed_n`.
- `latest dbt status` là lần chạy dbt **trước** lần đang build các bảng (một lần chạy chỉ được ghi khi nó kết thúc).

**Cạm bẫy.**

- Lọc theo `line_code` thay cho `incident_label`: số liệu pha lẫn giữa các sự cố.
- Không chọn một `incident_label`: matrix cộng nhiều sự cố.
- Trang này chỉ liệt kê bằng chứng, không gắn nhãn nguyên nhân. Báo cáo xếp hạng giả thuyết, đã được kiểm chứng, nằm ở Streamlit `dev-ui` (tab Incident evidence).

---

## 6. Hoàn thiện và lưu

1. **Màu nhất quán** ở mọi trang: `SMT-02` xanh dương `#2563EB`, `SMT-03` cam `#EA580C`. Đỏ `#DC2626` và hổ phách `#D97706` **chỉ** dành cho tín hiệu / cảnh báo. Mỗi chỗ dùng màu để phân biệt đều kèm hình (marker) hoặc nhãn.

   | Ý nghĩa | Màu |
   |---|---|
   | Nền trang / thẻ visual / viền | `#F1F5F9` / `#FFFFFF` / `#E2E8F0` |
   | Thanh trái (rail) / nút trang thường / nút trang hiện tại | `#1E293B` / `#334155` / `#0D9488`, chữ sáng |
   | Tiêu đề / chữ phụ | `#0F172A` / `#475569` |
   | Thẻ KPI | nền trắng, số `#0F172A`; riêng `Rule 1 count` và `Windows below 1.00` số đỏ, `Signal %` số hổ phách |
   | Rule 1 / Rule 2-4 | `#DC2626` / `#D97706` |
   | In control / No limits | `#64748B` / `#94A3B8` |
   | Biểu đồ I / MR: center và mr_bar / ucl, lcl, mr_ucl / lsl, usl | đen `#0F172A` liền / xám đá `#475569` nét đứt / tím `#7C3AED` nét chấm |
   | Data quality: clean / issue / info | xanh ngọc `#0D9488` (nền `#CCFBF1`) / đỏ (nền `#FEE2E2`) / xám (nền `#F1F5F9`) |
   | Cpk: `< 1.00` / `< 1.33` / `>= 1.33` | nền `#FEE2E2` / `#FEF3C7` / `#CCFBF1` |

   Cấu trúc mỗi trang (canvas 16:9, 1280x720, khe 16 px):
   - **Thanh trái** (x 0-208, nền `#1E293B`): tên dự án, mục **PAGES** với 4 nút chuyển trang (Button > Action: Page navigation; nút của trang đang xem màu xanh ngọc), mục **FILTERS** với các slicer dạng thẻ trắng, và chú giải chữ sáng ở cuối.
   - **Tiêu đề** (x 224-1264, y 6-58): tên trang và ghi chú ngắn, nằm thẳng trên nền, không có thẻ.
   - **Dải KPI** (y 64-148): các card trắng cùng hàng, cao 84 px (số 22pt, nhãn 10pt) để nhãn không bị cắt.
   - **Lưới thẻ** (từ y 160): trang 1 có 3 hàng (biểu đồ I SMT-02 | SMT-03, MR SMT-02 | SMT-03, scatter tín hiệu toàn chiều ngang); trang 2 là cột trái 3 biểu đồ giờ xếp dọc, cột phải bảng bảo trì và bảng lô; trang 3 là biểu đồ Cpk bên trái, ma trận band và bảng chi tiết bên phải; trang 4 là ma trận metric | bảng factor, bên dưới là bảng data quality toàn chiều ngang.

   Mọi visual là thẻ trắng có viền mảnh, bo góc 8, không chồng nhau. Trang 4 đặt tương tác **None** từ slicer sự cố tới bảng data quality và hai card dbt, nên khối này luôn ở mức toàn hệ thống. Tệp `smt-trace.pbip` đã áp dụng sẵn kiểu này. Giới hạn spec và mốc 1.00 / 1.33 chỉ mang tính minh họa, không phải giá trị IPC-7530. Báo cáo chỉ mô tả quan sát, không kết luận nguyên nhân; bản tường thuật có kiểm chứng nằm ở Streamlit `dev-ui`.
2. **Tiêu đề**: mỗi biểu đồ có tiêu đề nói rõ đơn vị (Format visual > General > Title).
3. **Căn chỉnh**: dùng `View > Show gridlines` và `Format > Align` để các biểu đồ ngay hàng.
4. **Đặt tên** trang đúng như mục 5.
5. **Lưu**: `File > Save as`, lưu vào `bi\smt-trace.pbix` trong thư mục dự án.
6. **Xuất PDF**: `File > Export > Export to PDF`, lưu `bi\smt-trace.pdf` cho người xem.

### Chỉnh nhanh sau khi mở `smt-trace.pbip` và Refresh

Tệp được sinh bằng text và chưa được thử trên Desktop, nên kiểm tra các điểm sau:

1. Trang 1: slicer **Metric** đang chọn một giá trị (mặc định Peak temperature). Slicer **Line** để trống thì cả hai biểu đồ hiện.
2. Trang 1: đường `ucl`/`lcl` xám đá nét đứt, `lsl`/`usl` tím nét chấm, `center` đen, và legend ghi đúng tên series. Nếu chưa đúng, đặt trong Format visual > Lines. Hai biểu đồ MR (mỗi dòng một biểu đồ) phải hiện, không báo lỗi Legend.
3. Trang 1: điểm tín hiệu có hình khác nhau (Rule 1 hình X, Rule 2-4 hình thoi) trong Format visual > Markers. Scatter dùng `board_code` ở **Values/Details**, còn trục X và Y phải là **Average** (`sim_hour`, `value`); để cột thô ở X/Y sẽ gây lỗi `DataViewMappingError_ScatterGroupingValues`.
4. Trang 4: slicer **Incident** chọn **một** incident, vì ma trận metric gộp các dòng (First / Average).
5. Trang 3: hai đường tham chiếu 1.00 và 1.33 có nhãn "illustrative". Nếu thiếu, thêm bằng Analytics > Constant line.
6. Các ô tô màu có điều kiện (bảng lô, `has_quarantined_batch`, ma trận Cpk, `onset_timing`, `status`) hiện đúng. Nếu không, đặt lại theo mục 5.
7. Thanh trái: bấm **Ctrl + click** vào từng nút trang để thử chuyển trang (trong Desktop cần Ctrl). Mỗi nút phải có nhãn chữ trắng (nút trang hiện tại nền xanh ngọc, các nút khác nền `#334155` viền `#475569`). Nếu nút chỉ là ô tối không chữ, bật Format > Button > Text (On). Slicer trong thanh trái không có header riêng (chỉ có tiêu đề), không bị cắt chữ.
8. Trang 4: ma trận metric có hai mức cột `line_code` rồi `scope` (`affected` / `control`).
9. Sau khi chỉnh, `File > Save` để Desktop ghi lại tệp theo đúng định dạng của nó.

---

## 7. Kiểm chứng số liệu

Một báo cáo đẹp mà sai số thì vô dụng. Kiểm bằng ba cách.

### 7.1 Đối chiếu với kho dữ liệu

Chạy lệnh ở mục 2 (bước 7) và so với card của bạn:

| Điều cần khớp | Giá trị trên `full` |
|---|---|
| Card `SPC points` (không slicer) | 28800 (bằng `count(*)` của `gold.bi_spc_series`) |
| `Rule 1 count` | bằng `select count(*) from gold.bi_spc_series where signal_rule = 'Rule 1'` |
| Số `incident_label` | 4 |

### 7.2 Đối chiếu với Streamlit (tùy chọn)

```powershell
docker compose --profile dev-ui up -d --wait dashboard
start http://127.0.0.1:8501
```

Cùng metric, cùng dòng: giới hạn, số điểm Rule 1, và Cpk phải trùng. Streamlit chỉ là công cụ so sánh, không cần cho báo cáo.

### 7.3 Đối chiếu kịch bản

Dùng bảng "Bạn sẽ thấy" của mục 5 làm danh sách kiểm: S1 (SMT-03 giờ 30-38), S2 (`SP-0008`: 9.58 % và 5.83 %), S3 (quạt xuống khoảng 1950 rpm, hổ phách từ giờ 82, đỏ từ giờ 90).

### 7.4 Khi nào Refresh

- Bấm `Home > Refresh` chỉ **sau khi DAG xanh**. Mỗi bảng `bi_*` được dbt thay nguyên tử nên refresh giữa chừng vẫn đọc bản nhất quán. Nếu một test fail, bảng giữ bản tốt gần nhất.
- Sau `docker compose down -v` hoặc `smoke_e2e.py --reset`, kho bị dựng lại từ đầu: chờ replay xong mới Refresh. Tên bảng và cột không đổi nên báo cáo vẫn dùng được.

---

## 8. Xử lý lỗi thường gặp

| Triệu chứng | Nguyên nhân | Cách sửa |
|---|---|---|
| Kết nối treo hoặc quá thời gian | dùng `localhost` (thử IPv6 trước) | dùng `127.0.0.1:5434` |
| "The remote certificate is invalid" hoặc lỗi SSL | Postgres cục bộ không có SSL | chọn kết nối không mã hóa, hoặc bỏ **Encrypt connections** trong Data source settings |
| Đăng nhập thất bại | sai user hay mật khẩu, hoặc chọn nhầm thẻ Windows | thẻ **Database**, user `dwh`, mật khẩu từ `.env` |
| Không thấy bảng `bi_*` trong Navigator | chưa có `dbt build` xanh kể từ lần reset | chờ hoặc `airflow dags trigger smt_pipeline`, rồi Refresh. Run lỗi thì giữ bản cũ |
| Bảng rỗng hoặc `signal_rule` toàn `No limits` | baseline chưa được đóng băng | chạy DAG thêm một lần rồi Refresh |
| Giờ bị lệch vài tiếng | cột `*_utc` bị đổi sang Date/Time/Timezone trong Power Query | để Date/Time, không đổi múi giờ (dữ liệu đã là UTC) |
| Hai bảng fact tự nối nhau, số liệu nhân đôi | autodetect còn bật | tắt (mục 4.1) và xóa quan hệ thừa trong Model view |
| Slicer dòng không lọc được bảng nào đó | thiếu quan hệ `dim_line` → bảng | tạo quan hệ (mục 4.2) |
| Biểu đồ I ra một đường zigzag lạ | không dùng small multiples hoặc slicer dòng, hoặc chọn nhiều metric | Single select `metric_label`, small multiples theo `line_code` |
| Measure báo "cannot find column" | tên bảng hoặc cột gõ sai, hoặc dán thiếu | tên đúng là `bi_spc_series[value]`..., xem `measures.dax` |
| Số `%` lạ khi chọn nhiều giờ | dùng trung bình của `defect_pct` | dùng measure `Defect %` |

---

## 9. Bài tập mở rộng (tùy chọn)

1. Đổi trục X của trang 1 từ `sim_hour` sang `reflow_start_utc`. Có gì khác khi đọc?
2. Thêm measure `Batch defect %` theo từng dòng vào trang 2 nếu bạn chưa thêm, và so với `Defect %`. Khi nào hai số khác nhau?
3. Tạo **Bookmark** (`View > Bookmarks`) cho từng sự cố ở trang 4 và thêm nút chuyển nhanh.
4. Tạo **Tooltip page** hiển thị `defect_pct` và `mean_fan_rpm` khi rê chuột lên biểu đồ I.
5. Thêm một đường `Rule 1` theo giờ ở trang 2: dùng cột `peak_rule_1_n` của `bi_timeline_hourly` làm biểu đồ cột. Nó có trùng với khung S1/S3 không?

Gợi ý: bài 2: khác nhau khi lô có ít board, hoặc QC chưa đủ. Bài 5: S1 và S3 có cột cao; S2 gần như phẳng vì S2 không phải sự cố nhiệt.

---

## 10. Câu hỏi tự kiểm tra

1. Vì sao dự án dùng Import chứ không phải DirectQuery? *(Dữ liệu nhỏ, nhanh, có thể dùng offline; cập nhật bằng Refresh sau khi DAG xanh.)*
2. Vì sao phải tắt "Autodetect new relationships"? *(Để Power BI không tự nối các bảng fact với nhau gây số sai.)*
3. Vì sao không lấy trung bình cột `defect_pct`? *(Giờ ít board bị tính ngang giờ nhiều board; phải cộng số đếm rồi chia.)*
4. Cột `pct` của check `completeness` khác các check khác thế nào? *(Là tỷ lệ board đã QC, 100 là tốt; các check khác là tỷ lệ hàng lỗi.)*
5. Vì sao S3 không hiện ở Cpk? *(Sigma tính từ moving range, đo biến động ngắn hạn, trôi chậm không làm nó đổi.)*
6. Yếu tố có `onset_timing = after onset` có thể là nơi khởi phát sự cố không? *(Không: nó bắt đầu sau khi sự cố đã bắt đầu.)*
7. Vì sao báo cáo này không được đọc `ground_truth.yaml`? *(Đó là đáp án; báo cáo phải tự tìm sự cố từ Gold, và file này không bao giờ vào database, dashboard hay LLM.)*
8. Vì sao `lsl` / `usl` phải được ghi chú là minh họa? *(Chúng không phải giá trị bắt buộc của IPC-7530.)*
