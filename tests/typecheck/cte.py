"""Pyright-only checks: `recursive()` and `cte()` type like a model. Not collected by pytest."""

from __future__ import annotations

import sys

from gen_models import Post
from gen_models_cols import PostColumns, cols

from korbase import Column, Cte, Database, cte, recursive, select

if sys.version_info >= (3, 11):
    from typing import assert_type
else:
    from typing_extensions import assert_type


async def check_recursive(db: Database) -> None:
    """A recursive CTE over posts types like a model, and runs to a list of posts."""
    t = recursive(
        Post,
        "t",
        base=select(Post).where(cols(Post).id == 1),
        step=lambda t: select(Post).join(t, on=cols(Post).author_id == cols(t).id),
    )
    assert_type(t, Cte[Post])
    assert_type(cols(t), PostColumns)
    assert_type(cols(t).id, Column[int])
    rows = await db.run(select(t))
    assert_type(rows, list[Post])


async def check_cte(db: Database) -> None:
    """A plain CTE types like a model, and runs to a list of posts."""
    t = cte(Post, "t", select(Post).where(cols(Post).id == 1))
    assert_type(t, Cte[Post])
    assert_type(cols(t).title, Column[str])
    rows = await db.run(select(t))
    assert_type(rows, list[Post])
