"""Cancellation, shutdown and responsiveness tests for the SQLite backend."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from korbase import Database, DatabaseError, UniqueViolation
from korbase._sqlite import _SqliteConn

_SLOW = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 3000000) SELECT count(*) FROM c"


def _dsn(path: Path) -> str:
    """Return the DSN of a file database."""
    return f"sqlite:///{path}"


async def _open(path: Path, size: int = 1) -> Database:
    """Open a file database with table `t`."""
    db = await Database.connect(_dsn(path), size=size)
    await db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, who TEXT UNIQUE)")
    return db


async def _cancel(task: asyncio.Task[object]) -> None:
    """Cancel `task` and wait for it to end with `CancelledError`."""
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def _count(db: Database) -> int:
    """Return the number of rows in `t`."""
    return (await db.fetch("SELECT count(*) FROM t"))[0][0]


def _threads() -> list[str]:
    """Return the names of live korbase sqlite threads."""
    return [t.name for t in threading.enumerate() if t.name.startswith("korbase-sqlite")]


def test_cancel_running_query(tmp_path: Path) -> None:
    asyncio.run(_cancel_running_query(tmp_path))


async def _cancel_running_query(tmp_path: Path) -> None:
    """A cancelled slow query raises and leaves the connection usable."""
    async with await _open(tmp_path / "a.db") as db:
        await _cancel(asyncio.ensure_future(db.fetch(_SLOW)))
        await db.execute("INSERT INTO t (who) VALUES ('a')")
        assert await _count(db) == 1
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (who) VALUES ('b')")
        assert await _count(db) == 2


def test_cancel_running_query_memory() -> None:
    asyncio.run(_cancel_memory())


async def _cancel_memory() -> None:
    """The same, on an in-memory database."""
    async with await Database.connect("sqlite::memory:") as db:
        await _cancel(asyncio.ensure_future(db.fetch(_SLOW)))
        assert await db.fetch("SELECT 1") == [(1,)]


def test_cancel_twice(tmp_path: Path) -> None:
    asyncio.run(_cancel_twice(tmp_path))


async def _cancel_twice(tmp_path: Path) -> None:
    """A second cancel during the cleanup of the first does not break the pool."""
    async with await _open(tmp_path / "a.db") as db:
        task = asyncio.ensure_future(db.fetch(_SLOW))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await db.execute("INSERT INTO t (who) VALUES ('a')")
        assert await _count(db) == 1


def test_cancel_in_transaction_rolls_back(tmp_path: Path) -> None:
    asyncio.run(_cancel_in_transaction(tmp_path))


async def _cancel_in_transaction(tmp_path: Path) -> None:
    """Cancelling inside a transaction rolls the INSERT back."""

    async def work() -> None:
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (who) VALUES ('gone')")
            await tx.fetch(_SLOW)

    async with await _open(tmp_path / "a.db") as db:
        await _cancel(asyncio.ensure_future(work()))
        assert await _count(db) == 0
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (who) VALUES ('kept')")
        assert await db.fetch("SELECT who FROM t") == [("kept",)]


def test_cancel_in_savepoint(tmp_path: Path) -> None:
    asyncio.run(_cancel_in_savepoint(tmp_path))


async def _cancel_in_savepoint(tmp_path: Path) -> None:
    """Cancelling inside a nested savepoint rolls back everything and frees the pool."""

    async def work() -> None:
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (who) VALUES ('outer')")
            async with tx.transaction() as inner:
                await inner.execute("INSERT INTO t (who) VALUES ('inner')")
                await inner.fetch(_SLOW)

    async with await _open(tmp_path / "a.db") as db:
        await _cancel(asyncio.ensure_future(work()))
        assert await _count(db) == 0
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (who) VALUES ('next')")
        assert await _count(db) == 1


def test_close_with_query_in_flight(tmp_path: Path) -> None:
    asyncio.run(_close_in_flight(tmp_path))


async def _close_in_flight(tmp_path: Path) -> None:
    """Closing while a query runs does not hang and leaves no thread."""
    db = await _open(tmp_path / "a.db")
    task = asyncio.ensure_future(db.fetch(_SLOW))
    await asyncio.sleep(0.05)
    await asyncio.wait_for(db.close(), 5)
    await asyncio.wait({task}, timeout=5)
    assert task.done()
    if not task.cancelled():
        task.exception()
    deadline = time.monotonic() + 5
    while _threads() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert _threads() == []


def test_sql_error_propagates(tmp_path: Path) -> None:
    asyncio.run(_sql_error(tmp_path))


async def _sql_error(tmp_path: Path) -> None:
    """A constraint violation raises the Korbase error and the connection survives."""
    async with await _open(tmp_path / "a.db") as db:
        await db.execute("INSERT INTO t (who) VALUES ('a')")
        with pytest.raises(UniqueViolation):
            await db.execute("INSERT INTO t (who) VALUES ('a')")
        with pytest.raises(UniqueViolation):
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO t (who) VALUES ('a')")
        await db.execute("INSERT INTO t (who) VALUES ('b')")
        assert await _count(db) == 2


def test_many_concurrent_tasks(tmp_path: Path) -> None:
    asyncio.run(_many_tasks(tmp_path))


async def _many_tasks(tmp_path: Path) -> None:
    """50 tasks mixing reads and writes on 4 connections all complete."""

    async def job(i: int) -> None:
        if i % 2:
            await db.fetch("SELECT count(*) FROM t")
            return
        async with db.transaction() as tx:
            await tx.execute(f"INSERT INTO t (who) VALUES ('w{i}')")

    async with await _open(tmp_path / "a.db", size=4) as db:
        await asyncio.wait_for(asyncio.gather(*(job(i) for i in range(50))), 20)
        assert await _count(db) == 25


def test_event_loop_stays_responsive(tmp_path: Path) -> None:
    asyncio.run(_responsive(tmp_path))


async def _responsive(tmp_path: Path) -> None:
    """A heartbeat keeps ticking while a slow query runs."""
    gaps: list[float] = []

    async def beat() -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    async with await _open(tmp_path / "a.db") as db:
        hb = asyncio.ensure_future(beat())
        await asyncio.sleep(0.05)
        gaps.clear()
        await db.fetch(_SLOW)
        hb.cancel()
    assert len(gaps) > 5
    assert max(gaps) < 0.2


def test_cancel_in_transaction_aborts_it(tmp_path: Path) -> None:
    asyncio.run(_abort_after_cancel(tmp_path))


async def _abort_after_cancel(tmp_path: Path) -> None:
    """After a cancelled query, the block cannot go on or commit; the pool recovers."""
    async with await _open(tmp_path / "a.db") as db:
        with pytest.raises(DatabaseError, match="rolled back"):
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO t (who) VALUES ('first')")
                with pytest.raises(TimeoutError):
                    async with asyncio.timeout(0.05):
                        await tx.fetch(_SLOW)
                with pytest.raises(DatabaseError, match="rolled back"):
                    await tx.execute("INSERT INTO t (who) VALUES ('second')")
        assert await _count(db) == 0
        await db.execute("INSERT INTO t (who) VALUES ('ok')")
        assert await _count(db) == 1


def test_cancel_in_savepoint_aborts_all(tmp_path: Path) -> None:
    asyncio.run(_abort_savepoint(tmp_path))


async def _abort_savepoint(tmp_path: Path) -> None:
    """The abort covers the whole transaction, and the original error wins on exit."""
    async with await _open(tmp_path / "a.db") as db:
        with pytest.raises(ZeroDivisionError):
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO t (who) VALUES ('first')")
                with pytest.raises(DatabaseError):
                    async with tx.transaction() as inner:
                        with pytest.raises(TimeoutError):
                            async with asyncio.timeout(0.05):
                                await inner.fetch(_SLOW)
                        await inner.fetch("SELECT 1")
                with pytest.raises(DatabaseError):
                    await tx.fetch("SELECT 1")
                raise ZeroDivisionError
        assert await _count(db) == 0
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (who) VALUES ('next')")
        assert await _count(db) == 1


def test_numpy_like_param_is_not_none_checked() -> None:
    """A param whose `==` is ambiguous does not break the None check."""

    class Arrayish:
        def __eq__(self, other: object) -> bool:  # type: ignore[override]
            raise ValueError("truth value is ambiguous")

        __hash__ = None  # type: ignore[assignment]

    from korbase._db import _args

    class Fake:
        names = frozenset({"a"})
        eq_names = ("a",)
        arith = ()
        slots = ()

    assert _args(Fake(), {"a": Arrayish()}) == []  # type: ignore[arg-type]


def test_close_cancelled_and_concurrent(tmp_path: Path) -> None:
    asyncio.run(_close_cancelled(tmp_path))


async def _close_cancelled(tmp_path: Path) -> None:
    """A cancelled close() re-raises after the join; a second close() waits for the first."""
    db = await _open(tmp_path / "a.db")
    slow = asyncio.ensure_future(db.fetch(_SLOW))
    await asyncio.sleep(0.05)
    first = asyncio.ensure_future(db.close())
    await asyncio.sleep(0)
    second = asyncio.ensure_future(db.close())
    await asyncio.sleep(0.01)
    assert not second.done()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    await second
    assert _threads() == []
    await asyncio.wait({slow}, timeout=5)
    if not slow.cancelled():
        slow.exception()


def test_use_after_close_is_a_database_error(tmp_path: Path) -> None:
    asyncio.run(_use_after_close(tmp_path))


async def _use_after_close(tmp_path: Path) -> None:
    """A closed connection raises DatabaseError, not RuntimeError."""
    db = await _open(tmp_path / "a.db")
    await db.close()
    with pytest.raises(DatabaseError, match="closed"):
        await db.fetch("SELECT 1")


def test_open_failure_closes_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing PRAGMA closes the sqlite3 connection before the error goes up."""
    closed: list[bool] = []

    class Broken:
        def execute(self, sql: str) -> None:
            raise sqlite3.OperationalError("boom")

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: Broken())
    conn = _SqliteConn(":memory:", 5000)
    with pytest.raises(sqlite3.OperationalError):
        conn._open()
    assert closed == [True]
    assert conn._db is None
