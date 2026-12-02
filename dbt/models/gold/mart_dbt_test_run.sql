-- One row per recorded `dbt build` / `dbt test` run (audit.dbt_test_run, written by the
-- on-run-end hook in macros/dbt_test_audit.sql), so the dashboard reads Gold only. A view: it
-- always shows the latest rows; the current run's row appears once that run has ended.
{{ config(materialized='view') }}

select
    invocation_id,
    dag_run_id,
    command,
    started_at,
    finished_at,
    round(extract(epoch from finished_at - started_at))::int as elapsed_s,
    status,
    tests_total,
    tests_pass,
    tests_warn,
    tests_fail,
    tests_error,
    tests_skipped,
    nodes_error,
    failed_tests
from {{ source('audit', 'dbt_test_run') }}
