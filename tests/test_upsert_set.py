"""Custom `DO UPDATE` with `upsert(...).set(...)` and `excluded(...)`."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Optional

import msgspec
import pytest

from korbase import PK, Database, KorbaseError, case, coalesce, cols, excluded, param, select, table, upsert
from korbase._dialect import PG, SQLITE


@table("ups_items")
class Item(msgspec.Struct):
    id: Annotated[int, PK()]
    n: int
    name: str
    seen: Optional[str] = None
    tier: str = "low"


@table("ups_other")
class Other(msgspec.Struct):
    id: Annotated[int, PK()]
    n: int


SETUP = """
DROP TABLE IF EXISTS ups_items;
CREATE TABLE ups_items (id integer PRIMARY KEY, n integer NOT NULL, name text NOT NULL, seen text, tier text NOT NULL DEFAULT 'low');
INSERT INTO ups_items (id, n, name, seen) VALUES (1, 10, 'old', 'keep');
"""


def run(dsn: str, body: Any) -> None:
    """Run `body(db)` against a fresh table."""

    async def main() -> None:
        async with await Database.connect(dsn) as db:
            async with db._pool.acquire() as conn:
                await conn.execute_script(SETUP)
            await body(db)

    asyncio.run(main())


def test_compile_both_dialects() -> None:
    """The SET clause renders excluded columns and expressions on both dialects."""
    c, e = cols(Item), excluded(Item)
    q = (
        upsert(Item)
        .values(id=1, n=2, name="x")
        .on_conflict("id")
        .set(n=c.n + e.n, name=e.name, seen=coalesce(e.seen, c.seen))
    )
    pg, lite = q.compile(PG).sql, q.compile(SQLITE).sql
    assert (
        'ON CONFLICT ("id") DO UPDATE SET "n" = ("ups_items"."n" + "excluded"."n"), "name" = "excluded"."name", ' in pg
    )
    assert 'coalesce("excluded"."seen", "ups_items"."seen")' in pg
    assert '"excluded"."name"' in lite and "?1" in lite


def test_plain_values_and_params_bind_after_row() -> None:
    """Plain and param() values in set() bind after the inserted row."""
    q = upsert(Item).values(id=1, n=2, name="x").on_conflict("id").set(tier="hi", name=param("p"))
    compiled = q.compile(PG)
    assert 'DO UPDATE SET "tier" = $4, "name" = $5' in compiled.sql


def test_rows_with_set() -> None:
    """Bulk rows work with set()."""
    q = upsert(Item).rows([{"id": 1, "n": 1, "name": "a"}, {"id": 2, "n": 2, "name": "b"}]).on_conflict("id")
    assert '"n" = ("ups_items"."n" + "excluded"."n")' in q.set(n=cols(Item).n + excluded(Item).n).compile(PG).sql


def test_refusals() -> None:
    """Other tables, unknown columns and empty set() are refused."""
    q = upsert(Item).values(id=1, n=2, name="x").on_conflict("id")
    with pytest.raises(KorbaseError):
        q.set(n=cols(Other).n)
    with pytest.raises(KorbaseError):
        q.set(nope=1)
    with pytest.raises(KorbaseError):
        q.set()


def test_default_unchanged() -> None:
    """Without set(), every inserted column is taken from EXCLUDED."""
    q = upsert(Item).values(id=1, n=2, name="x").on_conflict("id")
    assert '"n" = EXCLUDED."n", "name" = EXCLUDED."name"' in q.compile(PG).sql


def test_counter_increment(backend_dsn: str) -> None:
    """n = n + excluded.n adds the proposed value to the stored one."""

    async def body(db: Database) -> None:
        q = upsert(Item).values(id=1, n=5, name="new").on_conflict("id").set(n=cols(Item).n + excluded(Item).n)
        got = (await db.run(q))[0]
        assert (got.n, got.name) == (15, "old")

    run(backend_dsn, body)


def test_keep_old_if_new_null(backend_dsn: str) -> None:
    """coalesce(excluded.seen, seen) keeps the old value when the new one is null."""

    async def body(db: Database) -> None:
        c, e = cols(Item), excluded(Item)
        q = upsert(Item).values(id=1, n=1, name="x").on_conflict("id").set(seen=coalesce(e.seen, c.seen))
        assert (await db.run(q))[0].seen == "keep"
        q = upsert(Item).values(id=1, n=1, name="x", seen="fresh").on_conflict("id").set(seen=coalesce(e.seen, c.seen))
        assert (await db.run(q))[0].seen == "fresh"

    run(backend_dsn, body)


def test_account_shape_and_case(backend_dsn: str) -> None:
    """Update some columns from excluded, keep others, and use case()."""

    async def body(db: Database) -> None:
        c, e = cols(Item), excluded(Item)
        tier = case((e.n > 5, "high"), else_="low")
        q = upsert(Item).values(id=1, n=9, name="renamed").on_conflict("id").set(name=e.name, tier=tier)
        got = (await db.run(q))[0]
        assert (got.n, got.name, got.seen, got.tier) == (10, "renamed", "keep", "high")
        rows = upsert(Item).rows([{"id": 1, "n": 1, "name": "a"}, {"id": 2, "n": 2, "name": "b"}]).on_conflict("id")
        got2 = await db.run(rows.set(n=c.n + e.n, name=e.name))
        assert sorted((r.id, r.n, r.name) for r in got2) == [(1, 11, "a"), (2, 2, "b")]
        assert len(await db.run(select(Item))) == 2

    run(backend_dsn, body)


def test_do_nothing_compile() -> None:
    """do_nothing() renders DO NOTHING with or without a target, and refuses set()."""
    q = upsert(Item).values(id=1, n=2, name="x")
    assert " ON CONFLICT DO NOTHING" in q.do_nothing().compile(PG).sql
    assert 'ON CONFLICT ("id") DO NOTHING' in q.on_conflict("id").do_nothing().compile(SQLITE).sql
    with pytest.raises(KorbaseError):
        q.on_conflict("id").do_nothing().set(n=1).compile(PG)
    with pytest.raises(KorbaseError):
        q.on_conflict("id").set(n=1).do_nothing().compile(PG)


def test_do_nothing_pk_and_target(backend_dsn: str) -> None:
    """A PK clash keeps the old row and returns nothing, with or without a target."""

    async def body(db: Database) -> None:
        q = upsert(Item).values(id=1, n=99, name="new")
        assert await db.run(q.do_nothing()) == []
        assert await db.run(q.on_conflict("id").do_nothing()) == []
        assert (await db.run(select(Item).where(cols(Item).id == 1)))[0].n == 10

    run(backend_dsn, body)


def test_do_nothing_unique_column(backend_dsn: str) -> None:
    """Without a target, a clash on a unique column other than the PK is ignored."""

    async def body(db: Database) -> None:
        async with db._pool.acquire() as conn:
            await conn.execute_script("CREATE UNIQUE INDEX ups_name ON ups_items (name)")
        assert await db.run(upsert(Item).values(id=2, n=1, name="old").do_nothing()) == []
        assert len(await db.run(select(Item))) == 1

    run(backend_dsn, body)


def test_do_nothing_bulk(backend_dsn: str) -> None:
    """Bulk rows insert the new ones and skip the duplicates."""

    async def body(db: Database) -> None:
        rows = [{"id": i, "n": i, "name": f"r{i}"} for i in (1, 2, 3)]
        got = await db.run(upsert(Item).rows(rows).on_conflict("id").do_nothing())
        assert sorted(r.id for r in got) == [2, 3]
        assert (await db.run(select(Item).where(cols(Item).id == 1)))[0].n == 10

    run(backend_dsn, body)
