"""update() and delete() refuse a where() on a column of another table."""

from dataclasses import dataclass
from typing import Annotated

import pytest

from korbase import PK, KorbaseError, cols, delete, exists, select, table, update
from korbase._dialect import PG, SQLITE


@table("dml_emp")
@dataclass
class Emp:
    """An employee."""

    id: Annotated[int, PK()]
    name: str


@table("dml_ctr")
@dataclass
class Ctr:
    """A counter."""

    k: Annotated[str, PK()]
    emp_id: int


@pytest.mark.parametrize("dialect", [PG, SQLITE], ids=["pg", "sqlite"])
def test_other_table_in_where_is_refused(dialect) -> None:
    """A column of another table raises KorbaseError on both dialects."""
    with pytest.raises(KorbaseError, match="not in the query"):
        update(Emp).set(name="z").where(cols(Ctr).k == "a").compile(dialect)
    with pytest.raises(KorbaseError, match="not in the query"):
        delete(Emp).where(cols(Ctr).k == "a").compile(dialect)


@pytest.mark.parametrize("dialect", [PG, SQLITE], ids=["pg", "sqlite"])
def test_subquery_on_another_table_still_works(dialect) -> None:
    """A subquery may use its own table and the updated one."""
    e, c = cols(Emp), cols(Ctr)
    sub = exists(select(Ctr).where(c.emp_id == e.id))
    assert "EXISTS" in update(Emp).set(name="z").where(sub).compile(dialect).sql
    assert "EXISTS" in delete(Emp).where(sub).compile(dialect).sql
