"""The real queries of a social app (spoticrack), written with korbase and run on both backends."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Optional

from korbase import (
    PK,
    Database,
    alias,
    case,
    coalesce,
    cols,
    count,
    delete,
    insert,
    lower,
    param,
    select,
    table,
    update,
)
from korbase._expr import exists


def day(n: int) -> datetime:
    """Return a UTC datetime, `n` days into January 2026."""
    return datetime(2026, 1, n, tzinfo=timezone.utc)


@table("spq_accounts")
@dataclass
class Account:
    """A user account."""

    id: Annotated[int, PK()]
    username: str
    created: datetime
    followers: int = 0
    tier: str = ""


@table("spq_follows")
@dataclass
class Follow:
    """A follow link."""

    user_id: Annotated[int, PK()]
    follows_id: Annotated[int, PK()]


@table("spq_notifications")
@dataclass
class Notification:
    """A notification."""

    id: Annotated[int, PK()]
    user_id: int
    kind: str
    created: datetime


@table("spq_blocks")
@dataclass
class Block:
    """A block."""

    user_id: Annotated[int, PK()]
    blocked_id: Annotated[int, PK()]


@table("spq_invites")
@dataclass
class Invite:
    """An invitation."""

    id: Annotated[int, PK()]
    inviter_id: int
    used_by: Optional[int] = None
    used_at: Optional[datetime] = None


a = cols(Account)
c = cols(Follow)
n = cols(Notification)
b = cols(Block)
i = cols(Invite)

SETUP = """
DROP TABLE IF EXISTS spq_invites;
DROP TABLE IF EXISTS spq_blocks;
DROP TABLE IF EXISTS spq_notifications;
DROP TABLE IF EXISTS spq_follows;
DROP TABLE IF EXISTS spq_accounts;
CREATE TABLE spq_accounts (id int PRIMARY KEY, username text NOT NULL, created timestamptz NOT NULL,
    followers int NOT NULL DEFAULT 0, tier text NOT NULL DEFAULT '');
CREATE TABLE spq_follows (user_id int NOT NULL, follows_id int NOT NULL, PRIMARY KEY (user_id, follows_id));
CREATE TABLE spq_notifications (id int PRIMARY KEY, user_id int NOT NULL, kind text NOT NULL,
    created timestamptz NOT NULL);
