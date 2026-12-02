-- A board's mean fan speed is a positive rpm whenever it has fan samples.
select board_code, mean_fan_rpm
from {{ ref('fct_board_reflow') }}
where mean_fan_rpm is not null
  and mean_fan_rpm <= 0
