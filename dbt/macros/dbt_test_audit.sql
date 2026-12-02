{#
  dbt test run audit: one row per `dbt build` or `dbt test` in audit.dbt_test_run, written by the
  on-run-end hook from dbt's `results`, so every run (Airflow, by hand, CI) is recorded, red ones
  included. Read through the Gold view mart_dbt_test_run. Wall-clock times only. No foreign keys.
#}

{# on-run-start: create the audit table (before any model, so the Gold view can be built). #}
{% macro create_dbt_test_audit() -%}
    {%- if flags.WHICH in ('build', 'run', 'test') -%}
        create schema if not exists audit;
        create table if not exists audit.dbt_test_run (
            invocation_id text primary key,
            dag_run_id text,
            command text not null,
            started_at timestamptz not null,
            finished_at timestamptz not null default now(),
            status text not null,
            tests_total int not null,
            tests_pass int not null,
            tests_warn int not null,
            tests_fail int not null,
            tests_error int not null,
            tests_skipped int not null,
            nodes_error int not null,
            failed_tests text[] not null default '{}'
        )
    {%- endif -%}
{%- endmacro %}


{# Quote a text value for SQL (used only for dbt's own node names and the Airflow run id). #}
{% macro audit_literal(value) -%}
    {%- if value -%}'{{ value | string | replace("'", "''") }}'{%- else -%}null{%- endif -%}
{%- endmacro %}


{#
  on-run-end: count data and unit test results by status. A run is `fail` when a test failed or
  errored or any other node errored, `warn` when a test warned, otherwise `pass`. `failed_tests`
  lists every test that did not pass as "<status>: <name> (<failures>)".
#}
{% macro record_dbt_test_run(results) -%}
    {%- if flags.WHICH in ('build', 'test') -%}
        {%- set counts = {'pass': 0, 'warn': 0, 'fail': 0, 'error': 0, 'skipped': 0} -%}
        {%- set ns = namespace(total=0, nodes_error=0) -%}
        {%- set failed = [] -%}
        {%- for r in results -%}
            {%- set status = r.status | string -%}
            {%- if r.node.resource_type in ('test', 'unit_test') -%}
                {%- set ns.total = ns.total + 1 -%}
                {%- do counts.update({status: counts.get(status, 0) + 1}) -%}
                {%- if status in ('warn', 'fail', 'error') -%}
                    {%- do failed.append(status ~ ': ' ~ r.node.name ~ ' (' ~ (r.failures or 0) ~ ')') -%}
                {%- endif -%}
            {%- elif status == 'error' -%}
                {%- set ns.nodes_error = ns.nodes_error + 1 -%}
            {%- endif -%}
        {%- endfor -%}
        {%- if counts['fail'] + counts['error'] + ns.nodes_error > 0 -%}
            {%- set run_status = 'fail' -%}
        {%- elif counts['warn'] > 0 -%}
            {%- set run_status = 'warn' -%}
        {%- else -%}
            {%- set run_status = 'pass' -%}
        {%- endif -%}
        insert into audit.dbt_test_run (
            invocation_id, dag_run_id, command, started_at, status, tests_total, tests_pass,
            tests_warn, tests_fail, tests_error, tests_skipped, nodes_error, failed_tests
        )
        values (
            {{ audit_literal(invocation_id) }},
            {{ audit_literal(env_var('AIRFLOW_CTX_DAG_RUN_ID', '')) }},
            {{ audit_literal(flags.WHICH) }},
            {{ audit_literal(run_started_at.isoformat()) }}::timestamptz,
            {{ audit_literal(run_status) }},
            {{ ns.total }}, {{ counts['pass'] }}, {{ counts['warn'] }}, {{ counts['fail'] }},
            {{ counts['error'] }}, {{ counts['skipped'] }}, {{ ns.nodes_error }},
            array[{%- for f in failed -%}{{ audit_literal(f) }}{{ ', ' if not loop.last }}{%- endfor -%}]::text[]
        )
    {%- endif -%}
{%- endmacro %}
