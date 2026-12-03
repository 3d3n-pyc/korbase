"""Compile tests for SQL functions and `case` in the builders."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Optional

import pytest

from korbase._build import tuple_builder
from korbase._dialect import PG, SQLITE
from korbase._expr import case, coalesce, cols, length, lower, param
from korbase._ident import KorbaseError
from korbase._meta import PK, table
from korbase._query import select, update


@table("people")
@dataclass
class Person:
    id: Annotated[int, PK()]
    name: str
    score: Optional[int]
    status: str


@table("pets")
@dataclass
class Pet:
    id: Annotated[int, PK()]
    owner_id: int
    name: str


P: Any = cols(Person)
T: Any = cols(Pet)
DIALECTS = [PG, SQLITE]


def ph(dialect: Any, n: int) -> str:
    return f"${n}" if dialect is PG else f"?{n}"


@pytest.mark.parametrize("d", DIALECTS)
def test_columns_func(d: Any) -> None:
    done = select(Person).columns(P.id, lower(P.name), length(P.name)).compile(d)
    assert done.sql == 'SELECT "people"."id", lower("people"."name"), length("people"."name") FROM "people"'


@pytest.mark.parametrize("d", DIALECTS)
def test_where_func(d: Any) -> None:
    done = select(Person).where(lower(P.name) == "bob").compile(d)
    assert done.sql.endswith(f'WHERE lower("people"."name") = {ph(d, 1)}')
    assert [s.value for s in done.slots] == ["bob"]  # type: ignore[union-attr]


@pytest.mark.parametrize("d", DIALECTS)
def test_order_by_func(d: Any) -> None:
    done = select(Person).order_by(lower(P.name), lower(P.name).desc()).compile(d)
    assert done.sql.endswith('ORDER BY lower("people"."name"), lower("people"."name") DESC')


@pytest.mark.parametrize("d", DIALECTS)
def test_where_bare_func_refused(d: Any) -> None:
    with pytest.raises(KorbaseError):
        select(Person).where(lower(P.name))


def test_group_by_func_refused() -> None:
    with pytest.raises(KorbaseError):
        select(Person).columns(lower(P.name)).group_by(lower(P.name))  # type: ignore[arg-type]


@pytest.mark.parametrize("d", DIALECTS)
def test_set_coalesce(d: Any) -> None:
    done = update(Person).set(score=coalesce(P.score, 0)).all_rows().compile(d)
    assert done.sql == f'UPDATE "people" SET "score" = coalesce("people"."score", {ph(d, 1)})'


@pytest.mark.parametrize("d", DIALECTS)
def test_set_case(d: Any) -> None:
    expr = case((P.score > 5, "high"), else_="low")
    done = update(Person).set(status=expr).where(P.id == param("i")).compile(d)
    assert done.sql.startswith(f'UPDATE "people" SET "status" = CASE WHEN "people"."score" > {ph(d, 1)}')
    assert f"THEN {ph(d, 2)} ELSE {ph(d, 3)} END" in done.sql


def test_set_func_other_table_refused() -> None:
    with pytest.raises(KorbaseError):
        update(Person).set(name=lower(T.name))
    with pytest.raises(KorbaseError):
        update(Person).set(status=case((T.id > 1, "x")))


def test_join_other_table_in_func_refused() -> None:
    other: Any = cols(Pet)
    q = select(Person).columns(lower(other.name))
    with pytest.raises(KorbaseError):
        q.compile()


@pytest.mark.parametrize("d", DIALECTS)
def test_distinct(d: Any) -> None:
    done = select(Person).distinct().compile(d)
    assert done.sql.startswith('SELECT DISTINCT "people"."id"')
    assert select(Person).compile(d).sql.startswith('SELECT "people"."id"')


@pytest.mark.parametrize("d", DIALECTS)
def test_distinct_columns_order_limit(d: Any) -> None:
    q = select(Person).columns(P.status).distinct().order_by(P.status).limit(3)
    assert (
        q.compile(d).sql
        == f'SELECT DISTINCT "people"."status" FROM "people" ORDER BY "people"."status" LIMIT {ph(d, 1)}'
    )


@pytest.mark.parametrize("d", DIALECTS)
def test_distinct_join(d: Any) -> None:
    done = select(Person).join(Pet, P.id == T.owner_id).distinct().compile(d)
    assert done.sql.startswith("SELECT DISTINCT ")


@pytest.mark.parametrize("d", DIALECTS)
def test_func_decode_type(d: Any) -> None:
    q = select(Person).columns(length(P.name), lower(P.name))
    build = tuple_builder(q._columns, q.compile(d).outputs, d)
    assert build(("5", "bob")) == (5, "bob")
