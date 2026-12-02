"""Gold queries for the dashboard. Every function returns a ResultObject whose `data` is a list of
dicts (one per row), so callers need neither psycopg nor pandas. Business codes, not UUIDs."""

import logging
from typing import Any

from psycopg.rows import dict_row

from smt_trace.common.result import ResultObject
from smt_trace.common.uow import UnitOfWork

logger = logging.getLogger(__name__)


def _query(dsn: str, sql: str, params: dict[str, Any] | None, label: str) -> ResultObject:
    try:
        with UnitOfWork(dsn) as uow:
            uow.conn.execute("SET TRANSACTION READ ONLY")
            with uow.conn.cursor(row_factory=dict_row) as cur:
                rows = cur.execute(sql, params).fetchall()
        return ResultObject(True, data=rows, message=f"{label}: {len(rows)} row(s)")
    except Exception as exc:
        logger.exception("query failed: %s", label)
        return ResultObject(False, data=[], message=f"query failed: {label}", error=str(exc))


def fetch_spc_points(dsn: str, metric_name: str) -> ResultObject:
    """I-chart points of one metric on every line, in series order."""
    return _query(
        dsn,
        """
        select line_code, board_code, reflow_start_utc, recipe_version, batch_code, value,
               moving_range, center, sigma, ucl, lcl, z, rule_1, rule_2, rule_3, rule_4, is_signal
        from gold.spc_points
        where metric_name = %(metric)s
        order by line_code, reflow_start_utc, board_code
        """,
        {"metric": metric_name},
        "spc_points",
    )


def fetch_spc_limits(dsn: str) -> ResultObject:
    """Frozen I-MR limits per line, product and metric."""
    return _query(
        dsn,
        """
        select line_code, product_code, metric_name, baseline_start_utc, baseline_end_utc,
               baseline_n, center, mr_bar, sigma, ucl, lcl
        from gold.spc_limits
        order by metric_name, line_code
        """,
        None,
        "spc_limits",
    )


def fetch_spec_limits(dsn: str) -> ResultObject:
    """Illustrative spec limits per product and metric (seed)."""
    return _query(
        dsn,
        "select product_code, metric_name, lsl, usl, unit from gold.spec_limits order by 2",
        None,
        "spec_limits",
    )


def fetch_recipe_versions(dsn: str) -> ResultObject:
    """SCD2 recipe versions (dim_recipe) in simulated time."""
    return _query(
        dsn,
        """
        select line_code, recipe_code, recipe_version, peak_setpoint_c, soak_setpoint_c,
               conveyor_speed_cm_min, changed_by, valid_from_utc, valid_to_utc, is_current
        from gold.dim_recipe
        order by line_code, valid_from_utc
        """,
        None,
        "dim_recipe",
    )


def fetch_batch_versions(dsn: str) -> ResultObject:
    """SCD2 material batch status versions (dim_material_batch)."""
    return _query(
        dsn,
        """
        select batch_code, material_type, supplier, status, received_at_utc, valid_from_utc,
               valid_to_utc, is_current
        from gold.dim_material_batch
        order by batch_code, valid_from_utc
        """,
        None,
        "dim_material_batch",
    )


def fetch_batch_usage(dsn: str) -> ResultObject:
    """Which batch each line used and when, with the number of lines sharing the batch and the
    batch's current ERP status (for example QUARANTINED)."""
    return _query(
        dsn,
        """
        with usage as (
            select line_code, batch_code, material_batch_id, count(*) as boards,
                   min(reflow_start_utc) as first_reflow_utc,
                   max(reflow_start_utc) as last_reflow_utc
            from gold.fct_board_reflow
            group by line_code, batch_code, material_batch_id
        )
        select u.line_code, u.batch_code, u.boards, u.first_reflow_utc, u.last_reflow_utc,
               count(*) over (partition by u.batch_code) as lines_using_batch,
               d.status as current_status
        from usage as u
        left join gold.dim_material_batch as d
            on d.material_batch_id = u.material_batch_id and d.is_current
        order by u.first_reflow_utc, u.line_code
        """,
        None,
        "batch_usage",
    )


