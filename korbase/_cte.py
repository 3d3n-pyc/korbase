"""Common table expressions shaped like a model: `recursive()` and `cte()`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Optional, TypeVar, Union

from korbase._expr import Aliased, Cols, Column, ParamCollector, alias
from korbase._ident import KorbaseError, quote_ident
from korbase._meta import TableMeta
from korbase._query import Select, SelectColumns, SelectJoin, ctes_of

__all__ = ["Cte", "recursive", "cte"]

M = TypeVar("M")


@dataclass(frozen=True)
class CteMeta(TableMeta):
    """The metadata of a model under a CTE's name; `cte` is the CTE it belongs to."""

    cte: Any = field(default=None, compare=False)


class Cte(Aliased[M]):
    """A common table expression with the columns of a model, made by `recursive()` or `cte()`.

    Use it like an `alias()`: `cols(tree)`, `select(tree)`, `.join(tree, on=...)`.
    """

    __slots__ = ("base", "step")

    def __init__(self, model: type[M], name: str, base: Select[M]) -> None:
        """Name the CTE `name` after the `@table` model `model`; `step` is set later."""
        meta = alias(model, name).meta  # validates the name
        self.model = model
        self.name = name
        self.meta = CteMeta(name, meta.model, meta.kind, meta.columns, meta.pk, (), (), self)
        self._cols: Cols[Any] = Cols(self.meta, name)
        self.base = base
        self.step: Optional[Any] = None

    def render(self, ctx: ParamCollector) -> str:
        """Return `"name" AS (base UNION ALL step)`, collecting params in text order."""
        body = _part(self.base, ctx)
        if self.step is not None:
            columns = [Column(self.step._meta, c.name) for c in self.step._meta.columns]
            body += " UNION ALL " + _part(self.step.columns(*columns), ctx)
        return f"{quote_ident(self.name)} AS ({body})"


def _part(query: Any, ctx: ParamCollector) -> str:
    """Compile one part of a CTE into `ctx`, leaving the visible tables as they were."""
    outer = ctx.visible
    try:
        return query._body(ctx)
    finally:
        ctx.visible = outer


def _check_plain(query: Any, model: type[Any], what: str) -> None:
    """Raise `KorbaseError` unless `query` selects the full rows of `model` with no order, paging or lock."""
    if not isinstance(query, (Select, SelectJoin)) or isinstance(query, SelectColumns):
        raise KorbaseError(f"{what} must be a select(Model) query, not columns()")
    if query._meta.model is not model:
        raise KorbaseError(f"{what} must select {model.__name__}")
    if getattr(query, "_loads", ()) or query._distinct or query._lock is not None:
        raise KorbaseError(f"{what} cannot use load(), distinct() or for_update()")
    if query._orders or query._limit is not None or query._offset is not None:
        raise KorbaseError(f"{what} cannot use order_by(), limit() or offset()")


def _check_base(base: Any, model: type[Any]) -> None:
    """Raise `KorbaseError` unless `base` is a plain `select(model)` with no joins or CTEs."""
    _check_plain(base, model, "the query")
    if not isinstance(base, Select) or ctes_of(base):
        raise KorbaseError("the base query must be a plain select(Model), without joins or CTEs")


def _check_step(step: Any, model: type[Any], this: Cte[Any]) -> None:
    """Raise `KorbaseError` unless `step` selects `model` and reads from `this` CTE only."""
    _check_plain(step, model, "the step query")
    found = ctes_of(step)
    if this not in found:
        raise KorbaseError("the step query must reference the CTE (join it or select from it)")
    if len(found) > 1:
        raise KorbaseError("a CTE cannot use another CTE")


def recursive(
    model: type[M],
    name: str,
    base: Select[M],
    step: Callable[[Cte[M]], Union[Select[M], SelectJoin[Any]]],
) -> Cte[M]:
    """Define a recursive CTE: `WITH RECURSIVE name AS (base UNION ALL step)`.

    `base` is a plain `select(model)`. `step(cte)` returns a query on `model`
    that reads from the CTE, for example `select(M).join(cte, on=...)`. Both
    select the model's full columns, so `select(cte)` returns rows of `model`.
    Anything else raises `KorbaseError`. Add a `where` in the step to stop the
    recursion, for example on a depth column.
    """
    _check_base(base, model)
    this = Cte(model, name, base)
    query = step(this)
    _check_step(query, model, this)
    this.step = query
    return this


def cte(model: type[M], name: str, query: Select[M]) -> Cte[M]:
    """Define a plain CTE: `WITH name AS (query)`, with the columns of `model`.

    `query` is a plain `select(model)`; it may filter, but not join or use columns().
    """
    _check_base(query, model)
    return Cte(model, name, query)
