"""Tests for `.load()` across composite primary keys."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Optional

import msgspec
import pytest

from korbase import PK, Database, KorbaseError, Rel, cols, select, table
from korbase._meta import table_meta


@table("cmp_member")
class Member(msgspec.Struct):
    org_id: Annotated[int, PK()]
    user_id: Annotated[int, PK()]
    name: str
    notes: Annotated[list[Note], Rel(("org_id", "user_id"))] = msgspec.field(default_factory=list)


@table("cmp_note")
class Note(msgspec.Struct):
    id: Annotated[int, PK()]
    org_id: Optional[int]
    user_id: Optional[int]
    member: Annotated[Optional[Member], Rel(("org_id", "user_id"))] = None


SETUP = """
DROP TABLE IF EXISTS cmp_note;
DROP TABLE IF EXISTS cmp_member;
CREATE TABLE cmp_member (org_id int, user_id int, name text NOT NULL, PRIMARY KEY (org_id, user_id));
CREATE TABLE cmp_note (id int PRIMARY KEY, org_id int, user_id int);
INSERT INTO cmp_member VALUES (1, 1, 'a'), (1, 2, 'b'), (2, 1, 'c');
INSERT INTO cmp_note VALUES (1, 1, 1), (2, 1, 1), (3, 2, 1), (4, 1, NULL), (5, NULL, NULL), (6, 9, 9);
"""


def run(dsn: str, body: Any) -> None:
    """Run `body(db)` on a fresh schema."""

    async def main() -> None:
        async with await Database.connect(dsn) as db:
            async with db._pool.acquire() as conn:
                await conn.execute_script(SETUP)
            await body(db)

    asyncio.run(main())


def test_many_to_one(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        notes = await db.run(select(Note).order_by(cols(Note).id.asc()).load(cols(Note).member))
        assert [n.member.name if n.member else None for n in notes] == ["a", "a", "c", None, None, None]

    run(backend_dsn, body)


def test_one_to_many(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        members = await db.run(
            select(Member).order_by(cols(Member).org_id.asc(), cols(Member).user_id.asc()).load(cols(Member).notes)
        )
        assert [[n.id for n in m.notes] for m in members] == [[1, 2], [], [3]]

    run(backend_dsn, body)


def test_more_keys_than_one_batch(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        async with db._pool.acquire() as conn:
            await conn.execute_script(
                "".join(
                    f"INSERT INTO cmp_member VALUES (10, {i}, 'm{i}'); INSERT INTO cmp_note VALUES ({100 + i}, 10, {i});"
                    for i in range(600)
                )
            )
        notes = await db.run(select(Note).where(cols(Note).org_id == 10).load(cols(Note).member))
        assert len(notes) == 600
        assert all(n.member is not None and n.member.user_id == n.user_id for n in notes)
        members = await db.run(select(Member).where(cols(Member).org_id == 10).load(cols(Member).notes))
        assert all(len(m.notes) == 1 for m in members)

    run(backend_dsn, body)


def test_fk_length_mismatch_at_definition() -> None:
    with pytest.raises(KorbaseError, match="fk has 3 fields"):

        @table("cmp_bad")
        class Bad(msgspec.Struct):
            a: Annotated[int, PK()]
            b: Annotated[int, PK()]
            kids: Annotated[list[Note], Rel(("a", "b", "c"))] = msgspec.field(default_factory=list)

        table_meta(Bad)


def test_fk_length_mismatch_at_load(backend_dsn: str) -> None:
    @table("cmp_note")
    class Note2(msgspec.Struct):
        id: Annotated[int, PK()]
        org_id: int
        member: Annotated[Optional[Member], Rel(("org_id", "id", "id"))] = None

    async def body(db: Database) -> None:
        with pytest.raises(KorbaseError, match="fk has 3 fields"):
            await db.run(select(Note2).load(cols(Note2).member))

    run(backend_dsn, body)


def test_single_column_sql_unchanged(backend_dsn: str) -> None:
    from tests.test_relations import PostA, in_clause, with_db

    async def body(db: Database, sqls: list[str]) -> None:
        await db.run(select(PostA).load(cols(PostA).author))
        assert in_clause(backend_dsn, "users", "id") in sqls[1]
        assert "json_each" in sqls[1] or "ANY($1)" in sqls[1]

    with_db(body, backend_dsn)