CREATE TABLE spq_blocks (user_id int NOT NULL, blocked_id int NOT NULL, PRIMARY KEY (user_id, blocked_id));
CREATE TABLE spq_invites (id int PRIMARY KEY, inviter_id int NOT NULL, used_by int, used_at timestamptz);
"""
ACCOUNTS = [
    (1, "ann"),
    (2, "Bob"),
    (3, "cy"),
    (4, "bobby_x"),
    (5, "BOBo"),
    (6, "bo_x"),
]
# 1<->2 and 1<->3 are mutual; 4 and 5 follow ann without being followed back.
FOLLOWS = [(1, 2), (2, 1), (3, 1), (1, 3), (4, 1), (5, 1)]


def run_db(dsn: str, body) -> None:
    """Create the tables, load accounts and follows, and await `body(db)`."""

    async def main() -> None:
        async with await Database.connect(dsn) as db:
            async with db._pool.acquire() as conn:
                await conn.execute_script(SETUP)
            for ident, name in ACCOUNTS:
                await db.run(insert(Account).values(id=ident, username=name, created=day(ident)))
            for user_id, follows_id in FOLLOWS:
                await db.run(insert(Follow).values(user_id=user_id, follows_id=follows_id))
            await body(db)

    asyncio.run(main())


def friends_of(account) -> object:
    """Return the query listing the mutual follows of `account` (a param name)."""
    f2 = alias(Follow, "f2")
    on = (cols(f2).user_id == c.follows_id) & (cols(f2).follows_id == c.user_id)
    return select(Follow).join(f2, on=on).columns(c.follows_id).where(c.user_id == param(account))


def test_mutual_follows(backend_dsn: str) -> None:
    async def body(db) -> None:
        assert sorted(await db.run(friends_of("me"), me=1)) == [(2,), (3,)]
        assert await db.run(friends_of("me"), me=2) == [(1,)]
        assert await db.run(friends_of("me"), me=4) == []
        assert await db.run(friends_of("me"), me=5) == []

    run_db(backend_dsn, body)


def test_counts_as_correlated_scalars(backend_dsn: str) -> None:
    f2 = alias(Follow, "f2")
    followers = select(Follow).columns(count()).where(c.follows_id == a.id).scalar()
    following = select(Follow).columns(count()).where(c.user_id == a.id).scalar()
    on = (cols(f2).user_id == c.follows_id) & (cols(f2).follows_id == c.user_id)
    friends = select(Follow).join(f2, on=on).columns(count()).where(c.user_id == a.id).scalar()
    q = select(Account).columns(a.id, followers, following, friends).order_by(a.id.asc())

    async def body(db) -> None:
        rows = await db.run(q)
        assert rows == [(1, 4, 2, 2), (2, 1, 1, 1), (3, 1, 1, 1), (4, 0, 1, 0), (5, 0, 1, 0), (6, 0, 0, 0)]
        popular = select(Account).columns(a.username).where(followers >= 2)
        assert await db.run(popular) == [("ann",)]

    run_db(backend_dsn, body)


def test_keep_newest_n_notifications(backend_dsn: str) -> None:
    keep = 3
    newest = select(Notification).columns(n.id).where(n.user_id == param("x")).order_by(n.id.desc()).limit(keep)
    prune = delete(Notification).where(n.user_id == param("x"), ~n.id.in_(newest))

    async def body(db) -> None:
        for ident in range(1, 8):
            await db.run(insert(Notification).values(id=ident, user_id=1, kind="like", created=day(ident)))
        for ident in range(8, 11):
            await db.run(insert(Notification).values(id=ident, user_id=2, kind="follow", created=day(ident)))
        await db.run(prune, x=1)
        rows = await db.run(select(Notification).columns(n.id, n.user_id).order_by(n.id.asc()))
        assert rows == [(5, 1), (6, 1), (7, 1), (8, 2), (9, 2), (10, 2)]
        await db.run(prune, x=1)  # idempotent: exactly N remain
        assert len(await db.run(select(Notification).where(n.user_id == 1))) == keep
        await db.run(prune, x=3)  # a user without notifications
        assert len(await db.run(select(Notification))) == 6

    run_db(backend_dsn, body)


def search(blocked_by_me: bool = True):
    """Return the search query: names matching `q`, hiding blocks in both directions."""
    mine = select(Block).where(b.user_id == param("me"), b.blocked_id == a.id)
    theirs = select(Block).where(b.user_id == a.id, b.blocked_id == param("me"))
    return (
        select(Account)
        .columns(a.username)
        .where(
            lower(a.username).like(lower(param("q")), escape="\\"), a.id != param("me"), ~exists(mine), ~exists(theirs)
        )
        .order_by(lower(a.username).asc())
    )


def test_search_excluding_blocks(backend_dsn: str) -> None:
    async def body(db) -> None:
        q = search()
        assert await db.run(q, q="bob%", me=1) == [("Bob",), ("bobby_x",), ("BOBo",)]
        assert sorted(await db.run(q, q="bo%", me=1)) == sorted([("Bob",), ("bo_x",), ("BOBo",), ("bobby_x",)])
        await db.run(insert(Block).values(user_id=1, blocked_id=4))  # I blocked bobby_x
        await db.run(insert(Block).values(user_id=5, blocked_id=1))  # BOBo blocked me
        assert await db.run(q, q="bob%", me=1) == [("Bob",)]
        # Seen from the blocked side, the block hides the blocker too.
        assert await db.run(q, q="%ob%", me=4) == [("Bob",), ("BOBo",)]
        assert await db.run(q, q="a%", me=4) == []
        assert await db.run(q, q="a%", me=3) == [("ann",)]
        # The search is case-insensitive, and the escape makes `_` literal.
        assert await db.run(q, q="BO\\_%", me=1) == [("bo_x",)]
        assert await db.run(q, q="nobody%", me=1) == []

    run_db(backend_dsn, body)


def test_update_with_coalesce_scalar_and_case(backend_dsn: str) -> None:
    followers = select(Follow).columns(count()).where(c.follows_id == a.id).scalar()
    last_note = select(Notification).columns(n.id.max()).where(n.user_id == a.id).scalar()

    async def body(db) -> None:
        await db.run(update(Account).set(followers=coalesce(followers, 0)).all_rows())
        rows = await db.run(select(Account).columns(a.id, a.followers).order_by(a.id.asc()))
        assert rows == [(1, 4), (2, 1), (3, 1), (4, 0), (5, 0), (6, 0)]
        # A subquery that gives NULL (no notifications) falls back to the default.
        await db.run(update(Account).set(followers=coalesce(last_note, 0)).all_rows())
        assert await db.run(select(Account).columns(a.followers).where(a.id == 1)) == [(0,)]
        await db.run(insert(Notification).values(id=9, user_id=2, kind="like", created=day(9)))
        await db.run(update(Account).set(followers=coalesce(last_note, -1)).all_rows())
        rows = await db.run(select(Account).columns(a.followers).order_by(a.id.asc()))
        assert rows == [(-1,), (9,), (-1,), (-1,), (-1,), (-1,)]
        # CASE inside set(), tiered on the follower count taken from a subquery.
        tier = case((followers >= 3, "star"), (followers >= 1, "member"), else_="new")
        await db.run(update(Account).set(tier=tier).all_rows())
        rows = await db.run(select(Account).columns(a.id, a.tier).order_by(a.id.asc()))
        assert rows == [(1, "star"), (2, "member"), (3, "member"), (4, "new"), (5, "new"), (6, "new")]

    run_db(backend_dsn, body)


def test_last_invitation_used(backend_dsn: str) -> None:
    last = (
        select(Invite)
        .columns(i.used_at)
        .where(i.inviter_id == a.id, i.used_by.is_not_null())
        .order_by(i.used_at.desc())
        .limit(1)
        .scalar()
    )

    async def body(db) -> None:
        invites = [
            (1, 1, 2, day(10)),
            (2, 1, 3, day(20)),
            (3, 1, None, None),  # unused
            (4, 2, 4, day(15)),
            (5, 3, None, None),
        ]
        for ident, inviter, used_by, used_at in invites:
            await db.run(insert(Invite).values(id=ident, inviter_id=inviter, used_by=used_by, used_at=used_at))
        rows = await db.run(select(Account).columns(a.id, last).where(a.id <= 4).order_by(a.id.asc()))
        assert rows == [(1, day(20)), (2, day(15)), (3, None), (4, None)]
        newest = await db.run(select(Account).columns(a.username).where(last > day(16)))
        assert newest == [("ann",)]

    run_db(backend_dsn, body)


def test_delete_where_exists(backend_dsn: str) -> None:
    blocked = exists(select(Block).where(b.user_id == c.user_id, b.blocked_id == c.follows_id))
    blocked_back = exists(select(Block).where(b.user_id == c.follows_id, b.blocked_id == c.user_id))
    orphan = ~exists(select(Account).where(a.id == n.user_id))

    async def body(db) -> None:
        await db.run(insert(Block).values(user_id=1, blocked_id=2))
        await db.run(insert(Block).values(user_id=3, blocked_id=1))
        await db.run(delete(Follow).where(blocked | blocked_back))
        rows = await db.run(select(Follow).columns(c.user_id, c.follows_id))
        assert sorted(rows) == [(4, 1), (5, 1)]
        # Nothing matches any more: a second run deletes nothing.
        await db.run(delete(Follow).where(blocked | blocked_back))
        assert len(await db.run(select(Follow))) == 2
        # NOT EXISTS: drop the notifications of accounts that do not exist.
        for ident, user_id in [(1, 1), (2, 99), (3, 2), (4, 98)]:
            await db.run(insert(Notification).values(id=ident, user_id=user_id, kind="x", created=day(1)))
        await db.run(delete(Notification).where(orphan))
        rows = await db.run(select(Notification).columns(n.id).order_by(n.id.asc()))
        assert rows == [(1,), (3,)]

    run_db(backend_dsn, body)
