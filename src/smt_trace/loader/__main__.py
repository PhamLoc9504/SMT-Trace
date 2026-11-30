"""Load new lake files into Bronze.

Usage: `uv run --env-file .env python -m smt_trace.loader`
"""

import logging
import sys

from smt_trace.loader import load_from_env


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    result = load_from_env()
    print(result.message)
    if result.data:
        print(result.data)
    if result.error:
        print(f"error: {result.error}")
    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main())
