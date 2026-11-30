import pytest

from smt_trace.common import uow as uow_module
from smt_trace.common.uow import UnitOfWork


class FakeConnection:
    def __init__(self, fail_commit: bool = False) -> None:
        self.calls: list[str] = []
        self._fail_commit = fail_commit

    def commit(self) -> None:
        self.calls.append("commit")
        if self._fail_commit:
            raise RuntimeError("commit failed")

    def rollback(self) -> None:
        self.calls.append("rollback")

    def close(self) -> None:
        self.calls.append("close")


def use_connection(monkeypatch, conn: FakeConnection) -> None:
    monkeypatch.setattr(uow_module.psycopg, "connect", lambda dsn: conn)


def test_commits_and_closes_on_success(monkeypatch):
    conn = FakeConnection()
    use_connection(monkeypatch, conn)

    with UnitOfWork("dsn") as uow:
        assert uow.conn is conn

    assert conn.calls == ["commit", "close"]


def test_rolls_back_closes_and_reraises_on_error(monkeypatch):
    conn = FakeConnection()
    use_connection(monkeypatch, conn)

    with pytest.raises(ValueError, match="bad row"), UnitOfWork("dsn"):
        raise ValueError("bad row")

    assert conn.calls == ["rollback", "close"]


def test_closes_when_commit_fails(monkeypatch):
    conn = FakeConnection(fail_commit=True)
    use_connection(monkeypatch, conn)

    with pytest.raises(RuntimeError, match="commit failed"), UnitOfWork("dsn"):
        pass

    assert conn.calls == ["commit", "close"]
