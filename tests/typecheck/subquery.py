# pyright: reportUnnecessaryTypeIgnoreComment=true
"""Pyright-only checks for the typing of subqueries. Not collected by pytest."""

from __future__ import annotations

import sys

from gen_models import Author, Post
from gen_models_cols import AuthorColumns, PostColumns

from korbase import exists, select
from korbase._expr import Exists, ScalarSub
from korbase._query import SelectColumns

if sys.version_info >= (3, 11):
    from typing import assert_type
else:
    from typing_extensions import assert_type


def check_scalar(cp: PostColumns) -> None:
    """A one-column query used as a value is optional."""
    query = select(Post).columns(cp.id).scalar()
    assert_type(query, ScalarSub[int | None])


def check_in_and_exists(cp: PostColumns, ca: AuthorColumns) -> None:
    """`in_()` and `exists()` give conditions that `where()` accepts."""
    inner = select(Author).columns(ca.id)
    assert_type(exists(inner), Exists)
    _ = select(Post).where(cp.author_id.in_(inner))
    _ = select(Post).where(exists(inner))


def check_columns_with_scalar(cu: AuthorColumns, cp: PostColumns) -> None:
    """A scalar subquery is a column of the row tuple."""
    rows = select(Author).columns(cu.id, select(Post).columns(cp.id).scalar())
    assert_type(rows, SelectColumns[tuple[int, int | None]])
