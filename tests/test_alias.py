"""Table aliases: `alias()` and columns bound to an alias."""

from dataclasses import dataclass
from typing import Annotated

import pytest

from korbase import PK, KorbaseError, alias, case, cols, func, table
from korbase._dialect import PG, SQLITE
from korbase._expr import ParamCollector, compile_expr


@table("follows")
@dataclass
class Follow:
    """A follow link."""

    id: Annotated[int, PK()]
    user_id: int
    target_id: int


def sql(expr, dialect=SQLITE):
    """Compile `expr` and return its SQL."""
    return compile_expr(expr, ParamCollector(dialect))


def test_alias_column_renders_alias():
    f2 = alias(Follow, "f2")
    assert sql(cols(f2).user_id) == '"f2"."user_id"'
    assert cols(f2).user_id.ref == "f2"
    assert cols(Follow).user_id.ref == "follows"
    assert sql(cols(Follow).user_id) == '"follows"."user_id"'


def test_alias_in_expressions():
    f2 = alias(Follow, "f2")
    c = cols(f2)
    assert sql(c.user_id == cols(Follow).target_id) == '"f2"."user_id" = "follows"."target_id"'
    assert sql(c.user_id + 1).startswith('("f2"."user_id" + ')
    assert '"f2"."user_id"' in sql(func("abs", c.user_id, type=int), PG)
    assert '"f2"."target_id"' in sql(case((c.user_id > 1, c.target_id), else_=0), PG)


def test_alias_columns_hash_apart():
    f2 = alias(Follow, "f2")
    assert hash(cols(f2).user_id) != hash(cols(Follow).user_id)


@pytest.mark.parametrize("bad", ["", "1a", 'a"b', "a b", "a;", 3])
def test_alias_rejects_bad_name(bad):
    with pytest.raises(KorbaseError):
        alias(Follow, bad)
