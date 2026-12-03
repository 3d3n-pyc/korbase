"""Expression indexes: lower() and upper() of one column."""

from __future__ import annotations

import asyncio
import pathlib
from dataclasses import dataclass
from typing import Annotated

import pytest

from korbase._ddl import create_all, create_all_sql
from korbase._dialect import PG, SQLITE
from korbase._ident import KorbaseError
from korbase._meta import PK, Index, split_index_entry, table, table_meta


@table("xi_users", indexes=(Index("lower(username)", unique=True), Index("org_id", "UPPER( email )")))
@dataclass
class XiUser:
    """A table with expression indexes."""

    id: Annotated[int, PK()]
    org_id: int
    username: str
    email: str


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("name", "name"),
        ("lower(name)", "lower(name)"),
        ("LOWER( name )", "lower(name)"),
        ("Upper(name)", "upper(name)"),
    ],
)
def test_accepted(entry: str, expected: str) -> None:
    """Valid entries are normalized."""
    assert Index(entry).columns == (expected,)


@pytest.mark.parametrize(
    "entry",
    [
        "trim(name)",
        "lower(upper(name))",
        "lower(a, b)",
        "lower(a)||'x'",
        "lower('a')",
        'lower("a")',
        "lower(a);",
        "a;b",
        "lower()",
        "lower(a+b)",
    ],
)
def test_rejected(entry: str) -> None:
    """Anything else is refused, naming the entry."""
    with pytest.raises(KorbaseError, match="invalid Index entry"):
        Index(entry)


def test_split() -> None:
    """The helper splits function and column."""
    assert split_index_entry("lower(a)") == ("lower", "a")
    assert split_index_entry("a") == (None, "a")


def test_unknown_column() -> None:
    """The column inside the function must exist."""

    @dataclass
    class Bad:
        """Bad table."""

        id: Annotated[int, PK()]

    with pytest.raises(KorbaseError, match="unknown column"):
        table("xi_bad", indexes=(Index("lower(nope)"),))(Bad)


@pytest.mark.parametrize("dialect", [PG, SQLITE])
def test_ddl(dialect) -> None:  # noqa: ANN001
    """Expression entries render with a quoted column on both dialects."""
    sql = create_all_sql([XiUser], dialect)
    assert 'CREATE UNIQUE INDEX "xi_users_lower_username_idx" ON "xi_users" (lower("username"))' in sql
    assert 'CREATE INDEX "xi_users_org_id_upper_email_idx" ON "xi_users" ("org_id", upper("email"))' in sql


def test_plain_name_unchanged() -> None:
    """Plain-column index names keep their old form."""

    @table("xi_plain", indexes=(Index("a", "b"),))
    @dataclass
    class Plain:
        """Plain."""

        id: Annotated[int, PK()]
        a: int
        b: int

    assert 'CREATE INDEX "xi_plain_a_b_idx"' in create_all_sql([Plain], PG)[1]
    assert table_meta(Plain).indexes[0].columns == ("a", "b")


def test_sqlite_case_insensitive_unique(tmp_path: pathlib.Path) -> None:
    """A real SQLite index refuses names that differ only by case."""
    from korbase._sqlite import SqliteBackend

    async def main() -> bool:
        pool = await SqliteBackend().connect(f"sqlite:///{tmp_path / 'x.db'}")
        try:
            async with pool.acquire() as conn:
                await create_all(conn, [XiUser], dialect=SQLITE)
                ins = "INSERT INTO xi_users (id, org_id, username, email) VALUES (?, 1, ?, 'e')"
                await conn.execute(ins, [1, "Bob"])
                try:
                    await conn.execute(ins, [2, "bob"])
                except Exception:
                    return True
                return False
        finally:
            await pool.close()

    assert asyncio.run(main())
