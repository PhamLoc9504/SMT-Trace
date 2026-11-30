from types import TracebackType

import psycopg


class UnitOfWork:
    """One psycopg connection, one transaction: commit on success, roll back on error.

    Exceptions are not swallowed. Services catch them outside the `with` block, after rollback.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def __enter__(self) -> "UnitOfWork":
        self.conn = psycopg.connect(self._dsn)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            self.conn.close()
