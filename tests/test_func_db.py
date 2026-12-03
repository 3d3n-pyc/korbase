"""SQL functions, CASE, LIKE with escape and now() on SQLite and Postgres."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Optional

import msgspec
import pytest

from korbase import PK, Database, KorbaseError, cols, insert, select, table, update
from korbase._expr import case, coalesce, func, length, lower, now, param


@table("func_accounts")
class FuncAccount(msgspec.Struct):
    id: Annotated[int, PK()]
    name: str
    username: str
    nullable_score: Optional[int]
    score: int
    status: str
    seen_at: Optional[datetime]


SETUP = """
DROP TABLE IF EXISTS func_accounts;
CREATE TABLE func_accounts (
    id int PRIMARY KEY,
    name text NOT NULL,
    username text NOT NULL,
    nullable_score int,
    score int NOT NULL,
    status text NOT NULL,
    seen_at timestamp
);
"""
c: Any = cols(FuncAccount)

ROWS = [
    FuncAccount(id=1, name="Bob", username="bob", nullable_score=None, score=5, status="new", seen_at=None),
    FuncAccount(id=2, name="alice", username="art_1%", nullable_score=7, score=3, status="new", seen_at=None),
    FuncAccount(id=3, name="Carol", username="artx1%", nullable_score=4, score=9, status="old", seen_at=None),
]


def run_db(fn: Callable[[Database], Awaitable[None]], dsn: str, rows: list[FuncAccount] = ROWS) -> None:
    """Create a fresh table, insert `rows`, then run `fn` against the database."""

    async def go() -> None:
        async with await Database.connect(dsn) as db:
            async with db._pool.acquire() as conn:
                await conn.execute_script(SETUP)
            for row in rows:
                await db.run(insert(FuncAccount).values(**msgspec.structs.asdict(row)))
            await fn(db)

    asyncio.run(go())


def test_select_functions_and_case_labels(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        q = (
            select(FuncAccount)
            .columns(
                lower(c.name),
                length(c.name),
                coalesce(c.nullable_score, 0),
                case((c.score > 4, "high"), else_="low"),
            )
            .order_by(c.id)
        )
        assert await db.run(q) == [
            ("bob", 3, 0, "high"),
            ("alice", 5, 7, "low"),
            ("carol", 5, 4, "high"),
        ]

    run_db(body, backend_dsn)


def test_order_by_lower(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        rows = await db.run(select(FuncAccount).order_by(lower(c.name)))
        assert [r.name for r in rows] == ["alice", "Bob", "Carol"]

    run_db(body, backend_dsn)


def test_like_with_escape_matches_literal_wildcards(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        q = select(FuncAccount).where(lower(c.username).like(lower(param("p")), escape="\\")).order_by(c.id)
        # The escaped pattern matches only the literal "art_1%" (id 2).
        rows = await db.run(q, p="ART\\_1\\%")
        assert [r.id for r in rows] == [2]
        # Without escaping, "_" matches any character, so "artx1%" matches too.
        rows = await db.run(q, p="ART_1%")
        assert [r.id for r in rows] == [2, 3]

    run_db(body, backend_dsn)


def test_like_escape_no_match(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        q = select(FuncAccount).where(lower(c.username).like(lower(param("p")), escape="\\"))
        assert await db.run(q, p="nothing\\%") == []

    run_db(body, backend_dsn)


def test_empty_table_gives_no_rows(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        q = select(FuncAccount).columns(lower(c.name), coalesce(c.nullable_score, 0))
        assert await db.run(q) == []

    run_db(body, backend_dsn, rows=[])


def test_update_coalesce_plus_one(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        await db.run(update(FuncAccount).set(score=coalesce(c.score, 0) + 1).where(id=1))
        rows = await db.run(select(FuncAccount).columns(c.score).order_by(c.id))
        assert rows == [(6,), (3,), (9,)]

    run_db(body, backend_dsn)


def test_update_coalesce_null_becomes_value(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        await db.run(update(FuncAccount).set(nullable_score=coalesce(c.nullable_score, 0) + 1).all_rows())
        rows = await db.run(select(FuncAccount).columns(c.nullable_score).order_by(c.id))
        assert rows == [(1,), (8,), (5,)]

    run_db(body, backend_dsn)


def test_update_case_sets_status(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        await db.run(update(FuncAccount).set(status=case((c.score > 4, "high"), else_="low")).all_rows())
        rows = await db.run(select(FuncAccount).columns(c.status).order_by(c.id))
        assert rows == [("high",), ("low",), ("high",)]

    run_db(body, backend_dsn)


def test_distinct_columns(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        rows = await db.run(select(FuncAccount).distinct().columns(c.status))
        assert sorted(rows) == [("new",), ("old",)]

    run_db(body, backend_dsn)


def test_now_set_and_compared(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        await db.run(update(FuncAccount).set(seen_at=now()).where(id=1))
        row = await db.first(select(FuncAccount).where(id=1))
        assert row is not None and row.seen_at is not None
        past = datetime(2000, 1, 1)
        assert len(await db.run(select(FuncAccount).where(now() > past))) == 3
        assert await db.run(select(FuncAccount).where(now() < past)) == []

    run_db(body, backend_dsn)


def test_update_with_now_is_current_utc(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        before = datetime.now(timezone.utc)
        await db.run(update(FuncAccount).set(seen_at=now()).where(id=1))
        after = datetime.now(timezone.utc)
        row = await db.first(select(FuncAccount).where(id=1))
        assert row is not None and row.seen_at is not None
        seen = row.seen_at if row.seen_at.tzinfo else row.seen_at.replace(tzinfo=timezone.utc)
        assert before - timedelta(seconds=1) <= seen <= after + timedelta(seconds=1)

    run_db(body, backend_dsn)


def test_func_invalid_name_refused() -> None:
    with pytest.raises(KorbaseError):
        func("bad name", c.score)
