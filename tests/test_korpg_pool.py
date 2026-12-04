"""The korpg pool: size limit, dropped connections, close and the DSN scheme."""

from __future__ import annotations

import asyncio
import functools
import os
from collections.abc import Awaitable, Callable

import pytest

pytest.importorskip("korpg")

from korbase import Database  # noqa: E402
from korbase._errors import ConnectionFailed, DatabaseError  # noqa: E402

BASE = os.environ.get("KORBASE_TEST_DSN")
pytestmark = [pytest.mark.skipif(BASE is None, reason="KORBASE_TEST_DSN not set")]


def _sync(main: Callable[[], Awaitable[None]]) -> Callable[[], None]:
    """Run an async test body on a fresh event loop."""

    @functools.wraps(main)
    def wrapper() -> None:
        """Run `main`."""
        asyncio.run(main())  # type: ignore[arg-type]

    return wrapper


def _dsn() -> str:
    """Return the test DSN with the korpg scheme and TLS off."""
    assert BASE is not None
    return BASE.replace("postgresql://", "postgresql+korpg://", 1) + "?sslmode=disable"


async def _pid(db: Database) -> int:
    """Return the backend pid of the connection a query ran on."""
    async with db._conn() as conn:
        _, rows = await conn.fetch_columns("SELECT pg_backend_pid()", [])
    return int(rows[0][0])  # type: ignore[call-overload]


@_sync
async def test_open_run_close() -> None:
    """Open, query and close through korpg."""
    db = await Database.connect(_dsn())
    async with db._conn() as conn:
        assert await conn.execute("SELECT 1", []) == "SELECT 1"
    await db.close()


@_sync
async def test_max_size_respected() -> None:
    """Twenty concurrent queries never use more than `max_size` connections."""
    db = await Database.connect(_dsn(), max_size=3)

    async def one() -> int:
        """Run a slow query and return its pid."""
        async with db._conn() as conn:
            _, rows = await conn.fetch_columns("SELECT pg_backend_pid(), pg_sleep(0.05)", [])
        return int(rows[0][0])  # type: ignore[call-overload]

    pids = await asyncio.gather(*(one() for _ in range(20)))
    await db.close()
    assert len(set(pids)) <= 3


@_sync
async def test_cancelled_connection_is_dropped() -> None:
    """A connection cancelled mid-query is closed; the pool keeps working."""
    db = await Database.connect(_dsn(), max_size=1)
    first = await _pid(db)

    async def slow() -> None:
        """Hold the connection in a long query."""
        async with db._conn() as conn:
            await conn.execute("SELECT pg_sleep(5)", [])

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(slow(), 0.2)
    assert await _pid(db) != first
    await db.close()


@_sync
async def test_error_in_transaction_keeps_pool_usable() -> None:
    """A failed transaction does not poison the pool."""
    db = await Database.connect(_dsn(), max_size=1)
    with pytest.raises(DatabaseError):
        async with db._conn() as conn, conn.transaction():
            await conn.execute("SELECT 1/0", [])
    assert await _pid(db) > 0
    await db.close()


@_sync
async def test_use_after_close_fails() -> None:
    """Acquiring from a closed pool raises `ConnectionFailed`."""
    db = await Database.connect(_dsn())
    await db.close()
    with pytest.raises(ConnectionFailed):
        async with db._conn():
            pass
