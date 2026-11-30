"""Bronze loader. `load_from_env` is shared by the CLI (`python -m smt_trace.loader`) and the
Airflow task `load_bronze`."""

from smt_trace.common.config import dwh_dsn, s3_settings
from smt_trace.common.result import ResultObject
from smt_trace.common.s3 import s3_client
from smt_trace.loader.bronze import load_new_files


def load_from_env() -> ResultObject:
    """Load every new lake file into `bronze`, with settings from the environment."""
    try:
        settings = s3_settings()
        dsn = dwh_dsn()
    except Exception as exc:
        return ResultObject(False, message="bronze load is not configured", error=str(exc))
    return load_new_files(dsn, s3_client(settings), settings.bucket)
