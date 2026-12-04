"""Load relations onto rows with one extra query each."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from korbase._backend import Conn
from korbase._build import positional_builder, validating_builder
from korbase._dialect import PG, Dialect
from korbase._expr import RelRef
from korbase._ident import KorbaseError, quote_ident
from korbase._meta import TableMeta, check_fk_arity, table_meta

__all__ = ["load_relations"]


def _get(row: Any, name: str) -> Any:
    """Read field `name` of a model of any kind."""
    return row[name] if isinstance(row, dict) else getattr(row, name)


def _set(row: Any, name: str, value: Any) -> None:
    """Set field `name` of a model of any kind, even a frozen one."""
    if isinstance(row, dict):
        row[name] = value
    elif hasattr(type(row), "__struct_fields__"):
        import msgspec  # Python < 3.13 refuses object.__setattr__ on a Struct

        msgspec.structs.force_setattr(row, name, value)
    else:
        object.__setattr__(row, name, value)


def _single_pk(meta: TableMeta, rel_name: str) -> str:
    """Return the only primary key column, or raise `KorbaseError`."""
    if len(meta.pk) != 1:
        raise KorbaseError(
            f"relation {rel_name!r}: {meta.name!r} has a composite primary key, "
            f"so the relation needs a tuple of {len(meta.pk)} fields"
        )
    return meta.pk[0]


async def _fetch_in(
    conn: Conn, target: TableMeta, column: str, values: list[Any], validate: bool, dialect: Dialect = PG
) -> list[Any]:
    """Fetch the target rows whose `column` is one of `values`.

    The list is encoded by `dialect` (JSON text on SQLite) before binding.
    """
    if not values:
        return []
    t = quote_ident(target.name)
    names = ", ".join(f"{t}.{quote_ident(c.name)}" for c in target.columns)
    where = dialect.any_of(f"{t}.{quote_ident(column)}", dialect.placeholder(1))
    sql = f"SELECT {names} FROM {t} WHERE {where}"
    builder = validating_builder(target, dialect) if validate else positional_builder(target, dialect)
    return await conn.fetch(sql, [dialect.encode_param(values)], builder)


def _fk_target(meta: TableMeta, field: str, table_name: str) -> str | None:
    """Return the column that `meta`'s `field` references in `table_name`, if marked."""
    for c in meta.columns:
        if c.name == field and c.fk is not None:
            tbl, col = c.fk.target.split(".")
            return col if tbl == table_name else None
    return None


def _key_of(row: Any, names: Sequence[str]) -> tuple[Any, ...] | None:
    """Return the values of `names` in `row` as a key, or None if any is NULL."""
    key = tuple(_get(row, n) for n in names)
    return None if any(v is None for v in key) else key


async def _fetch_batch(
    conn: Conn, target: TableMeta, names: Sequence[str], keys: list[tuple[Any, ...]], validate: bool, dialect: Dialect
) -> list[Any]:
    """Fetch the target rows whose `names` columns equal one of `keys` (row values)."""
    t = quote_ident(target.name)
    n = len(names)
    select = ", ".join(f"{t}.{quote_ident(c.name)}" for c in target.columns)
    left = ", ".join(f"{t}.{quote_ident(c)}" for c in names)
    row = lambda i: "(" + ", ".join(dialect.placeholder(i * n + j + 1) for j in range(n)) + ")"  # noqa: E731
    sql = f"SELECT {select} FROM {t} WHERE ({left}) IN ({', '.join(row(i) for i in range(len(keys)))})"
    builder = validating_builder(target, dialect) if validate else positional_builder(target, dialect)
    return await conn.fetch(sql, [dialect.encode_param(v) for k in keys for v in k], builder)


async def _fetch_keys(
    conn: Conn, target: TableMeta, names: Sequence[str], keys: list[tuple[Any, ...]], validate: bool, dialect: Dialect
) -> list[Any]:
    """Fetch rows for composite `keys`, at most 999 parameters per query."""
    size = 999 // len(names)
    found: list[Any] = []
    for i in range(0, len(keys), size):
        found += await _fetch_batch(conn, target, names, keys[i : i + size], validate, dialect)
    return found


