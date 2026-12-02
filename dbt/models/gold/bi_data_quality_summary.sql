-- Power BI: every data quality check (mart_data_quality) with a flat status, plus the newest
-- recorded dbt run on every row (mart_dbt_test_run). Built during a dbt run, so that run is the
-- previous one: a run's own row appears only once it has ended.
with latest_run as (
    select
        status,
        finished_at,
        dag_run_id,
        tests_total,
        tests_fail,
        tests_error
    from {{ ref('mart_dbt_test_run') }}
    order by finished_at desc
    limit 1
)

select
    q.source,
    q.check_name,
    q.check_description,
    q.observed_n,
    q.total_n,
    q.pct::double precision as pct,
    case
        when q.check_name = 'freshness' then 'info'
        when q.check_name = 'completeness' and q.observed_n < q.total_n then 'issue'
        when q.check_name = 'completeness' then 'clean'
        when coalesce(q.observed_n, 0) > 0 then 'issue'
        else 'clean'
    end as status,
    {{ bi_utc('q.last_business_utc') }} as last_business_utc,
    {{ bi_utc('q.last_loaded_at') }} as last_loaded_at_utc,
    r.status as latest_dbt_status,
    {{ bi_utc('r.finished_at') }} as latest_dbt_finished_at_utc,
    r.dag_run_id as latest_dbt_dag_run_id,
    r.tests_total as latest_dbt_tests_total,
    r.tests_fail + r.tests_error as latest_dbt_tests_failed
from {{ ref('mart_data_quality') }} as q
left join latest_run as r
    on true
