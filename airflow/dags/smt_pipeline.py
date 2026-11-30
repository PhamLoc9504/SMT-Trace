"""smt_pipeline: every 5 minutes, load new lake files into Bronze, then `dbt build`.

Wiring only; the logic lives in `smt_trace` (installed in /home/airflow/smt-venv) and in the
dbt project. Nothing here touches a database or the network at import time.
"""

from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import dag, task

SMT_PYTHON = "/home/airflow/smt-venv/bin/python"
DBT = "/home/airflow/dbt-venv/bin/dbt"


@dag(
    schedule=timedelta(minutes=5),
    start_date=datetime(2026, 1, 1),
    catchup=False,
    # One writer for the loader and the incremental models.
    max_active_runs=1,
    # No retries: the next run 5 minutes later is the retry, and a failure stays visible.
    default_args={"retries": 0, "execution_timeout": timedelta(minutes=30)},
    tags=["smt"],
)
def smt_pipeline():
    @task.external_python(python=SMT_PYTHON, expect_airflow=False)
    def load_bronze() -> dict:
        """Runs inside smt-venv. Raises when the loader reports failure."""
        import logging

        from smt_trace.loader import load_from_env

        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
        result = load_from_env()
        if not result.success:
            raise RuntimeError(f"{result.message}: {result.error} (progress: {result.data})")
        print(result.message, result.data)
        return result.data

    run_dbt = BashOperator(task_id="run_dbt", bash_command=f"{DBT} build")

    load_bronze() >> run_dbt


smt_pipeline()
