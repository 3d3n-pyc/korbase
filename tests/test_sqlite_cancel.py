"""Cancellation, shutdown and responsiveness tests for the SQLite backend."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

from korbase import Database, UniqueViolation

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
