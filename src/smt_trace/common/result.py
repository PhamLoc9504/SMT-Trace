from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ResultObject:
    """Standard return value of DB and service functions. Callers must check `success`."""

    success: bool
    data: Any = None
    message: str = ""
    error: str | None = None
