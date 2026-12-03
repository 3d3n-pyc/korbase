"""Pyright-only checks: `cols(alias(M, ...))` types like `cols(M)`. Not collected by pytest."""

from __future__ import annotations

import sys

from gen_models import Post
from gen_models_cols import PostColumns, cols

from korbase import Aliased, Column, alias

if sys.version_info >= (3, 11):
    from typing import assert_type
else:
    from typing_extensions import assert_type

p2 = alias(Post, "p2")
assert_type(p2, Aliased[Post])
assert_type(cols(p2), PostColumns)
assert_type(cols(p2).id, Column[int])
