"""Tests for CASE expressions and the LIKE escape character."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any

import pytest

from korbase._dialect import SQLITE
from korbase._expr import ParamCollector, Scalar, case, coalesce, cols, compile_expr, param
from korbase._ident import KorbaseError
from korbase._meta import PK, table


@table("people")
@dataclass
class Person:
    id: Annotated[int, PK()]
    name: str
    age: int
    nick: str | None


P: Any = cols(Person)


def sql(expr: Any, sqlite: bool = False) -> tuple[str, list[Any]]:
    """Compile `expr` and return the SQL with its parameter values."""
    ctx = ParamCollector(SQLITE) if sqlite else ParamCollector()
    text = compile_expr(expr, ctx)
    return text, [getattr(i, "name", None) or getattr(i, "value", None) for i in ctx.items]


def test_case_with_else() -> None:
    """Values are bound, on both dialects."""
    expr = case((P.age < 18, "minor"), (P.age < 65, "adult"), else_="senior")
    text = (
        'CASE WHEN "people"."age" < $1 THEN $2 WHEN "people"."age" < $3 THEN $4 ELSE $5 END',
        [18, "minor", 65, "adult", "senior"],
    )
    assert sql(expr) == text
    lite = sql(expr, sqlite=True)
    assert lite[0].count("?") == 5
    assert lite[1] == text[1]


def test_case_without_else_and_column_values() -> None:
    """No ELSE gives NULL; values can be columns and params."""
    text, params = sql(case((P.age > param("a"), P.name)))
    assert text == 'CASE WHEN "people"."age" > $1 THEN "people"."name" END'
    assert params == ["a"]


def test_case_type_and_comparison() -> None:
    """The result type is the first value's; the result can be compared."""
    expr = case((P.age < 18, "minor"), else_="adult")
    assert isinstance(expr, Scalar)
    assert expr.py_type is str
    text, params = sql(expr == "minor")
    assert text.startswith("CASE WHEN") and text.endswith("END = $4")
    assert params == [18, "minor", "adult", "minor"]


def test_case_nested_in_coalesce() -> None:
    """A CASE can sit inside coalesce and contain another CASE."""
    inner = case((P.age < 18, "minor"))
    outer = coalesce(case((P.nick.is_null(), inner), else_=P.nick), "none")
    text, params = sql(outer)
    assert text.startswith("coalesce(CASE WHEN")
    assert text.count("CASE") == 2
    assert params == [18, "minor", "none"]


@pytest.mark.parametrize("bad", [True, "x", 1, None, P.age + 1, P.age, coalesce(P.name, "x")])
def test_case_bad_condition(bad: Any) -> None:
    """Anything that is not a condition is refused."""
    with pytest.raises(KorbaseError):
        case((bad, "x"))


def test_case_needs_a_branch_and_pairs() -> None:
    """No branch, or a malformed branch, is refused."""
    with pytest.raises(KorbaseError):
        case(else_="x")
    with pytest.raises(KorbaseError):
        case((P.age < 1,))  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("sqlite", [False, True])
@pytest.mark.parametrize("esc", ["\\", "!"])
def test_like_escape(sqlite: bool, esc: str) -> None:
    """The escape character is written as a SQL literal."""
    for expr in (P.name.like("50!%", escape=esc), P.name.ilike("50!%", escape=esc)):
        text, params = sql(expr, sqlite)
        assert text.endswith(f" ESCAPE '{esc}'")
        assert params == ["50!%"]


def test_like_escape_quote_is_doubled() -> None:
    """A quote as escape character is doubled."""
    assert sql(P.name.like("a", escape="'"))[0].endswith(" ESCAPE ''''")


def test_ilike_escape_forms() -> None:
    """ILIKE keeps its own form on Postgres, and is LIKE on SQLite."""
    assert " ILIKE " in sql(P.name.ilike("a", escape="!"))[0]
    assert " LIKE " in sql(P.name.ilike("a", escape="!"), sqlite=True)[0]


@pytest.mark.parametrize("bad", ["", "ab", 1, "\\'"])
def test_like_bad_escape(bad: Any) -> None:
    """Anything but exactly one character is refused."""
    with pytest.raises(KorbaseError):
        P.name.like("a", escape=bad)
    with pytest.raises(KorbaseError):
        P.name.ilike("a", escape=bad)


def test_no_escape_by_default() -> None:
    """Without `escape`, no ESCAPE clause is added."""
    assert "ESCAPE" not in sql(P.name.like("a"))[0]
