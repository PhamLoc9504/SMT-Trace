FROM ghcr.io/astral-sh/uv:0.13.10 AS uv

FROM apache/airflow:3.3.2-python3.12

# Build context is the repository root (docker-compose.yml), filtered by .dockerignore.

# dbt lives in its own virtual environment so its dependencies never touch Airflow's.
# Call it as /home/airflow/dbt-venv/bin/dbt; it is deliberately not on PATH.
# dbt-requirements.txt is fully pinned, compiled from dbt-requirements.in with:
#   uv pip compile docker/airflow/dbt-requirements.in --python-platform linux \
#     --python-version 3.12 --no-header -o docker/airflow/dbt-requirements.txt
USER airflow
COPY docker/airflow/dbt-requirements.txt /tmp/dbt-requirements.txt
RUN python -m venv /home/airflow/dbt-venv \
    && /home/airflow/dbt-venv/bin/pip install --no-cache-dir --no-deps \
        -r /tmp/dbt-requirements.txt \
    && /home/airflow/dbt-venv/bin/dbt --version

# The project code (Bronze loader) in a second venv, from uv.lock, for the same reason.
# The DAG runs it with @task.external_python. The code is copied in, not mounted:
# rebuild this image after changing src/.
# The pinned uv is called by its full path; the base image ships an older uv on PATH.
# The UV_* settings are build-time only (ARG), so they never reach Airflow's own processes.
COPY --from=uv /uv /opt/uv/uv
ARG UV_PROJECT_ENVIRONMENT=/home/airflow/smt-venv \
    UV_PYTHON=/usr/python/bin/python3.12 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
WORKDIR /home/airflow/smt-trace
COPY --chown=airflow pyproject.toml uv.lock ./
RUN /opt/uv/uv sync --frozen --no-dev --no-install-project
COPY --chown=airflow src/ src/
RUN /opt/uv/uv sync --frozen --no-dev --no-editable \
    && /home/airflow/smt-venv/bin/python -c "import smt_trace.loader.bronze"
WORKDIR /opt/airflow
