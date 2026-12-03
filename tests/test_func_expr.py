"""Tests for SQL function expressions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any

import pytest

from korbase._dialect import SQLITE
from korbase._expr import ParamCollector, coalesce, cols, compile_expr, func, length, lower, now, param, upper
from korbase._ident import KorbaseError
from korbase._meta import PK, table


@table("people")
@dataclass
class Person:
    id: Annotated[int, PK()]
    name: str
    nick: str | None


P: Any = cols(Person)


def sql(expr: Any, sqlite: bool = False) -> tuple[str, list[Any]]:
    ctx = ParamCollector(SQLITE) if sqlite else ParamCollector()
    text = compile_expr(expr, ctx)
    return text, [getattr(i, "name", None) or getattr(i, "value", None) for i in ctx.items]


@pytest.mark.parametrize("sqlite", [False, True])
def test_helpers_compile_the_same(sqlite: bool) -> None:
    assert sql(lower(P.name), sqlite)[0] == 'lower("people"."name")'
    assert sql(upper(P.name), sqlite)[0] == 'upper("people"."name")'
    assert sql(length(P.name), sqlite)[0] == 'length("people"."name")'


def test_func_binds_plain_values() -> None:
    expected = ('substr("people"."name", $1, $2)', [1, 3])
    assert sql(func("substr", P.name, 1, 3, type=str)) == expected
    assert sql(func("abs", 2, type=int), True) == ("abs(?1)", [2])


@pytest.mark.parametrize("name", ["", "a b", "a;drop", "a(", "1abc", "a-b", 'a"b', "é"])
def test_func_rejects_bad_names(name: str) -> None:
    with pytest.raises(KorbaseError):
        func(name, P.name)


def test_coalesce() -> None:
    expr = coalesce(P.nick, "anon")
    assert sql(expr) == ('coalesce("people"."nick", $1)', ["anon"])
    assert sql(expr, True) == ('coalesce("people"."nick", ?1)', ["anon"])
    assert expr.py_type is str  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
    assert coalesce("x", P.nick).py_type is str  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]


def test_result_types() -> None:
    assert length(P.name).py_type is int  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
    assert lower(P.name).py_type is str  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
    assert now().py_type is datetime  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]


def test_now() -> None:
    assert sql(now()) == ("now()", [])
    text, params = sql(now(), True)
    assert text == "strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now')"
    assert params == []


def test_comparisons() -> None:
    assert sql(lower(P.name) == "bob") == ('lower("people"."name") = $1', ["bob"])
    assert sql(length(P.name) >= 3, True) == ('length("people"."name") >= ?1', [3])
    assert sql(length(P.name) != 3)[0] == 'length("people"."name") <> $1'
    assert sql(length(P.name) < 3)[0] == 'length("people"."name") < $1'
    assert sql(length(P.name) <= 3)[0] == 'length("people"."name") <= $1'
    assert sql(length(P.name) > param("n")) == ('length("people"."name") > $1', ["n"])
    assert sql(lower(P.name) == None)[0] == 'lower("people"."name") IS NULL'  # noqa: E711


def test_like_null_in_order() -> None:
    assert sql(lower(P.name).like("a%")) == ('lower("people"."name") LIKE $1', ["a%"])
    assert sql(upper(P.name).ilike("a%"))[0] == 'upper("people"."name") ILIKE $1'
    assert sql(upper(P.name).ilike("a%"), True)[0] == 'upper("people"."name") LIKE ?1'
    assert sql(coalesce(P.nick, "x").is_null())[0] == 'coalesce("people"."nick", $1) IS NULL'
    assert sql(lower(P.name).is_not_null())[0] == 'lower("people"."name") IS NOT NULL'
    assert sql(lower(P.name).in_(["a", "b"])) == ('lower("people"."name") = ANY($1)', [["a", "b"]])
    assert sql(lower(P.name).in_(["a"]), True)[0] == 'lower("people"."name") IN (SELECT value FROM json_each(?1))'
    assert sql(length(P.name).desc())[0] == 'length("people"."name") DESC'
    assert sql(length(P.name).asc())[0] == 'length("people"."name") ASC'


def test_combined_conditions() -> None:
    expr = (length(P.name) > 2) & lower(P.name).like("a%")
    assert sql(expr) == ('(length("people"."name") > $1 AND lower("people"."name") LIKE $2)', [2, "a%"])


def test_nested_functions() -> None:
    assert sql(upper(lower(P.name)))[0] == 'upper(lower("people"."name"))'