async def _load_one_composite(conn: Conn, rows: list[Any], ref: RelRef, validate: bool, dialect: Dialect) -> None:
    """Load a many-to-one relation whose key is the target's composite primary key."""
    target = table_meta(ref.rel.target_model)
    fk, pk = ref.rel.fk, tuple(target.pk)
    check_fk_arity(ref.rel.name, fk, pk)
    keys = list({k for r in rows if (k := _key_of(r, fk)) is not None})
    found = {_key_of(t, pk): t for t in await _fetch_keys(conn, target, pk, keys, validate, dialect)}
    for row in rows:
        _set(row, ref.rel.name, found.get(_key_of(row, fk)))


async def _load_many_composite(conn: Conn, rows: list[Any], ref: RelRef, validate: bool, dialect: Dialect) -> None:
    """Load a one-to-many relation whose key is this table's composite primary key."""
    target = table_meta(ref.rel.target_model)
    fk, pk = ref.rel.fk, tuple(ref.table.pk)
    _check_target_columns(ref, target)
    keys = list({k for r in rows if (k := _key_of(r, pk)) is not None})
    groups: dict[Any, list[Any]] = {}
    for child in await _fetch_keys(conn, target, fk, keys, validate, dialect):
        groups.setdefault(_key_of(child, fk), []).append(child)
    for row in rows:
        _set(row, ref.rel.name, groups.get(_key_of(row, pk), []))


def _check_target_columns(ref: RelRef, target: TableMeta) -> None:
    """Raise `KorbaseError` if the relation's key fields are not columns of `target`."""
    names = {c.name for c in target.columns}
    for fk in ref.rel.fk:
        if fk not in names:
            raise KorbaseError(f"relation {ref.rel.name!r}: {target.name!r} has no column {fk!r}")


async def _load_one(conn: Conn, rows: list[Any], ref: RelRef, validate: bool, dialect: Dialect = PG) -> None:
    """Load a many-to-one relation: the foreign key is on this side."""
    fk = ref.rel.fk[0]
    if len(ref.rel.fk) > 1:
        return await _load_one_composite(conn, rows, ref, validate, dialect)
    target = table_meta(ref.rel.target_model)
    key = _fk_target(ref.table, fk, target.name) or _single_pk(target, ref.rel.name)
    values = list({v for r in rows if (v := _get(r, fk)) is not None})
    found = {_get(t, key): t for t in await _fetch_in(conn, target, key, values, validate, dialect)}
    for row in rows:
        _set(row, ref.rel.name, found.get(_get(row, fk)))


async def _load_many(conn: Conn, rows: list[Any], ref: RelRef, validate: bool, dialect: Dialect = PG) -> None:
    """Load a one-to-many relation: the foreign key is on the target."""
    fk = ref.rel.fk[0]
    if len(ref.rel.fk) > 1:
        return await _load_many_composite(conn, rows, ref, validate, dialect)
    target = table_meta(ref.rel.target_model)
    _check_target_columns(ref, target)
    pk = _fk_target(target, fk, ref.table.name) or _single_pk(ref.table, ref.rel.name)
    ids = list({_get(r, pk) for r in rows})
    groups: dict[Any, list[Any]] = {}
    for child in await _fetch_in(conn, target, fk, ids, validate, dialect):
        groups.setdefault(_get(child, fk), []).append(child)
    for row in rows:
        _set(row, ref.rel.name, groups.get(_get(row, pk), []))


async def load_relations(
    conn: Conn, rows: list[Any], relrefs: Sequence[RelRef], validate: bool = False, dialect: Dialect = PG
) -> None:
    """Load each of `relrefs` onto `rows`, with one extra query per relation."""
    if not rows:
        return
    for ref in relrefs:
        await (_load_many if ref.rel.many else _load_one)(conn, rows, ref, validate, dialect)
