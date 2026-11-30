-- Cpk can never exceed Cp (it equals Cp only when the mean is centered). Tolerance for the
-- 3-decimal rounding of both values.
select line_code, product_code, metric_name, window_seq, cp, cpk
from {{ ref('mart_capability') }}
where cp is not null
  and cpk > cp + 0.001