def fetch_maintenance(dsn: str) -> ResultObject:
    """Maintenance events per line (fct_maintenance_event)."""
    return _query(
        dsn,
        """
        select maintenance_code, line_code, equipment_code, event_type, description,
               started_at_utc, ended_at_utc
        from gold.fct_maintenance_event
        order by started_at_utc, line_code
        """,
        None,
        "fct_maintenance_event",
    )


def fetch_qc_hourly(dsn: str) -> ResultObject:
    """Boards, QC results and completeness per line and simulated hour of the board's reflow.
    `defect_pct` is over inspected boards (null when none is inspected yet); `completeness_pct`
    is inspected / reflowed boards."""
    return _query(
        dsn,
        """
        select line_code,
               reflow_hour_utc as hour_utc,
               sum(boards_reflowed)::int as boards,
               sum(boards_inspected)::int as inspections,
               sum(boards_failed)::int as fails,
               (100.0 * sum(boards_failed) / nullif(sum(boards_inspected), 0))::double precision
                   as defect_pct,
               (100.0 * sum(boards_inspected) / sum(boards_reflowed))::double precision
                   as completeness_pct
        from gold.mart_qc_completeness
        group by line_code, reflow_hour_utc
        order by line_code, reflow_hour_utc
        """,
        None,
        "qc_hourly",
    )


def fetch_fan_hourly(dsn: str) -> ResultObject:
    """Oven fan speed per line and simulated hour of the board's reflow: the mean and the lowest
    of the boards' mean fan speeds (fct_board_reflow.mean_fan_rpm)."""
    return _query(
        dsn,
        """
        select line_code,
               date_trunc('hour', reflow_start_utc) as hour_utc,
               count(*)::int as boards,
               round(avg(mean_fan_rpm), 1)::double precision as mean_fan_rpm,
               min(mean_fan_rpm)::double precision as min_fan_rpm
        from gold.fct_board_reflow
        where mean_fan_rpm is not null
        group by line_code, date_trunc('hour', reflow_start_utc)
        order by line_code, hour_utc
        """,
        None,
        "fan_hourly",
    )


def fetch_qc_by_batch(dsn: str) -> ResultObject:
    """QC per line and paste batch: defect rate, paste-related defects (solder balls, excess
    voiding) and mean void %, with the batch's current status. Compare one batch across lines."""
    return _query(
        dsn,
        """
        with per_batch as (
            select b.line_code, b.batch_code, b.material_batch_id,
                   count(*) as boards_inspected,
                   count(*) filter (where q.result = 'FAIL') as fails,
                   count(*) filter (where q.defect_code in ('SOLDER_BALL', 'EXCESS_VOIDING'))
                       as paste_defects,
                   avg(q.void_pct)::double precision as mean_void_pct,
                   min(b.reflow_start_utc) as first_reflow_utc,
                   max(b.reflow_start_utc) as last_reflow_utc
            from gold.fct_qc_inspection as q
            inner join gold.fct_board_reflow as b on q.board_id = b.board_id
            group by b.line_code, b.batch_code, b.material_batch_id
        )
        select p.line_code, p.batch_code, p.boards_inspected, p.fails,
               (100.0 * p.fails / p.boards_inspected)::double precision as defect_pct,
               p.paste_defects, p.mean_void_pct, p.first_reflow_utc, p.last_reflow_utc,
               count(*) over (partition by p.batch_code) as lines_using_batch,
               d.status as current_status
        from per_batch as p
        left join gold.dim_material_batch as d
            on d.material_batch_id = p.material_batch_id and d.is_current
        order by p.line_code, p.first_reflow_utc
        """,
        None,
        "qc_by_batch",
    )


