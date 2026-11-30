FROM ghcr.io/astral-sh/uv:0.13.10 AS uv

FROM python:3.12.12-slim-bookworm

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

# Project code plus the `dashboard` dependency group (streamlit, plotly) only; no dev tools.
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --group dashboard --no-install-project
COPY src/ src/
RUN uv sync --frozen --no-dev --group dashboard
COPY dashboard/ dashboard/

USER nobody
EXPOSE 8501
# No file watcher (less memory), no usage stats, viewer toolbar (no Deploy). serverAddress makes
# the log print the host URL and skips Streamlit's public-IP lookup (an outbound call).
ENTRYPOINT ["/app/.venv/bin/streamlit", "run", "dashboard/app.py", \
    "--server.headless=true", "--server.address=0.0.0.0", "--server.port=8501", \
    "--server.fileWatcherType=none", "--browser.gatherUsageStats=false", \
    "--client.toolbarMode=viewer", "--browser.serverAddress=127.0.0.1"]
