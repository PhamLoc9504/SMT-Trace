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
    """Which batch each line used and when, with the number of lines sharing the batch."""
    return _query(
        dsn,
        """
        select line_code, batch_code, count(*) as boards,
               min(reflow_start_utc) as first_reflow_utc, max(reflow_start_utc) as last_reflow_utc,
               count(*) over (partition by batch_code) as lines_using_batch
        from gold.fct_board_reflow
        group by line_code, batch_code
        order by first_reflow_utc, line_code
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
    """QC inspections and failures per line and simulated hour of the board's reflow."""
    return _query(
        dsn,
        """
        select q.line_code,
               date_trunc('hour', b.reflow_start_utc, 'UTC') as hour_utc,
               count(*) as inspections,
               count(*) filter (where q.result = 'FAIL') as fails,
               (100.0 * count(*) filter (where q.result = 'FAIL') / count(*))::double precision
                   as defect_pct
        from gold.fct_qc_inspection as q
        inner join gold.fct_board_reflow as b on q.board_id = b.board_id
        group by q.line_code, hour_utc
        order by q.line_code, hour_utc
        """,
        None,
        "qc_hourly",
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
