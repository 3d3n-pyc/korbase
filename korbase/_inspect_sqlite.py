"""Read a live SQLite schema into a `Snapshot`."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from korbase._backend import Conn
from korbase._schema import Column, ForeignKey, Index, Snapshot, Table, normalize_where

__all__ = ["inspect_sqlite"]

_IDENT = r'"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|\w+'
_NAMED = re.compile(
    rf"CONSTRAINT\s+({_IDENT})\s+(PRIMARY\s+KEY|UNIQUE|FOREIGN\s+KEY)\s*\(([^)]*)\)",
    re.IGNORECASE,
)
_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FUNC = re.compile(rf"(lower|upper)\(\s*({_IDENT})\s*\)", re.IGNORECASE)
_TABLES = (
    "SELECT name, sql FROM sqlite_schema WHERE type = 'table' "
    "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' AND name <> 'korbase_migrations' ORDER BY name"
)


@dataclass(frozen=True)
class LiteTable(Table):
    """A SQLite table that also records what a rebuild would drop: its triggers and any CHECK."""

    triggers: tuple[str, ...] = ()
    unmanaged_indexes: tuple[str, ...] = ()
    has_check: bool = False


def _quote(name: str) -> str:
    """Quote an identifier read from `sqlite_schema`, doubling any quote character."""
    return '"' + name.replace('"', '""') + '"'


async def _triggers(conn: Conn, table: str) -> tuple[str, ...]:
    """Return the names of the triggers defined on one table."""
    rows = await conn.fetch("SELECT name FROM sqlite_schema WHERE type = 'trigger' AND tbl_name = ?", [table], tuple)
    return tuple(sorted(r[0] for r in rows))


def _has_check(sql: str | None) -> bool:
    """Return true when the stored `CREATE TABLE` text holds a `CHECK` token (a simple test, may over-report)."""
    return re.search(r"\bCHECK\b", sql or "", re.IGNORECASE) is not None


async def _pragma(conn: Conn, name: str, table: str) -> list[Any]:
    """Run `PRAGMA name(table)`; `table` comes from `sqlite_schema`, never from a caller."""
    return await conn.fetch(f"PRAGMA {name}({_quote(table)})", [], tuple)


def _unquote(ident: str) -> str:
    """Strip the quotes of one SQL identifier."""
    ident = ident.strip()
    if ident[:1] == '"':
        return ident[1:-1].replace('""', '"')
    if ident[:1] in ("`", "["):
        return ident[1:-1]
    return ident


def _named_constraints(sql: str | None) -> dict[tuple[str, tuple[str, ...]], str]:
    """Map `(kind, columns)` to the name given in `CONSTRAINT name ...` clauses."""
    out: dict[tuple[str, tuple[str, ...]], str] = {}
    for m in _NAMED.finditer(sql or ""):
        kind = m.group(2).split()[0].upper()
        cols = tuple(_unquote(c) for c in m.group(3).split(","))
        out[(kind, cols)] = _unquote(m.group(1))
    return out


def _columns(rows: list[Any]) -> tuple[list[Column], tuple[str, ...]]:
    """Build the columns and the primary key from `table_xinfo` rows."""
    visible = [r for r in rows if r[6] == 0]
    pk = tuple(r[1] for r in sorted((r for r in visible if r[5]), key=lambda r: r[5]))
    cols = []
    for r in visible:
        ident = len(pk) == 1 and r[5] == 1 and " ".join(r[2].upper().split()) == "INTEGER"
        cols.append(Column(r[1], " ".join(r[2].upper().split()), not (r[3] or r[5]), r[4], ident))
    return cols, pk


async def _index_columns(conn: Conn, index: str) -> tuple[str | None, ...]:
    """Return the column names of one index, in order (`None` for an expression)."""
    rows = await conn.fetch(f"PRAGMA index_info({_quote(index)})", [], tuple)
    return tuple(r[2] for r in sorted(rows, key=lambda r: r[0]))


def _predicate(sql: str) -> str:
    """Return the text after the top-level `WHERE` of a `CREATE INDEX` statement."""
    depth = 0
    for m in re.finditer(r"[()]|\s+WHERE\s+", sql, re.IGNORECASE):
        if m.group() in "()":
            depth += 1 if m.group() == "(" else -1
        elif depth == 0:
            return normalize_where(sql[m.end() :])
    return ""


async def _where(conn: Conn, index: str) -> str | None:
    """Return the normalised predicate of a partial index, or None."""
    rows = await conn.fetch("SELECT sql FROM sqlite_schema WHERE type = 'index' AND name = ?", [index], tuple)
    return (_predicate(rows[0][0]) or None) if rows and rows[0][0] else None


def _split_keys(sql: str) -> list[str]:
    """Split the column list of a `CREATE INDEX` statement at its top-level commas."""
    m = re.search(rf"\bON\s+(?:{_IDENT})\s*\(", sql, re.IGNORECASE)
    if m is None:
        return []
    parts, depth, start, quote = [], 1, m.end(), ""
    for i in range(m.end(), len(sql)):
        ch = sql[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'`[":
            quote = "]" if ch == "[" else ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return [*parts, sql[start:i]]
        elif ch == "," and depth == 1:
            parts.append(sql[start:i])
            start = i + 1
    return []


def _expression(text: str) -> str | None:
    """Return `lower(col)` or `upper(col)` for a simple expression key, else None."""
    m = _FUNC.fullmatch(text.strip())
    col = _unquote(m.group(2)) if m else ""
    return f"{m.group(1).lower()}({col})" if m and _PLAIN.fullmatch(col) else None


async def _entries(conn: Conn, index: str) -> list[str] | None:
    """Return the normalised entries of an index, or None when it has an expression korbase cannot write."""
    cols = await _index_columns(conn, index)
    if None not in cols:
        return list(cols)  # type: ignore[arg-type]
    rows = await conn.fetch("SELECT sql FROM sqlite_schema WHERE type = 'index' AND name = ?", [index], tuple)
    parts = _split_keys(rows[0][0]) if rows and rows[0][0] else []
    if len(parts) != len(cols):
        return None
    out = [c or _expression(p) for c, p in zip(cols, parts, strict=True)]
    return None if None in out else out  # type: ignore[return-value]


async def _keys(
    conn: Conn, table: str, names: dict[tuple[str, tuple[str, ...]], str]
) -> tuple[list[tuple[str, tuple[str, ...]]], list[Index], tuple[str, ...]]:
    """Read the unique constraints, the managed indexes and the names of the unmanaged indexes of one table."""
    uniques: list[tuple[str, tuple[str, ...]]] = []
    indexes: list[Index] = []
    unmanaged: list[str] = []
    for r in await _pragma(conn, "index_list", table):
        if r[3] == "pk":
            continue
        entries = await _entries(conn, r[1])
        if entries is None:
            unmanaged.append(r[1])
        elif r[3] == "u":
            key = tuple(entries)
            uniques.append((names.get(("UNIQUE", key), f"{table}_{'_'.join(key)}_key"), key))
        else:
            where = await _where(conn, r[1]) if r[4] else None
            indexes.append(Index(r[1], tuple(entries), bool(r[2]), where))
    return sorted(uniques), sorted(indexes, key=lambda i: i.name), tuple(sorted(unmanaged))


async def _foreign_keys(
    conn: Conn, table: str, names: dict[tuple[str, tuple[str, ...]], str], pks: dict[str, tuple[str, ...]]
) -> list[ForeignKey]:
    """Read the foreign keys of one table, grouped by constraint id."""
    groups: dict[int, list[Any]] = {}
    for r in await _pragma(conn, "foreign_key_list", table):
        groups.setdefault(r[0], []).append(r)
    out = []
    for rows in groups.values():
        rows.sort(key=lambda r: r[1])
        cols = tuple(r[3] for r in rows)
        target = rows[0][2]
        tcols = tuple(r[4] for r in rows) if rows[0][4] else pks.get(target, ())
        name = names.get(("FOREIGN", cols), f"{table}_{'_'.join(cols)}_fkey")
        out.append(ForeignKey(name, cols, target, tcols, rows[0][6].upper()))
    return sorted(out, key=lambda f: f.name)


async def inspect_sqlite(conn: Conn) -> Snapshot:
    """Read the ordinary tables of a SQLite database into a `Snapshot`.

    SQLite does not store constraint names: they come from the `CONSTRAINT`
    clauses of the `CREATE TABLE` text when present, else Korbase's own naming.
    The `korbase_migrations` table is left out.
    """
    tables = await conn.fetch(_TABLES, [], tuple)
    cols = {t[0]: _columns(await _pragma(conn, "table_xinfo", t[0])) for t in tables}
    pks = {n: c[1] for n, c in cols.items()}
    result: dict[str, Table] = {}
    for name, sql in tables:
        names = _named_constraints(sql)
        pk = pks[name]
        uniques, indexes, unmanaged = await _keys(conn, name, names)
        result[name] = LiteTable(
            name=name,
            columns=tuple(cols[name][0]),
            pk=pk or None,
            pk_name=names.get(("PRIMARY", pk), f"{name}_pkey") if pk else None,
            foreign_keys=tuple(await _foreign_keys(conn, name, names, pks)),
            uniques=tuple(uniques),
            indexes=tuple(indexes),
            triggers=await _triggers(conn, name),
            unmanaged_indexes=unmanaged,
            has_check=_has_check(sql),
        )
    return Snapshot(result)
