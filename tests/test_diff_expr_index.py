"""Tests for expression indexes in the diff, the SQLite rebuild and a full migrate round trip."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from korbase import Database
from korbase._dialect import PG, SQLITE, Dialect
from korbase._diff import diff, render
from korbase._inspect_sqlite import LiteTable
from korbase._schema import Column, Index, Snapshot, Table
from korbase.migrate import apply, collect_models, make

ID = Column("id", "INTEGER", False, None, True)
TXT = Column("username", "TEXT", False, None, False)
LOWER = Index("t_lower", ("lower(username)",), True)


def _tbl(*indexes: Index, unmanaged: tuple[str, ...] = ()) -> Table:
    """Return table `t` with the given indexes."""
    t = Table("t", (ID, TXT), ("id",), "t_pkey", indexes=indexes)
    if unmanaged:
        return LiteTable(**{**t.__dict__, "unmanaged_indexes": unmanaged})
    return t


def _sql(cur: Table, des: Table, dialect: Dialect) -> str:
    """Render the migration between two versions of `t`."""
    return render(diff(Snapshot({"t": cur}), Snapshot({"t": des}), dialect), dialect)


@pytest.mark.parametrize("dialect", [PG, SQLITE], ids=["pg", "sqlite"])
def test_add_drop_change_unchanged(dialect: Dialect) -> None:
    add = _sql(_tbl(), _tbl(LOWER), dialect)
    assert 'CREATE UNIQUE INDEX "t_lower" ON "t" (lower("username"))' in add
    assert 'DROP INDEX "t_lower"' in _sql(_tbl(LOWER), _tbl(), dialect)
    assert _sql(_tbl(LOWER), _tbl(LOWER), dialect).strip() in ("", "-- korbase:no-transaction")
    flag = _sql(_tbl(LOWER), _tbl(Index("t_lower", ("lower(username)",), False)), dialect)
    assert 'DROP INDEX "t_lower"' in flag and 'CREATE INDEX "t_lower" ON "t" (lower("username"))' in flag
    entry = _sql(_tbl(LOWER), _tbl(Index("t_lower", ("upper(username)",), True)), dialect)
    assert 'DROP INDEX "t_lower"' in entry and 'upper("username")' in entry


def test_sqlite_rebuild_recreates_expression_index() -> None:
    other = Column("note", "TEXT", True, None, False)
    des = Table("t", (ID, TXT, other), ("id",), "t_pkey", indexes=(Index("t_mix", ("note", "lower(username)"), False),))
    cur = Table("t", (ID, Column("username", "TEXT", True, None, False)), ("id",), "t_pkey")
    out = _sql(cur, des, SQLITE)
    assert 'CREATE INDEX "t_mix" ON "t" ("note", lower("username"))' in out


def test_sqlite_rebuild_reviews_unmanaged_index() -> None:
    cur = _tbl(unmanaged=("raw_sum",))
    des = Table("t", (ID, Column("username", "TEXT", True, None, False)), ("id",), "t_pkey")
    out = _sql(cur, des, SQLITE)
    assert 'korbase:review unmanaged index "raw_sum" on "t" is dropped by this rebuild' in out


MODELS = """
from typing import Annotated
import msgspec
from korbase import PK, Index, table

@table("xd_user", indexes=(Index("lower(username)", unique=True), Index("org", "upper(email)")))
class XdUser(msgspec.Struct):
    id: Annotated[int, PK()]
    org: int
    username: str
    email: str
"""


def test_round_trip(backend_dsn: str, tmp_path: Path) -> None:
    """Models to migration to database to inspection: a second make finds nothing to do."""
    (tmp_path / "xd_models.py").write_text(MODELS)
    sys.path.insert(0, str(tmp_path))
    models = collect_models("xd_models")

    async def main() -> None:
        async with await Database.connect(backend_dsn) as db:
            await db.execute('DROP TABLE IF EXISTS "xd_user"')
            try:
                d = tmp_path / "mig"
                first = await make(db, models, d, "init")
                assert first is not None and 'lower("username")' in first.read_text()
                await apply(db, d)
                assert await make(db, models, d, "again") is None
            finally:
                await db.execute('DROP TABLE IF EXISTS "xd_user"')

    asyncio.run(main())
