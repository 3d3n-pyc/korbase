"""Row locks: `for_update()` compiled on both dialects, errors, and real locks."""

from __future__ import annotations

import asyncio
from typing import Annotated

import msgspec
import pytest

from korbase import PK, Database, DatabaseBusy, KorbaseError, select, table
from korbase._dialect import PG, SQLITE
from korbase._expr import cols, count


@table("rl_jobs")
class Job(msgspec.Struct):
    id: Annotated[int, PK()]
    name: str


j = cols(Job)


def test_compiled_postgres() -> None:
    assert select(Job).for_update().compile(PG).sql.endswith(" FOR UPDATE")
    assert select(Job).for_update(skip_locked=True).compile(PG).sql.endswith(" FOR UPDATE SKIP LOCKED")
    assert select(Job).for_update(nowait=True).compile(PG).sql.endswith(" FOR UPDATE NOWAIT")
    sql = select(Job).limit(1).offset(2).for_update().compile(PG).sql
    assert sql.endswith("LIMIT $1 OFFSET $2 FOR UPDATE")
    assert " FOR UPDATE" not in select(Job).compile(PG).sql


def test_order_in_postgres() -> None:
    sql = select(Job).order_by(j.id.asc()).limit(1).for_update(skip_locked=True).compile(PG).sql
    assert sql.index("ORDER BY") < sql.index("LIMIT") < sql.index("FOR UPDATE")


def test_dropped_on_sqlite() -> None:
    plain = select(Job).limit(1).compile(SQLITE).sql
    assert select(Job).limit(1).for_update(skip_locked=True).compile(SQLITE).sql == plain


def test_columns_keep_the_clause() -> None:
    sql = select(Job).columns(j.id, j.name).for_update().compile(PG).sql
    assert sql.endswith(" FOR UPDATE")


def test_errors_on_both_dialects() -> None:
    with pytest.raises(KorbaseError):
        select(Job).for_update(skip_locked=True, nowait=True)
    for dialect in (PG, SQLITE):
        with pytest.raises(KorbaseError):
            select(Job).distinct().for_update().compile(dialect)
        with pytest.raises(KorbaseError):
            select(Job).columns(count()).for_update().compile(dialect)
        with pytest.raises(KorbaseError):
            select(Job).columns(j.id).group_by(j.id).for_update().compile(dialect)


def _run(dsn: str, body) -> None:  # type: ignore[no-untyped-def]
    async def main() -> None:
        async with await Database.connect(dsn) as db:
            await db.execute("DROP TABLE IF EXISTS rl_jobs")
            await db.execute("CREATE TABLE rl_jobs (id int PRIMARY KEY, name text NOT NULL)")
            await db.execute("INSERT INTO rl_jobs VALUES (1, 'a'), (2, 'b'), (3, 'c')")
            try:
                await body(db)
            finally:
                await db.execute("DROP TABLE IF EXISTS rl_jobs")

    asyncio.run(main())


def test_skip_locked_and_nowait_postgres(dsn: str) -> None:
    async def body(db: Database) -> None:
        async with db.transaction() as a:
            assert [r.id for r in await a.run(select(Job).where(j.id == 1).for_update())] == [1]
            async with db.transaction() as b:
                rows = await b.run(select(Job).order_by(j.id.asc()).for_update(skip_locked=True))
                assert [r.id for r in rows] == [2, 3]
            with pytest.raises(DatabaseBusy):
                async with db.transaction() as b:
                    await b.run(select(Job).where(j.id == 1).for_update(nowait=True))

    _run(dsn, body)


def test_for_update_runs_on_sqlite(tmp_path) -> None:  # type: ignore[no-untyped-def]
    async def body(db: Database) -> None:
        async with db.transaction() as tx:
            rows = await tx.run(select(Job).order_by(j.id.asc()).for_update(skip_locked=True))
            assert [r.id for r in rows] == [1, 2, 3]

    _run(f"sqlite:///{tmp_path / 'rl.db'}", body)
