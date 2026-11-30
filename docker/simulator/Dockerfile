FROM ghcr.io/astral-sh/uv:0.13.10 AS uv

FROM python:3.12.12-slim-bookworm

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src/ src/
RUN uv sync --frozen --no-dev

# Presets only. Ground truth must never reach the simulator.
COPY scenarios/smoke.yaml scenarios/full.yaml scenarios/

USER nobody
ENTRYPOINT ["/app/.venv/bin/python", "-m", "smt_trace.simulator"]
