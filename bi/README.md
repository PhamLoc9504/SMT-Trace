# Power BI workspace

Power BI Desktop (Windows host, **Import** mode) is the primary BI layer of SMT-Trace. It reads
the flat `gold.bi_*` tables of the warehouse. dbt rebuilds them on every green DAG run
(`smt_pipeline`, every 5 minutes). The Streamlit app is optional (`docker compose --profile dev-ui
up -d --wait dashboard`) and keeps the grounded incident report.

New to Power BI? Follow the step-by-step tutorial in [build-guide.md](build-guide.md) (Vietnamese).

Save your work in this folder:

| File | What |
|---|---|
| `bi/smt-trace.pbip` | **generated Power BI Project** (model in TMDL, 4 report pages in PBIR). Open it, see below |
| `bi/smt-trace.pbix` | the report (File → Save as) |
| `bi/smt-trace.pdf` | an export for reviewers (File → Export → Export to PDF) |

## Open the generated project

`smt-trace.pbip` holds the semantic model (7 tables, relationships, the measures of `measures.dax` in a
hidden-column table `_Measures`) and the 4 pages of "Suggested pages". It was generated as text and
has not been opened in Power BI Desktop by its author, so expect to fix small things.

1. Power BI Desktop → File → Options → Preview features → enable **Power BI Project (.pbip) save option** and
   **Store reports using enhanced metadata format (PBIR)**; restart.
2. Start the stack and let the DAG finish one green run, then open `bi/smt-trace.pbip`.
3. Home → Refresh. Enter the database credentials (user `dwh`, password from `.env`) and choose an
   unencrypted connection when asked.
4. Pick one line and one metric in the slicers before a screenshot (page 1 averages over the selected rows).
   Each page has a dark left rail with page navigation buttons (Ctrl + click in Desktop) and its slicers, a KPI strip on
   top, and white cards in a grid below (layout in build-guide.md, section 6).
5. File → Save as `bi/smt-trace.pbix` if you want a single file.

## Connect

Prerequisite: the default stack is running (`docker compose up -d --wait`) and the DAG has had a
green run after a replay (runbook).

| Setting | Value |
|---|---|
| Connector | Get Data → **PostgreSQL database** (built into Power BI Desktop, no driver to install) |
| Server | `127.0.0.1:5434` (`POSTGRES_DWH_PORT`; use `127.0.0.1`, not `localhost`: `localhost` tries IPv6 first and stalls) |
| Database | `dwh` (`POSTGRES_DWH_DB` in `.env`) |
| Data connectivity mode | **Import** |
| Credentials | Database: user `dwh` (`POSTGRES_DWH_USER`), password `POSTGRES_DWH_PASSWORD` from `.env` |
| Encryption | The local Postgres has no SSL. When asked, choose "connect unencrypted", or clear **Encrypt connection** in File → Options and settings → Data source settings → Edit permissions |

In the Navigator, select only these tables:

- `gold.bi_spc_series`
- `gold.bi_timeline_hourly`
- `gold.bi_batch_qc_summary`
- `gold.bi_capability_windows`
- `gold.bi_incident_evidence`
- `gold.bi_data_quality_summary`
- `gold.dim_line` (the only dimension needed)

Load them without Power Query steps: the tables are already typed and labelled.
- All `*_utc` columns are `timestamp without time zone` holding UTC (simulated time, except `last_loaded_at_utc` and `latest_dbt_finished_at_utc`, which are wall clock). Power BI shows them as they are, never shifted to local time.
- `sim_hour` is the simulated hour since the baseline start, for an "h30" axis.
- No column holds a UUID; joins and display use codes.

The `dwh` role owns the warehouse, and Import only runs `SELECT`s. A read-only role is not set up yet.

## Model

Flat tables plus one small star:

