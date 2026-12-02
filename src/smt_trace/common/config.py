"""Settings from environment variables. Locally: `uv run --env-file .env ...`."""

import os
from dataclasses import dataclass

from psycopg.conninfo import make_conninfo


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"environment variable {name} is not set")
    return value


def _dsn(prefix: str, default_port: str, default_name: str) -> str:
    return make_conninfo(
        # Not "localhost": it tries IPv6 first, and the ports are published on IPv4 only.
        host=os.environ.get(f"{prefix}_HOST", "127.0.0.1"),
        port=os.environ.get(f"{prefix}_PORT", default_port),
        dbname=os.environ.get(f"{prefix}_DB", default_name),
        user=os.environ.get(f"{prefix}_USER", default_name),
        password=_required(f"{prefix}_PASSWORD"),
        connect_timeout=10,
    )


def oltp_dsn() -> str:
    return _dsn("POSTGRES_OLTP", "5433", "oltp")


def dwh_dsn() -> str:
    return _dsn("POSTGRES_DWH", "5434", "dwh")


def kafka_bootstrap() -> str:
    return os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")


def connect_url() -> str:
    """Kafka Connect REST API, as seen from where the caller runs."""
    return os.environ.get("CONNECT_URL", "http://127.0.0.1:8083")


@dataclass(frozen=True)
class S3Settings:
    endpoint_url: str
    access_key: str
    secret_key: str
    bucket: str


def s3_settings() -> S3Settings:
    return S3Settings(
        endpoint_url=os.environ.get("S3_ENDPOINT_URL", "http://127.0.0.1:9000"),
        access_key=_required("RUSTFS_ACCESS_KEY"),
        secret_key=_required("RUSTFS_SECRET_KEY"),
        bucket=os.environ.get("S3_BUCKET", "smt-lake"),
    )


@dataclass(frozen=True)
class LLMSettings:
    base_url: str
    model: str
    api_key: str | None


def llm_settings() -> LLMSettings | None:
    """An OpenAI-compatible chat completions endpoint, or None (template mode) unless both
    LLM_BASE_URL and LLM_MODEL are set. LLM_API_KEY is optional (local servers need none)."""
    base_url = os.environ.get("LLM_BASE_URL", "").strip()
    model = os.environ.get("LLM_MODEL", "").strip()
    if not base_url or not model:
        return None
    return LLMSettings(
        base_url=base_url.rstrip("/"),
        model=model,
        api_key=os.environ.get("LLM_API_KEY", "").strip() or None,
    )
