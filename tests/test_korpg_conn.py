"""The korpg `Conn`: every method, nested transactions and the error mapping."""

from __future__ import annotations

import asyncio
import functools
import inspect
import os
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

korpg = pytest.importorskip("korpg")

from korbase._errors import (  # noqa: E402
    CheckViolation,
    ConnectionFailed,
    DatabaseError,
    ForeignKeyViolation,
    NotNullViolation,
    UniqueViolation,
)
from korbase._korpg import KorpgConn  # noqa: E402

DSN = os.environ.get("KORBASE_TEST_DSN")
pytestmark = [pytest.mark.skipif(DSN is None, reason="KORBASE_TEST_DSN not set")]

_SETUP = """
CREATE TEMP TABLE parent (id int PRIMARY KEY);
CREATE TEMP TABLE kid (
    id int CONSTRAINT kid_pk PRIMARY KEY,
    pid int CONSTRAINT kid_fk REFERENCES parent (id),
    name text NOT NULL,
    age int CONSTRAINT kid_age CHECK (age >= 0)
);
INSERT INTO parent VALUES (1);
"""


def with_conn(fn: Callable[..., Awaitable[None]]) -> Callable[..., None]:
    """Run the async test `fn` with a `KorpgConn` on a fresh connection with temp tables."""

    async def main(*args: Any, **kw: Any) -> None:
        """Connect, set up, run `fn`, close."""
        raw = await korpg.connect(f"{DSN}?sslmode=disable")
        try:
            c = KorpgConn(raw)
            await c.execute_script(_SETUP)
            await fn(c, *args, **kw)
        finally:
            await raw.close()

    @functools.wraps(fn)
    def wrapper(*args: Any, **kw: Any) -> None:
        """Drive `main` on a new event loop."""
        asyncio.run(main(*args, **kw))

    params = list(inspect.signature(fn).parameters.values())[1:]
    wrapper.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
    return wrapper


async def _count(conn: KorpgConn) -> int:
    """Count the rows of `kid`."""
    row = await conn.fetchrow("SELECT count(*) FROM kid", (), tuple)
    assert row is not None
    return row[0]


@with_conn
async def test_fetch_and_fetchrow(conn):
    """Rows reach the builder as positional tuples."""
    assert await conn.execute("INSERT INTO kid VALUES ($1, 1, $2, 3)", (1, "a")) == "INSERT 0 1"
    assert await conn.fetch("SELECT id, name FROM kid", (), lambda r: (r[0], r[1])) == [(1, "a")]
    assert await conn.fetchrow("SELECT name FROM kid WHERE id = $1", (1,), lambda r: r[0]) == "a"
    assert await conn.fetchrow("SELECT name FROM kid WHERE id = $1", (9,), tuple) is None


@with_conn
async def test_fetch_columns(conn):
    """Column names come with the rows."""
    names, rows = await conn.fetch_columns("SELECT 1 AS a, 'x'::text AS b WHERE $1::int = 1", (1,))
    assert list(names) == ["a", "b"]
    assert [tuple(r) for r in rows] == [(1, "x")]


@with_conn
async def test_execute_tag_and_script(conn):
    """`execute` returns the tag; a script runs several statements."""
    await conn.execute_script("INSERT INTO kid VALUES (1, 1, 'a', 1); INSERT INTO kid VALUES (2, 1, 'b', 1)")
    assert await conn.execute("UPDATE kid SET age = 5", ()) == "UPDATE 2"


@with_conn
async def test_transaction_commit_and_rollback(conn):
    """Commit keeps the rows; an exception rolls them back."""
    async with conn.transaction():
        await conn.execute("INSERT INTO kid VALUES (1, 1, 'a', 1)", ())
    with pytest.raises(RuntimeError):
        async with conn.transaction():
            await conn.execute("INSERT INTO kid VALUES (2, 1, 'b', 1)", ())
            raise RuntimeError
    assert await _count(conn) == 1


@with_conn
async def test_nested_transaction_savepoint(conn):
    """An inner failure rolls back to its savepoint only."""
    async with conn.transaction():
        await conn.execute("INSERT INTO kid VALUES (1, 1, 'a', 1)", ())
        with pytest.raises(UniqueViolation):
            async with conn.transaction():
                await conn.execute("INSERT INTO kid VALUES (2, 1, 'b', 1)", ())
                await conn.execute("INSERT INTO kid VALUES (1, 1, 'c', 1)", ())
        async with conn.transaction():
            await conn.execute("INSERT INTO kid VALUES (3, 1, 'd', 1)", ())
    assert await _count(conn) == 2


@pytest.mark.parametrize(
    ("sql", "error", "constraint"),
    [
        ("INSERT INTO kid VALUES (1, 1, 'a', 1), (1, 1, 'b', 1)", UniqueViolation, "kid_pk"),
        ("INSERT INTO kid VALUES (1, 99, 'a', 1)", ForeignKeyViolation, "kid_fk"),
        ("INSERT INTO kid VALUES (1, 1, NULL, 1)", NotNullViolation, None),
        ("INSERT INTO kid VALUES (1, 1, 'a', -1)", CheckViolation, "kid_age"),
        ("SELEC 1", DatabaseError, None),
    ],
)
@with_conn
async def test_error_mapping(conn, sql, error, constraint):
    """Server errors become Korbase errors, with the constraint name."""
    with pytest.raises(error) as info:
        await conn.execute(sql, ())
    assert type(info.value) is error
    assert info.value.constraint == constraint


@with_conn
async def test_closed_connection(conn):
    """A closed connection raises `ConnectionFailed`."""
    await conn._conn.close()
    with pytest.raises(ConnectionFailed):
        await conn.fetch("SELECT 1", (), tuple)
