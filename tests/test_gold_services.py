"""Gold services without the stack: a failure comes back as a ResultObject, never an exception."""

from psycopg.conninfo import make_conninfo

from smt_trace.services import gold

UNREACHABLE = make_conninfo(
    host="127.0.0.1", port=1, dbname="x", user="x", password="x", connect_timeout=2
)


def test_unreachable_database_returns_failure():
    result = gold.fetch_capability(UNREACHABLE)

    assert result.success is False
    assert result.data == []
    assert result.message == "query failed: mart_capability"
    assert result.error


def test_parameterized_query_fails_cleanly_too():
    result = gold.fetch_spc_points(UNREACHABLE, "peak_temp_c")

    assert result.success is False
    assert result.message == "query failed: spc_points"
