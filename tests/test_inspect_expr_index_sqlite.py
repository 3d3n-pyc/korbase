"""Tests for expression indexes read back by the SQLite inspector."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from korbase._inspect_sqlite import inspect_sqlite
from korbase._schema import Index
from korbase._sqlite import SqliteBackend


def _inspect(path: Path, *statements: str):
    """Create the statements in a fresh database and return the inspected table `t`."""
    with sqlite3.connect(path) as db:
        for sql in statements:
            db.execute(sql)

    async def go():
        pool = await SqliteBackend().connect(f"sqlite:///{path}")
        try:
            async with pool.acquire() as conn:
                return await inspect_sqlite(conn)
        finally:
            await pool.close()

    return asyncio.run(go()).tables["t"]


_T = "CREATE TABLE t (id INTEGER PRIMARY KEY, username TEXT, a INTEGER, b INTEGER)"


def test_unique_lower_round_trip(tmp_path: Path) -> None:
    t = _inspect(tmp_path / "a.db", _T, 'CREATE UNIQUE INDEX idx_t_username ON "t" (lower("username"))')
    assert t.indexes == (Index("idx_t_username", ("lower(username)",), True),)


def test_spacing_and_case_normalised(tmp_path: Path) -> None:
    t = _inspect(tmp_path / "b.db", _T, "CREATE INDEX i ON t (a, UPPER( username ) )")
    assert t.indexes == (Index("i", ("a", "upper(username)"), False),)


def test_spoticrack_shape(tmp_path: Path) -> None:
    t = _inspect(tmp_path / "c.db", _T, "CREATE UNIQUE INDEX idx_accounts_username ON t (lower(username))")
    assert t.indexes[0].columns == ("lower(username)",) and t.indexes[0].unique


def test_other_expression_is_unmanaged(tmp_path: Path) -> None:
    t = _inspect(tmp_path / "d.db", _T, "CREATE INDEX raw ON t(a + b)", "CREATE INDEX ok ON t(a)")
    assert [i.name for i in t.indexes] == ["ok"]
    assert t.unmanaged_indexes == ("raw",)
