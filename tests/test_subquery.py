"""Subqueries in expressions: IN, EXISTS and scalar, compiled and run on both backends."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated, Optional

import pytest

from korbase import PK, Database, KorbaseError, cols, insert, param, select, table, update
from korbase._dialect import PG, SQLITE
from korbase._expr import coalesce, exists


@table("sq_users")
@dataclass
class User:
    """A user."""

    id: Annotated[int, PK()]
    name: str
    score: Optional[int] = None


@table("sq_notes")
@dataclass
class Note:
    """A notification."""

    id: Annotated[int, PK()]
    user_id: int
    unread: int


u = cols(User)
n = cols(Note)
SETUP = """
DROP TABLE IF EXISTS sq_notes;
DROP TABLE IF EXISTS sq_users;
CREATE TABLE sq_users (id int PRIMARY KEY, name text NOT NULL, score int);
CREATE TABLE sq_notes (id int PRIMARY KEY, user_id int NOT NULL, unread int NOT NULL);
"""
USERS = [User(1, "ann", 10), User(2, "bob", 20), User(3, "cy", 30)]
NOTES = [Note(1, 1, 1), Note(2, 1, 0), Note(3, 2, 1), Note(4, 1, 1)]


def noted():
    """Users ids that have an unread note."""
    return select(Note).columns(n.user_id).where(n.unread == 1)


def slot_names(done) -> list:
    """Return the param name or the value of each slot, in order."""
    return [getattr(s, "name", None) or s.value for s in done.slots]  # type: ignore[union-attr]


def test_in_subquery_sql() -> None:
    q = (
        select(User)
        .columns(u.name)
        .where(u.score > param("lo"), u.id.in_(noted().where(n.id > 0)), u.score < param("hi"))
    )
    done = q.compile(PG)
    assert done.sql == (
        'SELECT "sq_users"."name" FROM "sq_users" WHERE (("sq_users"."score" > $1 AND '
        '"sq_users"."id" IN (SELECT "sq_notes"."user_id" FROM "sq_notes" WHERE ("sq_notes"."unread" = $2 AND '
        '"sq_notes"."id" > $3))) AND "sq_users"."score" < $4)'
    )
    assert slot_names(done) == ["lo", 1, 0, "hi"]
    lite = q.compile(SQLITE)
    assert "IN (SELECT" in lite.sql and "?4" in lite.sql
    assert slot_names(lite) == ["lo", 1, 0, "hi"]


def test_not_in_and_exists_sql() -> None:
    q = select(User).where(~u.id.in_(noted()), exists(select(Note).where(n.user_id == u.id)) | ~exists(noted()))
    sql = q.compile(PG).sql
    assert "(NOT " in sql and " IN (SELECT " in sql
    assert 'EXISTS (SELECT "sq_notes"."id", "sq_notes"."user_id", "sq_notes"."unread" FROM "sq_notes" WHERE' in sql
    assert '"sq_notes"."user_id" = "sq_users"."id"' in sql


def test_scalar_sql_with_params_around() -> None:
    latest = (
        select(Note).columns(n.id).where(n.user_id == u.id, n.unread == param("flag")).order_by(n.id.desc()).limit(1)
    )
    q = select(User).columns(u.name, latest.scalar()).where(u.score > param("lo")).limit(param("cap"))
    done = q.compile(PG)
    assert done.sql == (
        'SELECT "sq_users"."name", (SELECT "sq_notes"."id" FROM "sq_notes" WHERE ("sq_notes"."user_id" = '
        '"sq_users"."id" AND "sq_notes"."unread" = $1) ORDER BY "sq_notes"."id" DESC LIMIT $2) '
        'FROM "sq_users" WHERE "sq_users"."score" > $3 LIMIT $4'
    )
    assert slot_names(done) == ["flag", 1, "lo", "cap"]
    assert "?3" in q.compile(SQLITE).sql


def test_shared_named_param_across_scopes() -> None:
    q = select(User).where(u.id == param("x"), exists(select(Note).where(n.user_id == param("x"))))
    done = q.compile(PG)
    assert len(done.slots) == 1 and done.sql.count("$1") == 2


def test_subquery_needs_one_column() -> None:
    with pytest.raises(KorbaseError, match="exactly one column"):
        u.id.in_(select(Note).columns(n.id, n.user_id))
    with pytest.raises(KorbaseError, match="exactly one column"):
        u.id.in_(select(Note))
    with pytest.raises(KorbaseError, match="exactly one column"):
        select(Note).columns(n.id, n.user_id).scalar()


def test_unknown_outer_table_refused() -> None:
    q = select(User).where(exists(select(Note).where(n.user_id == cols(Other).id)))
    with pytest.raises(KorbaseError, match="sq_other"):
        q.compile()


@table("sq_other")
@dataclass
class Other:
    """A table no query includes."""

    id: Annotated[int, PK()]


def test_scalar_type_and_arithmetic() -> None:
    top = select(Note).columns(n.id.max()).scalar()
    assert top.py_type is int
    q = select(User).columns(coalesce(top, 0) + 1).where(u.score > top)
    assert "COALESCE" in q.compile(PG).sql.upper()


def test_update_set_scalar_sql() -> None:
    q = (
        update(User)
        .set(score=select(Note).columns(n.id.max()).scalar())
        .where(exists(select(Note).where(n.user_id == u.id)))
    )
    sql = q.compile(PG).sql
    assert sql.startswith('UPDATE "sq_users" SET "score" = (SELECT ')
    assert '"sq_notes"."user_id" = "sq_users"."id"' in sql


def run_db(dsn: str, body) -> None:
    """Create the tables, load the rows and await `body(db)`."""

    async def main() -> None:
        async with await Database.connect(dsn) as db:
            async with db._pool.acquire() as conn:
                await conn.execute_script(SETUP)
            for user in USERS:
                await db.run(insert(User).values(id=user.id, name=user.name, score=user.score))
            for note in NOTES:
                await db.run(insert(Note).values(id=note.id, user_id=note.user_id, unread=note.unread))
            await body(db)

    asyncio.run(main())


def test_in_not_in_exists_db(backend_dsn: str) -> None:
    mine = select(Note).where(n.user_id == u.id)
    cases = [
        (u.id.in_(noted()), ["ann", "bob"]),
        (~u.id.in_(noted()), ["cy"]),
        (exists(mine), ["ann", "bob"]),
        (~exists(mine), ["cy"]),
        ((u.score > param("lo")) & u.id.in_(noted().where(n.id > 1)), ["bob"]),
    ]

    async def body(db) -> None:
        for cond, want in cases:
            q = select(User).columns(u.name).where(cond)
            rows = await db.run(q, **({"lo": 10} if q.compile().names else {}))
            assert sorted(r[0] for r in rows) == want

    run_db(backend_dsn, body)


def test_correlated_scalar_db(backend_dsn: str) -> None:
    latest = select(Note).columns(n.id).where(n.user_id == u.id).order_by(n.id.desc()).limit(1).scalar()

    async def body(db) -> None:
        rows = await db.run(select(User).columns(u.name, latest).order_by(u.id.asc()))
        assert rows == [("ann", 4), ("bob", 3), ("cy", None)]
        rows = await db.run(select(User).columns(u.name).where(latest == 4))
        assert rows == [("ann",)]
        rows = await db.run(select(User).columns(u.name).where(latest > param("m")), m=0)
        assert sorted(rows) == [("ann",), ("bob",)]
        await db.run(update(User).set(score=latest).where(u.id == 2))
        assert await db.run(select(User).columns(u.score).where(u.id == 2)) == [(3,)]

    run_db(backend_dsn, body)
