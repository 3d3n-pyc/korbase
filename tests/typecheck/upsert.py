"""Pyright-only checks: upsert builders and `excluded(model)` keep their model types. Not collected by pytest."""

from __future__ import annotations

import sys

from gen_models import Post
from gen_models_cols import cols, excluded

from korbase import Column, Database, upsert
from korbase._query import Upsert

if sys.version_info >= (3, 11):
    from typing import assert_type
else:
    from typing_extensions import assert_type


async def check_upsert(db: Database) -> None:
    assert_type(excluded(Post).id, Column[int])
    assert_type(cols(Post).id, Column[int])

    base = upsert(Post).values(id=1, title="a", author_id=1)
    assert_type(base, Upsert[Post])

    conflict = base.on_conflict("id")
    assert_type(conflict, Upsert[Post])

    updated = conflict.set(title=excluded(Post).title)
    assert_type(updated, Upsert[Post])

    skipped = conflict.do_nothing()
    assert_type(skipped, Upsert[Post])

    assert_type(await db.run(updated), list[Post])
    assert_type(await db.run(skipped), list[Post])
