# pyright: reportUnnecessaryTypeIgnoreComment=true
"""Pyright-only checks for the typing of SQL functions and CASE. Not collected by pytest."""

from __future__ import annotations

import sys

from korbase import Column, Scalar, case, coalesce, length, lower, select, table
from korbase._expr import Arith
from korbase._query import SelectColumns

if sys.version_info >= (3, 11):
    from typing import assert_type
else:
    from typing_extensions import assert_type


@table("users")
class User:
    """A user with a name, an age and an optional score."""

    id: int
    name: str
    age: int
    score: int | None


class UserColumns:
    """Typed columns of `User`."""

    id: Column[int]
    name: Column[str]
    age: Column[int]
    score: Column[int | None]


def check_functions(c: UserColumns) -> None:
    """Assert the result types of SQL functions. Never executed."""
    assert_type(length(c.name), Scalar[int])
    assert_type(coalesce(c.score, 0), Scalar[int])
    assert_type(coalesce(c.score, c.score), Scalar[int | None])
    assert_type(coalesce(c.score, c.age), Scalar[int | None])
    assert_type(coalesce(lower(c.name), "x"), Scalar[str])
    assert_type(lower(c.name), Scalar[str])
    assert_type(coalesce(c.score, 0) + 1, Arith[int])
    assert_type(length(c.name) * 2, Arith[int])
    assert_type(1 + length(c.name), Arith[int])
    assert_type(length(c.name) + c.age, Arith[int])
    assert_type(case((c.age < 18, "minor"), else_="adult"), Scalar[str])


def check_select_columns(c: UserColumns) -> None:
    """A selected function gives its Python type in the row tuple. Never executed."""
    rows: SelectColumns[tuple[int, str]] = select(User).columns(c.id, lower(c.name))
    assert_type(rows, SelectColumns[tuple[int, str]])