def fetch_factor_signal_rates(dsn: str, metric_name: str) -> ResultObject:
    """SPC signal rate of one metric per line, recipe version and batch in use."""
    return _query(
        dsn,
        """
        select line_code, recipe_version, batch_code, count(*) as points,
               min(reflow_start_utc) as first_reflow_utc, max(reflow_start_utc) as last_reflow_utc,
               avg(value) as mean,
               (100.0 * avg(rule_1::int))::double precision as rule_1_pct,
               (100.0 * avg(is_signal::int))::double precision as signal_pct
        from gold.spc_points
        where metric_name = %(metric)s
        group by line_code, recipe_version, batch_code
        order by line_code, first_reflow_utc
        """,
        {"metric": metric_name},
        "factor_signal_rates",
    )


def fetch_capability(dsn: str) -> ResultObject:
    """Cp/Cpk per line, product, metric and recipe window (mart_capability)."""
    return _query(
        dsn,
        """
        select line_code, product_code, metric_name, window_seq, window_start_utc,
               window_end_utc, recipe_code, recipe_version, peak_setpoint_c, sample_n, mean,
               sigma, min_value, max_value, lsl, usl, unit, cp, cpu, cpl, cpk
        from gold.mart_capability
        order by metric_name, window_seq, line_code
        """,
        None,
        "mart_capability",
    )


def fetch_data_quality(dsn: str) -> ResultObject:
    """Every data quality check per source (gold.mart_data_quality). `load_age_min` is the
    wall-clock age of the source's newest Bronze load, computed now (freshness rows only)."""
    return _query(
        dsn,
        """
        select source, check_name, check_description, observed_n, total_n,
               pct::double precision as pct, last_business_utc, last_loaded_at,
               (extract(epoch from now() - last_loaded_at) / 60.0)::double precision
                   as load_age_min
        from gold.mart_data_quality
        order by source, check_name
        """,
        None,
        "data_quality",
    )


def fetch_dbt_test_runs(dsn: str, limit: int = 20) -> ResultObject:
    """The newest recorded dbt build/test runs (gold.mart_dbt_test_run), newest first, with the
    wall-clock age of each in minutes."""
    return _query(
        dsn,
        """
        select invocation_id, dag_run_id, command, status, started_at, finished_at, elapsed_s,
               tests_total, tests_pass, tests_warn, tests_fail, tests_error, tests_skipped,
               nodes_error, failed_tests,
               (extract(epoch from now() - finished_at) / 60.0)::double precision as age_min
        from gold.mart_dbt_test_run
        order by finished_at desc
        limit %(limit)s
        """,
        {"limit": limit},
        "dbt_test_runs",
    )


def fetch_incidents(dsn: str) -> ResultObject:
    """Detected incidents (gold.mart_incident), in time order."""
    return _query(
        dsn,
        """
        select incident_id, line_code, product_code, window_start_utc, window_end_utc, triggers,
               signal_metrics, process_signal_n, quality_bins_n, status
        from gold.mart_incident
        order by window_start_utc, line_code
        """,
        None,
        "mart_incident",
    )


def fetch_incident_evidence(dsn: str, incident_id: str) -> ResultObject:
    """Every evidence row of one incident (gold.mart_incident_evidence): affected lines first,
    then by category, line and metric."""
    return _query(
        dsn,
        """
        select evidence_id, incident_id, line_code, scope, category, metric_name, unit,
               baseline_value, incident_value, delta, baseline_text, incident_text, baseline_n,
               incident_n, baseline_start_utc, baseline_end_utc, window_start_utc,
               window_end_utc, completeness_pct
        from gold.mart_incident_evidence
        where incident_id = %(incident_id)s
        order by scope, category, line_code, metric_name
        """,
        {"incident_id": incident_id},
        "mart_incident_evidence",
    )


def fetch_latest_dbt_run(dsn: str) -> ResultObject:
    """The newest recorded dbt build/test run (a list of at most one row)."""
    return fetch_dbt_test_runs(dsn, limit=1)