```
dim_line (line_code, line_name)
   ├─1:*─ bi_spc_series          (board × metric)
   ├─1:*─ bi_timeline_hourly     (line × reflow hour)
   ├─1:*─ bi_batch_qc_summary    (line × batch)
   ├─1:*─ bi_capability_windows  (line × metric × recipe window)
   └─1:*─ bi_incident_evidence   (evidence row; line_code = the line the row describes)
bi_data_quality_summary            (source × check; no relationship)
```

- Relationships: `dim_line[line_code]` → each table's `line_code`, many-to-one, single direction. Turn off auto-detect, so Power BI does not relate the fact tables to one another.
- Use `dim_line[line_name]` as the line slicer for pages 1-3. Page 4 slices by `bi_incident_evidence[incident_label]`.
- No calculated columns are needed. Optional measures:

```DAX
Defect % = DIVIDE ( SUM ( bi_timeline_hourly[boards_failed] ), SUM ( bi_timeline_hourly[boards_inspected] ) ) * 100
QC completeness % = DIVIDE ( SUM ( bi_timeline_hourly[boards_inspected] ), SUM ( bi_timeline_hourly[boards] ) ) * 100
Signal % = DIVIDE ( COUNTROWS ( FILTER ( bi_spc_series, bi_spc_series[is_signal] ) ), COUNTROWS ( bi_spc_series ) ) * 100
```

Sum the counts for any window; never average hourly percentages.

## Suggested pages

1. **SPC Monitoring** (`bi_spc_series`, slicer `metric_label`):
   - A line chart of `value` over `reflow_start_utc` (or `sim_hour`), with `center`, `ucl`, `lcl` (dashed) and `lsl`, `usl` (dotted) as extra lines. Colour or mark the points by `signal_rule` (`Rule 1` red, `Rule 2-4` amber).
   - An MR chart: `moving_range` against `mr_bar` and `mr_ucl`.
   - Cards: points, rule-1 count, signal %.
2. **Root Cause & Batches** (`bi_timeline_hourly`, `bi_batch_qc_summary`):
   - On one hourly axis: `defect_pct`, `mean_fan_rpm`, and `peak_signal_pct` per line.
   - A table of `recipe_labels`, `batch_codes`, `has_quarantined_batch` and `maintenance_codes` per hour (filter `has_maintenance` for the maintenance marks).
   - The batch table: `defect_pct`, `paste_defects`, `mean_void_pct`, `is_shared` and `current_status` per line and batch.
3. **Process Capability** (`bi_capability_windows`):
   - A clustered bar of `cpk` by `window_label` and line, with constant lines at 1.00 and 1.33 (illustrative targets).
   - A matrix coloured by `capability_band`.
   - Spec limits are illustrative SAC305 values, not mandated by IPC-7530.
4. **Incident Evidence & Data Quality** (`bi_incident_evidence`, `bi_data_quality_summary`):
   - A slicer on `incident_label`.
   - A matrix of the metric rows (`row_type = metric`): `category_label` and `metric_name` on rows, `line_code` and `scope` on columns, with `baseline_display`, `incident_display` and `delta`.
   - A table of the factor rows (`row_type = factor`) sorted by `minutes_to_onset`, with `onset_timing`.
   - The data quality table: `status`, `observed_n`, `pct`.
   - A card with `latest_dbt_status`.

The evidence rows state observations, not verdicts. The ranked, validated report (template or
LLM) is built by Python and shown in the optional Streamlit app (tab Incident evidence).

## Refresh

- Refresh after a green DAG run (Airflow UI, or `docker compose exec airflow airflow dags list-runs smt_pipeline`). dbt swaps each `bi_*` table atomically, so a refresh during a run still reads a consistent copy of each table.
- If a run fails a test, the tables keep the last good copy.
- `bi_data_quality_summary.latest_dbt_*` is the run before the one that built the table, because a run is recorded only when it ends.
- After `smoke_e2e --reset` or `docker compose down -v`, the warehouse is rebuilt from scratch. Refresh only once the replay has finished; the table and column names stay the same.
