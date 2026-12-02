# Demo video script (2-3 minutes) and screenshot list

Goal: show data flowing through every layer, then one incident (S3, the SMT-02 oven fan wears) found and explained from evidence. The full 20-minute talk track is in [demo-walkthrough.md](demo-walkthrough.md).

## Before recording (about 12 minutes, unattended)

Follow section 0 of [demo-walkthrough.md](demo-walkthrough.md) so the `full` preset is loaded and the DAG has run green. Close other apps. Set the screen to 1920x1080, hide notifications, and use a large terminal font.

## Shot list (about 150 s)

| Time | Show | Say (one sentence) |
|---|---|---|
| 0:00 | README architecture diagram | "Two simulated SMT lines feed Postgres. Debezium puts every change on Kafka, a sink writes Parquet to an S3 lake, and Airflow with dbt builds Bronze, Silver and Gold." |
| 0:20 | `docker compose ps` (all healthy) and the Airflow UI with a green `smt_pipeline` run | "The whole platform runs locally in Docker, and the DAG reruns every 5 minutes." |
| 0:40 | Terminal: row counts of `bronze`, `silver`, `gold` for one table | "The same board is raw JSON in Bronze, typed and deduplicated in Silver, and a fact joined to the right recipe version in Gold." |
| 1:00 | `select ... from gold.mart_incident` (4 rows) | "Incidents are detected from Gold alone, using SPC rule clusters and a QC p-chart. The ground truth never enters the database." |
| 1:15 | Power BI page 1: Peak temperature, SMT-02 drift from h84 | "In S3 the SMT-02 trend rules fire before rule 1." |
| 1:35 | Power BI page 2: fan rpm falls from h78 and jumps back at h110 | "The fan wears, and the corrective repair restores it." |
| 1:55 | Power BI page 4: slicer on the S3 incident, factor table by `minutes_to_onset` | "The batch rollover starts 212 minutes after onset, so it cannot be the cause. The control line SMT-03 is unchanged." |
| 2:15 | Streamlit tab Incident evidence (`dev-ui` profile): the grounded report | "Every sentence cites evidence ids, and a validator rejects any number or id that is not in the data." |
| 2:35 | README, then the CI badge | "Tests, dbt tests and an 18-check end-to-end smoke run on every push." |

Keep it under 3 minutes. Cut the Streamlit shot first if you run long.

## Screenshots (save under `docs/images/`)

| File | Content |
|---|---|
| `powerbi-spc.png` | Page 1, Peak temperature, SMT-02 and SMT-03 visible, S3 drift in amber |
| `powerbi-incident-evidence.png` | Page 4, S3 incident selected, metric matrix and factor table |
| `powerbi-data-quality.png` | Page 4 data quality table (duplicates dropped, late QC, completeness) |
| `powerbi-root-cause.png` (optional) | Page 2, defect % and fan rpm on one axis |

Capture with Win+Shift+S. Keep each file under 500 KB (crop, do not scale the window).

## Publishing

1. Upload the video to YouTube as **Unlisted** (or put the file in a GitHub release). Use a title like "SMT-Trace: tracing a reflow oven fault from CDC to evidence".
2. Save a frame as `docs/images/demo-thumbnail.png`.
3. In `README.md`, uncomment the block marked `TODO demo video and screenshots` and replace `PASTE_VIDEO_URL_HERE`.
