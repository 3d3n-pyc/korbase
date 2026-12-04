"""CTEs shaped like a model: compiled SQL and params on both dialects, and rows on both backends."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated, Optional

import pytest

from korbase import PK, Database, KorbaseError, cols, insert, param, select, table
from korbase._cte import cte, recursive
from korbase._dialect import PG, SQLITE


@table("cte_invite")
@dataclass
class Invite:
    """An invitation: who invited whom, and how deep in the tree."""

    id: Annotated[int, PK()]
    inviter_id: Optional[int]
    level: int


@table("cte_account")
@dataclass
class Account:
    """An account made from an invitation."""

    id: Annotated[int, PK()]
    invite_id: int


c = cols(Invite)
SETUP = """
DROP TABLE IF EXISTS cte_account;
DROP TABLE IF EXISTS cte_invite;
CREATE TABLE cte_invite (id int PRIMARY KEY, inviter_id int, level int NOT NULL);
CREATE TABLE cte_account (id int PRIMARY KEY, invite_id int NOT NULL);
"""
A, B, C, D = 1, 2, 3, 4
INVITES = [Invite(A, None, 0), Invite(B, A, 1), Invite(C, A, 1), Invite(D, B, 2)]


def make_tree(max_level: Optional[int] = None):
    """Return the invitation tree below `param("root")`, optionally stopping at `max_level`."""

    def step(t):
        q = select(Invite).join(t, on=c.inviter_id == cols(t).id)
        return q if max_level is None else q.where(c.level <= max_level)

    return recursive(Invite, "tree", base=select(Invite).where(c.id == param("root")), step=step)


@pytest.mark.parametrize("dialect", [PG, SQLITE])
def test_recursive_sql_and_params(dialect) -> None:
    done = select(make_tree()).where(cols(make_tree()).level > param("lo")).compile(dialect)
    assert done.sql.startswith('WITH RECURSIVE "tree" AS (SELECT "cte_invite"."id", ')
    assert ' WHERE "cte_invite"."id" = ' in done.sql
    assert (
        ' UNION ALL SELECT "cte_invite"."id", "cte_invite"."inviter_id", "cte_invite"."level" FROM "cte_invite" '
        in done.sql
    )
    assert 'JOIN "tree" ON "cte_invite"."inviter_id" = "tree"."id"' in done.sql
    assert done.sql.endswith(
        ') SELECT "tree"."id", "tree"."inviter_id", "tree"."level" FROM "tree" WHERE "tree"."level" > '
        + dialect.placeholder(2)
    )
    assert [s.name for s in done.slots] == ["root", "lo"]  # type: ignore[union-attr]


def test_params_in_text_order_across_parts() -> None:
    tree = recursive(
        Invite,
        "tree",
        base=select(Invite).where(c.id == param("a")),
        step=lambda t: select(Invite).join(t, on=c.inviter_id == cols(t).id).where(c.level < param("b")),
    )
    done = select(tree).where(cols(tree).id != param("c")).compile()
    assert [s.name for s in done.slots] == ["a", "b", "c"]  # type: ignore[union-attr]
    assert "$1" in done.sql and "$2" in done.sql and done.sql.rindex("$3") > done.sql.index("$2")


def test_plain_cte_sql() -> None:
    old = cte(Invite, "old", select(Invite).where(c.level > 1))
    sql = select(old).compile().sql
    assert sql.startswith('WITH "old" AS (SELECT ')
    assert sql.endswith('FROM "old"')


def test_in_subquery_and_join_sql() -> None:
    tree = make_tree()
    inner = select(tree).columns(cols(tree).id)
    sql = select(Account).where(cols(Account).invite_id.in_(inner)).compile().sql
    assert 'IN (WITH RECURSIVE "tree" AS (' in sql
    sql = select(Account).join(tree, on=cols(Account).invite_id == cols(tree).id).compile().sql
    assert sql.startswith('WITH RECURSIVE "tree" AS (')
    assert 'FROM "cte_account" JOIN "tree" ON "cte_account"."invite_id" = "tree"."id"' in sql


def test_no_cte_no_with() -> None:
    assert not select(Invite).compile().sql.startswith("WITH")


def test_refusals() -> None:
    base = select(Invite).where(c.id == 1)
    with pytest.raises(KorbaseError, match="reference the CTE"):
        recursive(Invite, "t", base=base, step=lambda t: select(Invite))
    with pytest.raises(KorbaseError, match="not columns"):
        recursive(Invite, "t", base=base.columns(c.id), step=lambda t: select(Invite).join(t, on=c.id == cols(t).id))
    with pytest.raises(KorbaseError, match="not columns"):
        recursive(Invite, "t", base=base, step=lambda t: select(Invite).join(t, on=c.id == cols(t).id).columns(c.id))
    with pytest.raises(KorbaseError, match="order_by"):
        recursive(Invite, "t", base=base.order_by(c.id), step=lambda t: select(Invite).join(t, on=c.id == cols(t).id))
    with pytest.raises(KorbaseError, match="must select Invite"):
        cte(Invite, "t", select(Account))  # type: ignore[arg-type]
    with pytest.raises(KorbaseError, match="invalid table alias"):
        cte(Invite, "bad name", base)


def test_select_of_plain_alias_refused() -> None:
    from korbase import alias

    with pytest.raises(KorbaseError, match="CTE"):
        select(alias(Invite, "i2"))  # type: ignore[call-overload]


async def load(db: Database) -> None:
    """Create the tables and insert the invitations and one account per invite."""
    async with db._pool.acquire() as conn:
        await conn.execute_script(SETUP)
    for i in INVITES:
        await db.run(insert(Invite).values(id=i.id, inviter_id=i.inviter_id, level=i.level))
        await db.run(insert(Account).values(id=i.id * 10, invite_id=i.id))


def test_tree_rows(backend_dsn: str) -> None:
    async def main() -> None:
        async with await Database.connect(backend_dsn) as db:
            await load(db)
            tree = make_tree()
            q = select(tree).order_by(cols(tree).id)
            assert await db.run(q, root=A) == INVITES
            assert await db.run(q, root=B) == [INVITES[1], INVITES[3]]
            assert (
                await db.run(select(tree).where(cols(tree).level == 1).order_by(cols(tree).id), root=A) == INVITES[1:3]
            )

    asyncio.run(main())


def test_depth_guard(backend_dsn: str) -> None:
    async def main() -> None:
        async with await Database.connect(backend_dsn) as db:
            await load(db)
            tree = make_tree(max_level=1)
            assert await db.run(select(tree).order_by(cols(tree).id), root=A) == INVITES[:3]

    asyncio.run(main())


def test_join_and_in(backend_dsn: str) -> None:
    async def main() -> None:
        async with await Database.connect(backend_dsn) as db:
            await load(db)
            tree = make_tree()
            joined = select(Account).join(tree, on=cols(Account).invite_id == cols(tree).id).order_by(cols(Account).id)
            rows = await db.run(joined, root=B)
            assert rows == [(Account(20, B), INVITES[1]), (Account(40, D), INVITES[3])]
            inside = select(Account).where(cols(Account).invite_id.in_(select(tree).columns(cols(tree).id)))
            assert [a.id for a in await db.run(inside.order_by(cols(Account).id), root=B)] == [20, 40]
            old = cte(Invite, "old", select(Invite).where(c.level >= 1))
            assert [i.id for i in await db.run(select(old).order_by(cols(old).id))] == [B, C, D]

    asyncio.run(main())
