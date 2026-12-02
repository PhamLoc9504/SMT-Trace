# Coding conventions

## General

- Write the straightforward version. Add an abstraction only when a second real caller exists.
- Type hints on public functions. `ruff` for lint and format.
- Configuration comes from environment variables, read in one module (`common/config`).
- No secrets in code, logs or committed files.
- Library and image versions are pinned (`uv.lock`, explicit image tags).

## ResultObject and UnitOfWork

Used by OLTP writes, the Bronze loader and DWH query services. Not by dbt models or DAG definitions.

```python
@dataclass(frozen=True)
class ResultObject:
    success: bool
    data: Any = None
    message: str = ""
    error: str | None = None


class UnitOfWork:
    """One psycopg connection, one transaction."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def __enter__(self) -> "UnitOfWork":
        self.conn = psycopg.connect(self._dsn)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.conn.rollback() if exc_type else self.conn.commit()
        finally:
            self.conn.close()
```

Service pattern: catch **outside** the `with` block, so the rollback happens first.

```python
def load_file(dsn: str, file_key: str, rows: list[tuple]) -> ResultObject:
    try:
        with UnitOfWork(dsn) as uow:
            ...
        return ResultObject(True, data=len(rows), message=f"loaded {file_key}")
    except Exception as exc:
        logger.exception("load failed: %s", file_key)
        return ResultObject(False, message=f"load failed: {file_key}", error=str(exc))
```

- Callers must check `success`. Airflow tasks raise when it is false, otherwise the task would look green.
- A high-volume writer (simulator) may keep one connection and commit per batch, with the same commit/rollback contract.
- Kafka offsets are committed only after the corresponding work succeeded.

## OLTP repository rules

All OLTP writes go through repository functions that take a `UnitOfWork` and an `actor` name.

| Operation | Must set |
|---|---|
| insert | `id` (UUIDv5), business code, `create_by` |
| update | `update_date = now()`, `update_by`, the table's business time column |
| delete | an update with `is_delete = true`; never SQL `DELETE` |

- Also check logical references before writing (there are no foreign keys): the referenced `id` exists and is not deleted. The simulator may cache known ids.
- Business time columns (`effective_at_utc`, `status_changed_at_utc`, `received_at_local`, ...) come from the simulated clock and are passed in by the caller. `now()` is only for audit columns.

## SQL and dbt

- No `FOREIGN KEY`, including through dbt model `constraints` or contracts. `PRIMARY KEY`, `NOT NULL`, `DEFAULT` and `UNIQUE` are fine where they help.
- Model prefixes in silver: `stg_` or `int_`; in gold: `dim_`, `fct_`, `mart_`, `spc_`.
- Use CTEs, explicit column lists (no `select *` in final output), `ref()` and `source()`.
- Names: `id` and `<entity>_id` are UUIDs, `<entity>_code` is the readable code.
- Timestamps end in `_utc` or `_local` (audit columns keep their `_date` names); durations in `_s` or `_min`; temperatures in `_c`.
- Every new model gets tests for its key.
- Parameterize queries from Python. Never format values into SQL strings.

## Airflow

- DAG files only wire tasks. Logic lives in `src/smt_trace`.
- No database or network calls at DAG import time.

## Dashboard

- No SQL in page files; call service functions.
- Plotly for all charts.

## Testing

| Level | Scope | Needs the stack |
|---|---|---|
| Unit (`uv run pytest`) | deterministic ids and data, audit column handling, metric and SPC math, UnitOfWork rollback; report template ranking on S1/S2/S3-shaped evidence, validator (ids, numbers at written precision, code tokens, times), LLM fallback with a fake `urlopen` (no network); backfill key selection, window bounds, CLI refusal and dry run (`tests/test_backfill.py`) | no |
| dbt tests | keys, relationships, SCD2, dedup, soft and hard delete, capability math, incremental selection and completeness, incident merge and QC trigger (unit tests), evidence for every line (singular) | DWH |
| Dashboard (`AppTest`) | every tab (5, including Data quality and Incident evidence) renders without exception or error box; the Incident evidence tab renders each incident with its report; error state without a database | DWH |
| Backfill (integration) | `tests/test_backfill_integration.py`: in a throwaway Bronze schema, backfilling a window twice keeps the lake's exact rows, has no duplicate Kafka origins, leaves the manifest unchanged and gives a new `loaded_at` to the selected files only | DWH and RustFS |
| Schema check | no `FOREIGN KEY` in project schemas; it checks nothing else ([query](data-model.md#integrity-checks)) | OLTP and DWH |
| E2E (`scripts/smoke_e2e.py`) | Gold and the dashboard against the preset and ground truth (S1 window, control line, Cpk, shared batch; S2 quarantined batch and S3 fan drift on `full`, SKIP on `smoke`; detected incidents equal the scenarios and their template report is grounded, ranks the true cause first and rules out the distractor; injected faults, late QC and completeness, the data quality mart, the recorded dbt runs); incremental facts equal a full rebuild; lake fully in Bronze (a loader rerun loads nothing); `--reset` replays first, with late QC held and then released | yes |
| CI (GitHub Actions, `.github/workflows/ci.yml`) | `ruff`, `pytest -m "not integration"`, `dbt build` on empty Postgres service containers (all dbt tests and unit tests), docs completeness, no FK | Postgres service containers only |

Report failures with their output. Do not weaken a test or a ground-truth value to make a run pass.

## Git

Branch off the default branch. Commit or push only when the user asks.
