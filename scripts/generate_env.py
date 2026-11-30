"""Create `.env` from `.env.example` with random local development secrets.

Usage: `uv run python scripts/generate_env.py [--force]`
"""

import base64
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLACEHOLDER = "change-me"


def secret_for(name: str) -> str:
    if name == "AIRFLOW_FERNET_KEY":
        return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    return secrets.token_hex(16)


def render(template: str) -> str:
    lines = []
    for line in template.splitlines():
        name, separator, value = line.partition("=")
        if separator and value == PLACEHOLDER and not name.startswith("#"):
            line = f"{name}={secret_for(name)}"
        lines.append(line)
    return "\n".join(lines) + "\n"


def main() -> int:
    target = ROOT / ".env"
    if target.exists() and "--force" not in sys.argv[1:]:
        # Initialized database and storage volumes keep their old passwords.
        print(".env already exists. Use --force to replace it, then reset the volumes.")
        return 1
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    target.write_text(render(template), encoding="utf-8", newline="\n")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
