"""Self-joins through `alias()`: compiled SQL and mutual follows on both backends."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated

import pytest

from korbase import PK, Database, KorbaseError, alias, cols, insert, select, table
from korbase._dialect import PG, SQLITE


@table("sj_follows")
@dataclass
class Follow:
    """A follow link."""

    id: Annotated[int, PK()]
    user_id: int
    follows_id: int


c = cols(Follow)
SETUP = """
DROP TABLE IF EXISTS sj_follows;
CREATE TABLE sj_follows (id int PRIMARY KEY, user_id int NOT NULL, follows_id int NOT NULL);
"""
A, B, C = 1, 2, 3
LINKS = [Follow(1, A, B), Follow(2, B, A), Follow(3, C, A)]


def friends_query():
    """Return the query listing the mutual follows."""
    f2 = alias(Follow, "f2")
    on = (cols(f2).user_id == c.follows_id) & (cols(f2).follows_id == c.user_id)
    return select(Follow).join(f2, on=on).where(c.user_id == A)


@pytest.mark.parametrize("dialect", [PG, SQLITE])
def test_alias_join_sql(dialect) -> None:
    sql = friends_query().compile(dialect).sql
    assert 'JOIN "sj_follows" AS "f2" ON ' in sql
    assert '"f2"."user_id" = "sj_follows"."follows_id"' in sql
    assert sql.count('"f2"."user_id", "f2"."follows_id"') == 1


def test_self_join_without_alias_refused() -> None:
    with pytest.raises(KorbaseError, match="alias"):
        select(Follow).join(Follow, on=c.id == c.id)


def test_two_aliases_and_duplicate_name() -> None:
    f2, f3 = alias(Follow, "f2"), alias(Follow, "f3")
    q = select(Follow).join(f2, on=cols(f2).id == c.id).join(f3, on=cols(f3).id == c.id)
    assert q.compile().sql.count(" AS ") == 2
    with pytest.raises(KorbaseError, match="already"):
        select(Follow).join(f2, on=cols(f2).id == c.id).join(alias(Follow, "f2"), on=c.id == c.id)


def test_alias_column_of_unjoined_table_refused() -> None:
    f2, f3 = alias(Follow, "f2"), alias(Follow, "f3")
    q = select(Follow).join(f2, on=cols(f2).id == c.id).where(cols(f3).id == 1)
    with pytest.raises(KorbaseError, match="not in the query"):
        q.compile()


def test_alias_join_needs_on() -> None:
    with pytest.raises(KorbaseError, match="on="):
        select(Follow).join(alias(Follow, "f2"))


def test_mutual_follows(backend_dsn: str) -> None:
    async def main() -> None:
        async with await Database.connect(backend_dsn) as db:
            async with db._pool.acquire() as conn:
                await conn.execute_script(SETUP)
            for link in LINKS:
                await db.run(insert(Follow).values(id=link.id, user_id=link.user_id, follows_id=link.follows_id))
            rows = await db.run(friends_query())
            assert rows == [(LINKS[0], LINKS[1])]

    asyncio.run(main())
