-- Every incident has process, equipment and quality evidence for every line of its product
-- (spc_baseline lists the lines), so an affected line is never shown without its control.
with expected as (
    select i.incident_id, s.line_code, c.category
    from {{ ref('mart_incident') }} as i
    inner join {{ ref('spc_baseline') }} as s
        on i.product_code = s.product_code
    cross join (values ('process'), ('equipment'), ('quality')) as c (category)
)

select e.incident_id, e.line_code, e.category
from expected as e
where not exists (
    select 1
    from {{ ref('mart_incident_evidence') }} as v
    where v.incident_id = e.incident_id
      and v.line_code = e.line_code
      and v.category = e.category
)
