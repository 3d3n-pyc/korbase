"""Expressions: columns, params, operators and their compilation to SQL."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any, Generic, NoReturn, TypeVar, Union, get_args, get_origin, overload

from korbase._dialect import PG, Dialect, _strip_optional
from korbase._ident import KorbaseError, quote_ident, validate_ident
from korbase._meta import RelMeta, TableMeta, table_meta

__all__ = [
    "Expr",
    "Column",
    "Param",
    "Value",
    "BinOp",
    "IsNull",
    "InAny",
    "InSub",
    "Exists",
    "ScalarSub",
    "exists",
    "And",
    "Or",
    "Not",
    "Order",
    "Aggregate",
    "Arith",
    "Scalar",
    "Func",
    "Case",
    "RelRef",
    "Cols",
    "ParamCollector",
    "param",
    "count",
    "func",
    "coalesce",
    "case",
    "lower",
    "upper",
    "length",
    "now",
    "cols",
    "excluded",
    "alias",
    "Aliased",
    "compile_expr",
]

if TYPE_CHECKING:
    from korbase._query import SelectColumns

T = TypeVar("T")
M = TypeVar("M")
T1 = TypeVar("T1")
T2 = TypeVar("T2")
T_co = TypeVar("T_co", covariant=True)
N1 = TypeVar("N1", bound=None)  # carries a `None` (Optional) from the left operand
N2 = TypeVar("N2", bound=None)  # carries a `None` (Optional) from the right operand


class Param:
    """A named query parameter, filled in when the query runs.

    `eq` is set on the copy a compiled query keeps when the parameter is
    compared with `==`, `!=` or `.in_()`; such a parameter cannot be `None`.
    """

    __slots__ = ("name", "eq")

    def __init__(self, name: str, eq: bool = False) -> None:
        """Create a parameter; `name` must be a valid identifier."""
        self.name = validate_ident(name)
        self.eq = eq


class Value:
    """An anonymous value. It is always sent as `$n`, never inlined."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        """Wrap a Python value."""
        self.value = value


def param(name: str) -> Param:
    """Declare a named parameter to pass when the query runs."""
    return Param(name)


class ParamCollector:
    """Collects parameters in order and hands out numbered placeholders."""

    def __init__(self, dialect: Dialect = PG) -> None:
        """Start with no parameters; placeholders follow `dialect`."""
        self.dialect = dialect
        self.items: list[Union[Param, Value]] = []
        self._named: dict[str, int] = {}
        self.arith: dict[str, tuple[type, ...]] = {}
        self.visible: frozenset[str] = frozenset()  # table names the query being built can see

    def add(self, item: Union[Param, Value], eq: bool = False) -> str:
        """Register `item` and return its placeholder.

        The same named parameter always gets the same placeholder. `eq` says
        the parameter is compared with `==`, `!=` or `.in_()`; it is recorded
        on the stored slot.
        """
        if isinstance(item, Param):
            known = self._named.get(item.name)
            if known is not None:
                if eq and not self.items[known - 1].eq:  # type: ignore[union-attr]
                    self.items[known - 1] = Param(item.name, True)
                return self.dialect.placeholder(known)
            self.items.append(Param(item.name, True) if eq else item)
            self._named[item.name] = len(self.items)
        else:
            self.items.append(item)
        return self.dialect.placeholder(len(self.items))


def _operand(value: Any) -> Any:
    """Return `value` if it is an expression or param, else wrap it."""
    if isinstance(value, (Expr, Param, Value)):
        return value
    return Value(value)


class Expr:
    """Base of every SQL expression."""

    __slots__ = ()

    def compile(self, ctx: ParamCollector) -> str:
        """Return the SQL text, adding parameters to `ctx`."""
        raise NotImplementedError

    def __and__(self, other: Any) -> And:
        """`a & b` is SQL AND."""
        return And(self, other)

    def __or__(self, other: Any) -> Or:
        """`a | b` is SQL OR."""
        return Or(self, other)

    def __invert__(self) -> Not:
        """`~a` is SQL NOT."""
        return Not(self)

    def __bool__(self) -> NoReturn:
        """Refuse `and`, `or`, `not` and `if`: they cannot build SQL."""
        raise TypeError("use &, | and ~ instead of and, or, not to combine expressions")


def _sql(node: Any, ctx: ParamCollector, eq: bool = False) -> str:
    """Compile an operand: an expression, a param or a plain value."""
    if isinstance(node, Expr):
        return node.compile(ctx)
    return ctx.add(node if isinstance(node, (Param, Value)) else Value(node), eq)


class Order:
    """A column or aggregate with a sort direction."""

    __slots__ = ("column", "desc")

    def __init__(self, column: Expr, desc: bool) -> None:
        """Sort by `column`, descending if `desc`."""
        self.column = column
        self.desc = desc

    def compile(self, ctx: ParamCollector) -> str:
        """Return `"t"."c" ASC` or `... DESC`."""
        return f"{self.column.compile(ctx)} {'DESC' if self.desc else 'ASC'}"


_ARITH_OPS = ("+", "-", "*", "/", "%")
_NUMBERS = (int, float, Decimal)
_SQLITE_DECIMAL = "arithmetic on Decimal columns is not supported on SQLite, which stores them as text"


def _unwrap_number(tp: Any) -> Any:
    """Strip `Optional`, `Annotated` and `NewType` layers off a column type."""
    while True:
        tp = _strip_optional(tp)
        if get_origin(tp) is Annotated:
            tp = get_args(tp)[0]
        elif hasattr(tp, "__supertype__"):
            tp = tp.__supertype__
        else:
            return tp


def _condition(node: Any) -> Any:
    """Return `node`, refusing an arithmetic expression where a condition is needed."""
    if isinstance(node, Arith):
        raise KorbaseError("an arithmetic expression is not a condition; compare it, e.g. (c.a + 1) > 0")
    return node


class WholeDays(timedelta):
    """Marker in a param's allowed types: a `timedelta` of whole days (for a `date` column)."""


def _column_type(column: Column[Any]) -> Any:
    """Return the column's Python type without `Optional`, `None` when the table has no such column."""
    for meta in column.table.columns:
        if meta.name == column.name:
            return _unwrap_number(meta.python_type)
    return None


def _numeric_type(column: Column[Any]) -> Any:
    """Return the column's Python type (int, float or Decimal); refuse any other.

    Returns `None` when the table has no such column. `Optional` is unwrapped.
    """
    tp = _column_type(column)
    if tp is not None and tp not in _NUMBERS:
        name = getattr(tp, "__name__", str(tp))
        raise KorbaseError(f"column {column.name!r} is {name}, not a number: it cannot be used in arithmetic")
    return tp


def _scalar_number(node: Scalar[Any]) -> Any:
    """Return a scalar's number type (`None` when unknown); refuse a non-number scalar."""
    if node.py_type is None:
        return None
    tp = _unwrap_number(node.py_type)
    if tp not in _NUMBERS:
        name = getattr(tp, "__name__", str(tp))
        raise KorbaseError(f"{type(node).__name__} gives {name}, not a number: it cannot be used in arithmetic")
    return tp


def _operand_type(node: Any) -> Any:
    """Return the number type of an arithmetic operand, `None` when unknown."""
    if isinstance(node, Column):
        return _numeric_type(node)
    if isinstance(node, Scalar):
        return _scalar_number(node)
    if isinstance(node, Arith):
        return node.py_type
    if isinstance(node, Expr):
        raise KorbaseError(f"{type(node).__name__} cannot be used in arithmetic")
    return type(node) if type(node) in _NUMBERS else None


def _result_type(op: str, left: Any, right: Any) -> Any:
    """Return the Python type of `left op right`, `None` when unknown.

    `%` accepts integers only. A float anywhere gives a float, then a Decimal.
    """
    if op == "%" and (float in (left, right) or Decimal in (left, right)):
        raise KorbaseError("% only works on integers, not floats or Decimals")
    if {left, right} == {float, Decimal}:
        raise KorbaseError("a Decimal cannot be combined with a float; use int or Decimal")
    if left is None or right is None:
        return None
    return float if float in (left, right) else Decimal if Decimal in (left, right) else int


def _allowed_param_types(tp: Any, dialect: Dialect) -> tuple[type, ...]:
    """Return the Python types a param may have next to a `tp` operand."""
    if tp is float:
        return (int, float)
    if tp is Decimal and dialect.name != "sqlite":
        return (int, Decimal)
    return (int,)


def _arith_param(node: Param, ctx: ParamCollector, other: Any) -> str:
    """Compile a param operand: record its allowed types, cast it on Postgres."""
    placeholder = ctx.add(node)
    allowed = _allowed_param_types(other, ctx.dialect)
    known = ctx.arith.get(node.name)
    ctx.arith[node.name] = allowed if known is None else tuple(t for t in known if t in allowed)
    if ctx.dialect.name == "postgres" and other in (float, Decimal):
        return placeholder + ("::float8" if other is float else "::numeric")
    return placeholder


def _arith_sql(node: Any, ctx: ParamCollector, other: Any = None) -> str:
    """Compile an arithmetic operand: values go through the dialect, never inline.

    `other` is the number type of the operand on the other side.
    """
    if ctx.dialect.name == "sqlite" and isinstance(node, Column | Scalar) and _operand_type(node) is Decimal:
        raise KorbaseError(_SQLITE_DECIMAL)
    if isinstance(node, Expr):
        return node.compile(ctx)
    if isinstance(node, Param):
        return _arith_param(node, ctx, other)
    return ctx.dialect.arith_operand(ctx.add(Value(node)), node)


def _temporal_of(node: Any) -> Any:
    """Return `datetime`, `date` or `time` when `node` is such a column or arithmetic on one, else `None`."""
    if isinstance(node, Column):
        tp = _column_type(node)
    elif isinstance(node, Arith):
        tp = node.py_type
    else:
        return None
    return tp if tp in (datetime, date, time) else None


def _check_delta(tp: Any, delta: Any) -> None:
    """Refuse a delta that cannot shift a column of type `tp`."""
    if not isinstance(delta, (timedelta, Param)):
        raise KorbaseError("a date or datetime is not a number: it can only be shifted by a timedelta")
    if tp is date and isinstance(delta, timedelta) and (delta.seconds or delta.microseconds):
        raise KorbaseError("a date column can only be shifted by whole days")


def _temporal_result(op: str, left: Any, right: Any) -> Any:
    """Return the type of `left op right` where one side is a date or datetime; refuse any other use."""
    left_tp, right_tp = _temporal_of(left), _temporal_of(right)
    if left_tp is not None and right_tp is not None:
        raise KorbaseError("two dates or datetimes cannot be combined: only `+ timedelta` and `- timedelta` work")
    tp = left_tp or right_tp
    if tp is time:
        raise KorbaseError("a time column cannot be shifted: it would wrap around midnight")
    if op not in ("+", "-") or (right_tp is not None and op == "-"):
        raise KorbaseError("a date or datetime only takes `+ timedelta` and `- timedelta`")
    _check_delta(tp, right if left_tp is not None else left)
    return tp


def _delta_slot(delta: Any, tp: Any, ctx: ParamCollector) -> str:
    """Bind a delta and return its placeholder: days (date) or microseconds, `param` as given."""
    if isinstance(delta, Param):
        allowed = (WholeDays,) if tp is date else (timedelta,)
        known = ctx.arith.get(delta.name)
        ctx.arith[delta.name] = allowed if known is None else tuple(t for t in known if t in allowed)
        return ctx.add(delta)
    return ctx.add(Value(delta.days if tp is date else delta // timedelta(microseconds=1)))


def _temporal_sql(node: Arith[Any], ctx: ParamCollector) -> str:
    """Compile a date or datetime column shifted by a `timedelta`."""
    left_is_col = _temporal_of(node.left) is not None
    column, delta = (node.left, node.right) if left_is_col else (node.right, node.left)
    column_sql = column.compile(ctx)
    ph = _delta_slot(delta, node.py_type, ctx)
    return ctx.dialect.shift_sql(column_sql, ph, node.op, node.py_type is date, not isinstance(delta, Param))


def _forward(op: str) -> Any:
    """Build the method for `self op other`."""

    def method(self: Any, other: Any) -> Arith[Any]:
        """`self op other`."""
        return Arith(op, self, other)

    return method


def _reverse(op: str) -> Any:
    """Build the method for `other op self`."""

    def method(self: Any, other: Any) -> Arith[Any]:
        """`other op self`."""
        return Arith(op, other, self)

    return method


if TYPE_CHECKING:
    # Typing scheme. The operators are declared once, on `+`, and reused for
    # `-`, `*` and `/`. Overloads, tried in order: int with int gives int; a
    # float on either side gives float; a Decimal with int or Decimal gives
    # Decimal. `N1`/`N2` carry `None` from an Optional column to the result.
    # Known limit: `bool` is an `int` subclass, so pyright accepts `bool_col + 1`
    # and `c.n + True`; at runtime both raise KorbaseError.
    # `%` is int only; str and other combinations match nothing (type error).

    class _ArithOps(Generic[T_co]):
        @overload
        def __add__(self: _ArithOps[int | N1], other: int | Param | _ArithOps[int | N2]) -> Arith[int | N1 | N2]: ...  # pyright: ignore[reportOverlappingOverload]
        @overload
        def __add__(
            self: _ArithOps[float | N1], other: float | Param | _ArithOps[float | N2]
        ) -> Arith[float | N1 | N2]: ...
        @overload
        def __add__(
            self: _ArithOps[Decimal | N1], other: int | Decimal | Param | _ArithOps[int | Decimal | N2]
        ) -> Arith[Decimal | N1 | N2]: ...
        @overload
        def __add__(
            self: _ArithOps[int | N1], other: Decimal | _ArithOps[Decimal | N2]
        ) -> Arith[Decimal | N1 | N2]: ...
        @overload
        def __add__(self: _ArithOps[datetime | N1], other: timedelta | Param) -> Arith[datetime | N1]: ...
        @overload
        def __add__(self: _ArithOps[date | N1], other: timedelta | Param) -> Arith[date | N1]: ...
        def __add__(self, other: Any) -> Any: ...

        __sub__ = __mul__ = __truediv__ = __add__

        @overload
        def __radd__(self: _ArithOps[int | N1], other: int | Param) -> Arith[int | N1]: ...  # pyright: ignore[reportOverlappingOverload]
        @overload
        def __radd__(self: _ArithOps[float | N1], other: float | Param) -> Arith[float | N1]: ...
        @overload
        def __radd__(self: _ArithOps[Decimal | N1], other: int | Decimal | Param) -> Arith[Decimal | N1]: ...
        @overload
        def __radd__(self: _ArithOps[int | N1], other: Decimal) -> Arith[Decimal | N1]: ...
        @overload
        def __radd__(self: _ArithOps[datetime | N1], other: timedelta) -> Arith[datetime | N1]: ...  # pyright: ignore[reportOverlappingOverload]
        @overload
        def __radd__(self: _ArithOps[date | N1], other: timedelta) -> Arith[date | N1]: ...
        def __radd__(self, other: Any) -> Any: ...

        __rsub__ = __rmul__ = __rtruediv__ = __radd__

        def __mod__(self: _ArithOps[int | N1], other: int | Param | _ArithOps[int | N2]) -> Arith[int | N1 | N2]: ...
        def __rmod__(self: _ArithOps[int | N1], other: int | Param) -> Arith[int | N1]: ...

else:

    class _ArithOps(Generic[T_co]):
        """The arithmetic operators `+ - * / %` and their reversed forms."""

        __slots__ = ()
        __add__ = _forward("+")
        __sub__ = _forward("-")
        __mul__ = _forward("*")
        __truediv__ = _forward("/")
        __mod__ = _forward("%")
        __radd__ = _reverse("+")
        __rsub__ = _reverse("-")
        __rmul__ = _reverse("*")
        __rtruediv__ = _reverse("/")
        __rmod__ = _reverse("%")


class _Comparable(Expr, Generic[T]):
    """Comparison, pattern, null, membership and sort methods shared by columns and scalars."""

    __slots__ = ()

    def __hash__(self) -> int:
        """Hash by identity; `==` builds SQL, so it cannot define equality."""
        return id(self)

    def __eq__(self, other: T | _Comparable[T] | Arith[T] | Param | None) -> Expr:  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        """`expr == x` is SQL `=`; `expr == None` is `IS NULL`.

        Only a literal `None` is rewritten. A `param(...)` always uses `=`,
        which never matches NULL: use `.is_null()` to test for NULL.
        """
        if other is None:
            return IsNull(self, negate=False)
        return BinOp("=", self, other)

    def __ne__(self, other: T | _Comparable[T] | Arith[T] | Param | None) -> Expr:  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        """`expr != x` is SQL `<>`; `expr != None` is `IS NOT NULL`."""
        if other is None:
            return IsNull(self, negate=True)
        return BinOp("<>", self, other)

    def __lt__(self, other: T | _Comparable[T] | Arith[T] | Param) -> BinOp:
        """`expr < x`."""
        return BinOp("<", self, other)

    def __le__(self, other: T | _Comparable[T] | Arith[T] | Param) -> BinOp:
        """`expr <= x`."""
        return BinOp("<=", self, other)

    def __gt__(self, other: T | _Comparable[T] | Arith[T] | Param) -> BinOp:
        """`expr > x`."""
        return BinOp(">", self, other)

    def __ge__(self, other: T | _Comparable[T] | Arith[T] | Param) -> BinOp:
        """`expr >= x`."""
        return BinOp(">=", self, other)

    def like(self: _Comparable[str], other: str | Param, escape: str | None = None) -> BinOp:
        """SQL `LIKE`. `escape` is one character that makes `%` or `_` literal after it."""
        return BinOp("LIKE", self, other, escape)

    def ilike(self: _Comparable[str], other: str | Param, escape: str | None = None) -> BinOp:
        """SQL `ILIKE` (case-insensitive). `escape` works as in `like`."""
        return BinOp("ILIKE", self, other, escape)

    def is_null(self) -> IsNull:
        """SQL `IS NULL`."""
        return IsNull(self, negate=False)

    def is_not_null(self) -> IsNull:
        """SQL `IS NOT NULL`."""
        return IsNull(self, negate=True)

    def in_(self, values: Sequence[T] | Param | SelectColumns[tuple[T]]) -> InAny | InSub:
        """SQL `= ANY($n)`; pass a `param(...)` or a list of values.

        Pass a one-column query, such as `select(Note).columns(c.user_id)`,
        to get `IN (SELECT ...)`. Use `~` for `NOT IN`.
        """
        if _is_query(values):
            return InSub(self, values)
        return InAny(self, values)  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]

    def asc(self) -> Order:
        """Sort ascending."""
        return Order(self, False)

    def desc(self) -> Order:
        """Sort descending."""
        return Order(self, True)


class Column(_Comparable[T], _ArithOps[T]):
    """A column of a table, usable in comparisons."""

    __slots__ = ("table", "name", "ref")

    def __init__(self, table: TableMeta, name: str, ref: str | None = None) -> None:
        """Bind to `table` and the column `name`.

        `ref` is the name the query uses for the table: the table's own name,
        or an alias made with `alias()`.
        """
        self.table = table
        self.name = name
        self.ref = table.name if ref is None else ref

    def compile(self, ctx: ParamCollector) -> str:
        """Return `"table"."column"`."""
        return f"{quote_ident(self.ref)}.{quote_ident(self.name)}"

    def __hash__(self) -> int:
        """Hash by table reference and name, so columns work as dict keys."""
        return hash((self.ref, self.name))

    def count(self) -> Aggregate[int]:
        """SQL `count(col)`: the number of rows where the column is not null."""
        return Aggregate("count", self)

    def sum(self) -> Aggregate[T | None]:
        """SQL `sum(col)`; `None` when there are no rows to add."""
        return Aggregate("sum", self)

    def avg(self) -> Aggregate[float | None]:
        """SQL `avg(col)` as a float; `None` when there are no rows."""
        return Aggregate("avg", self)

    def min(self) -> Aggregate[T | None]:
        """SQL `min(col)`; `None` when there are no rows."""
        return Aggregate("min", self)

    def max(self) -> Aggregate[T | None]:
        """SQL `max(col)`; `None` when there are no rows."""
        return Aggregate("max", self)


class Aggregate(Expr, Generic[T]):
    """An aggregate such as `count(*)` or `sum(col)`.

    `kind` is `"count"`, `"sum"`, `"avg"`, `"min"` or `"max"`. `column` is the
    source column, or `None` for `count(*)`. It can be compared, to filter
    groups, and sorted with `.asc()` and `.desc()`.
    """

    __slots__ = ("kind", "column")
    __hash__ = Expr.__hash__

    def __init__(self, kind: str, column: Column[Any] | None) -> None:
        """Build the aggregate `kind` over `column` (`None` means `*`)."""
        self.kind = kind
        self.column = column

    def compile(self, ctx: ParamCollector) -> str:
        """Return `count(*)`, `sum("t"."c")`, ...; Postgres casts `avg` to float."""
        arg = "*" if self.column is None else self.column.compile(ctx)
        text = f"{self.kind}({arg})"
        if self.kind == "avg" and ctx.dialect.name == "postgres":
            return f"CAST({text} AS DOUBLE PRECISION)"
        return text

    def __eq__(self, other: T | Aggregate[T] | Param | None) -> Expr:  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        """`agg == x` is SQL `=`; `agg == None` is `IS NULL`."""
        if other is None:
            return IsNull(self, negate=False)
        return BinOp("=", self, other)

    def __ne__(self, other: T | Aggregate[T] | Param | None) -> Expr:  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        """`agg != x` is SQL `<>`; `agg != None` is `IS NOT NULL`."""
        if other is None:
            return IsNull(self, negate=True)
        return BinOp("<>", self, other)

    def __lt__(self, other: T | Aggregate[T] | Param) -> BinOp:
        """`agg < x`."""
        return BinOp("<", self, other)

    def __le__(self, other: T | Aggregate[T] | Param) -> BinOp:
        """`agg <= x`."""
        return BinOp("<=", self, other)

    def __gt__(self, other: T | Aggregate[T] | Param) -> BinOp:
        """`agg > x`."""
        return BinOp(">", self, other)

    def __ge__(self, other: T | Aggregate[T] | Param) -> BinOp:
        """`agg >= x`."""
        return BinOp(">=", self, other)

    def asc(self) -> Order:
        """Sort ascending."""
        return Order(self, False)

    def desc(self) -> Order:
        """Sort descending."""
        return Order(self, True)


class Arith(Expr, _ArithOps[T]):
    """An arithmetic expression such as `cols(Account).balance - 10`.

    It can be compared, sorted with `.asc()` and `.desc()`, and combined with
    more arithmetic. `columns` lists the columns it uses and `py_type` is the
    Python type of its result (`int`, `float`, `Decimal`, or `datetime` or `date`
    for a column shifted by a `timedelta`), `None` if unknown.
    """

    __slots__ = ("op", "left", "right", "py_type")
    __hash__ = Expr.__hash__

    def __init__(self, op: str, left: Any, right: Any) -> None:
        """Build `left op right`, refusing operands that are not numbers."""
        if op not in _ARITH_OPS:
            raise KorbaseError(f"unknown arithmetic operator {op!r}")
        self.op = op
        self.left = left
        self.right = right
        if _temporal_of(left) is not None or _temporal_of(right) is not None:
            self.py_type = _temporal_result(op, left, right)
            return
        left_type, right_type = _operand_type(left), _operand_type(right)
        if isinstance(left, Param):
            left_type = right_type
        elif isinstance(right, Param):
            right_type = left_type
        self.py_type = _result_type(op, left_type, right_type)

    @property
    def columns(self) -> tuple[Column[Any], ...]:
        """The columns this expression reads, in order."""
        found: list[Column[Any]] = []
        for side in (self.left, self.right):
            if isinstance(side, Column):
                found.append(side)
            elif isinstance(side, Arith):
                found.extend(side.columns)
        return tuple(found)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `(left op right)`, always parenthesised."""
        if self.py_type in (datetime, date):
            return _temporal_sql(self, ctx)
        left = _arith_sql(self.left, ctx, _operand_type(self.right))
        return f"({left} {self.op} {_arith_sql(self.right, ctx, _operand_type(self.left))})"

    def __eq__(self, other: T | Arith[T] | Param | None) -> Expr:  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        """`expr == x` is SQL `=`; `expr == None` is `IS NULL`."""
        if other is None:
            return IsNull(self, negate=False)
        return BinOp("=", self, other)

    def __ne__(self, other: T | Arith[T] | Param | None) -> Expr:  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        """`expr != x` is SQL `<>`; `expr != None` is `IS NOT NULL`."""
        if other is None:
            return IsNull(self, negate=True)
        return BinOp("<>", self, other)

    def __lt__(self, other: T | Arith[T] | Param) -> BinOp:
        """`expr < x`."""
        return BinOp("<", self, other)

    def __le__(self, other: T | Arith[T] | Param) -> BinOp:
        """`expr <= x`."""
        return BinOp("<=", self, other)

    def __gt__(self, other: T | Arith[T] | Param) -> BinOp:
        """`expr > x`."""
        return BinOp(">", self, other)

    def __ge__(self, other: T | Arith[T] | Param) -> BinOp:
        """`expr >= x`."""
        return BinOp(">=", self, other)

    def asc(self) -> Order:
        """Sort ascending."""
        return Order(self, False)

    def desc(self) -> Order:
        """Sort descending."""
        return Order(self, True)


_FUNC_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SQLITE_NOW = "strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now')"


class Scalar(_Comparable[T], _ArithOps[T]):
    """A SQL expression that gives one value of Python type `T`, such as `lower(col)`.

    It can be compared, matched with `like`, tested with `is_null` and `in_`,
    and sorted with `.asc()` and `.desc()`, like a column. `py_type` is the
    Python type of its result, `None` if unknown.
    """

    __slots__ = ("py_type",)

    def __init__(self, py_type: Any = None) -> None:
        """Remember the Python type of the result."""
        self.py_type = py_type


class ScalarSub(Scalar[T]):
    """`(SELECT ...)` used as one value; build it with `query.scalar()`."""

    __slots__ = ("query",)

    def __init__(self, query: Any, py_type: Any = None) -> None:
        """Wrap a one-column query; `py_type` is the type of its column."""
        super().__init__(py_type)
        self.query = check_subquery(query)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `(SELECT ...)`."""
        return f"({_subquery_sql(self.query, ctx)})"


class Func(Scalar[T]):
    """A call to a SQL function: `func("abs", col)` gives `abs("t"."col")`.

    Arguments can be columns, other scalars, params or plain values. Plain
    values are sent as bound parameters, never written into the SQL text.
    """

    __slots__ = ("name", "args")

    def __init__(self, name: str, args: Sequence[Any], py_type: Any = None) -> None:
        """Build `name(args)`; `name` must be a plain SQL identifier."""
        if not isinstance(name, str) or not _FUNC_NAME.fullmatch(name):
            raise KorbaseError(f"invalid function name {name!r}: use letters, digits and underscores only")
        super().__init__(py_type)
        self.name = name
        self.args = tuple(_operand(a) for a in args)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `name(arg, ...)`, plain values as placeholders."""
        return f"{self.name}({', '.join(_sql(a, ctx) for a in self.args)})"


class _Now(Scalar[datetime]):
    """The current time, written the same way on both databases."""

    __slots__ = ()

    def __init__(self) -> None:
        """Build `now()`, a `datetime` result."""
        super().__init__(datetime)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `now()` on Postgres, the matching UTC text on SQLite."""
        return _SQLITE_NOW if ctx.dialect.name == "sqlite" else "now()"


def _scalar_type(node: Any) -> Any:
    """Return the Python type of an operand, `None` when unknown."""
    if isinstance(node, Column):
        meta = next((m for m in node.table.columns if m.name == node.name), None)
        return _unwrap_number(meta.python_type) if meta else None
    if isinstance(node, Scalar):
        return node.py_type
    return None if node is None or isinstance(node, (Expr, Param, Value)) else type(node)


def func(name: str, *args: Any, type: type[T] | None = None) -> Scalar[T]:  # noqa: A002
    """Call the SQL function `name` and say what Python type it returns.

    `func("abs", cols(Account).balance, type=int)` gives `abs("accounts"."balance")`.
    `name` may hold only letters, digits and underscores, otherwise
    `KorbaseError` is raised. Arguments are columns, scalars, params or
    plain values; plain values are bound parameters.
    """
    return Func(name, args, type)


@overload
def coalesce(a: Column[T1] | Scalar[T1], b: Column[T2] | Scalar[T2], /) -> Scalar[T1 | T2]: ...
@overload
def coalesce(a: Column[T | None] | Scalar[T | None], b: T, /) -> Scalar[T]: ...
@overload
def coalesce(a: Column[T] | Scalar[T], b: T, /) -> Scalar[T]: ...
def coalesce(*args: Any) -> Scalar[Any]:
    """SQL `coalesce(a, b, ...)`: the first argument that is not null.

    The result type is the type of the first argument that has a known type.
    """
    types = (_scalar_type(a) for a in args)
    return Func("coalesce", args, next((t for t in types if t is not None), None))


class Case(Scalar[T]):
    """A `CASE WHEN ... THEN ... [ELSE ...] END` expression; build it with `case()`."""

    __slots__ = ("branches", "else_")

    def __init__(self, branches: Sequence[tuple[Any, Any]], else_: Any, py_type: Any = None) -> None:
        """Keep the `(condition, value)` pairs and the optional `else_` value."""
        super().__init__(py_type)
        self.branches = tuple((cond, _operand(value)) for cond, value in branches)
        self.else_ = None if else_ is None else _operand(else_)

    def compile(self, ctx: ParamCollector) -> str:
        """Return the `CASE` text, plain values as placeholders."""
        parts = ["CASE"]
        for cond, value in self.branches:
            parts.append(f"WHEN {_sql(cond, ctx)} THEN {_sql(value, ctx)}")
        if self.else_ is not None:
            parts.append(f"ELSE {_sql(self.else_, ctx)}")
        return " ".join([*parts, "END"])


def _check_branch(branch: Any) -> tuple[Any, Any]:
    """Return a `(condition, value)` pair, or raise `KorbaseError` if it is not one."""
    if not isinstance(branch, tuple) or len(branch) != 2:
        raise KorbaseError("each case() branch must be a (condition, value) tuple")
    cond = branch[0]
    if not isinstance(cond, (BinOp, IsNull, InAny, InSub, Exists, And, Or, Not)):
        raise KorbaseError("a case() condition must be a condition such as cols(User).age < 18")
    return branch


def case(
    *branches: tuple[Expr, T | _Comparable[T] | Param], else_: T | _Comparable[T] | Param | None = None
) -> Scalar[T]:
    """SQL `CASE WHEN cond THEN value ... [ELSE else_] END`.

    `case((c.age < 18, "minor"), else_="adult")` gives `"minor"` for the
    first condition that holds, else `"adult"`. Values are columns, scalars,
    params or plain values (bound parameters). Without `else_`, the result
    is NULL when no condition holds. The result type is the type of the
    first value. It needs at least one branch and each condition must be a
    condition, otherwise `KorbaseError` is raised.
    """
    if not branches:
        raise KorbaseError("case() needs at least one (condition, value) branch")
    checked = [_check_branch(b) for b in branches]
    return Case(checked, else_, _scalar_type(checked[0][1]))


def lower(value: _Comparable[str] | _Comparable[str | None] | str | Param) -> Scalar[str]:
    """SQL `lower(x)`: the text in lower case."""
    return Func("lower", (value,), str)


def upper(value: _Comparable[str] | _Comparable[str | None] | str | Param) -> Scalar[str]:
    """SQL `upper(x)`: the text in upper case."""
    return Func("upper", (value,), str)


def length(value: _Comparable[str] | _Comparable[str | None] | str | Param) -> Scalar[int]:
    """SQL `length(x)`: the number of characters in the text."""
    return Func("length", (value,), int)


def now() -> Scalar[datetime]:
    """The current UTC date and time, from the database clock.

    On SQLite it is written as the same text korbase stores for aware datetimes.
    """
    return _Now()


def count() -> Aggregate[int]:
    """SQL `count(*)`: the number of rows in each group."""
    return Aggregate("count", None)


class BinOp(Expr):
    """A binary operator such as `=` or `LIKE`."""

    __slots__ = ("op", "left", "right", "escape")

    def __init__(self, op: str, left: Any, right: Any, escape: str | None = None) -> None:
        """Build `left op right`; `escape` is the `LIKE` escape character, one character."""
        if escape is not None and (not isinstance(escape, str) or len(escape) != 1):
            raise KorbaseError(f"escape must be a single character, got {escape!r}")
        self.op = op
        self.left = left
        self.right = right
        self.escape = escape

    def compile(self, ctx: ParamCollector) -> str:
        """Return `left op right`, right side as a placeholder."""
        eq = self.op in ("=", "<>")
        op = self.op
        if op in ("LIKE", "ILIKE"):
            op = ctx.dialect.like_op(op == "ILIKE")
        text = f"{_sql(self.left, ctx, eq)} {op} {_sql(self.right, ctx, eq)}"
        if self.escape is not None:
            text += " ESCAPE '" + self.escape.replace("'", "''") + "'"
        return text


class IsNull(Expr):
    """`IS NULL` or `IS NOT NULL`."""

    __slots__ = ("column", "negate")

    def __init__(self, column: Expr, negate: bool) -> None:
        """Test `column` for null."""
        self.column = column
        self.negate = negate

    def compile(self, ctx: ParamCollector) -> str:
        """Return `col IS [NOT] NULL`."""
        return f"{self.column.compile(ctx)} IS {'NOT ' if self.negate else ''}NULL"


class InAny(Expr):
    """`col = ANY($n)`, the array form of `IN`."""

    __slots__ = ("column", "values")

    def __init__(self, column: Expr, values: Any) -> None:
        """Match `column` against a param or a list of values."""
        self.column = column
        self.values = values if isinstance(values, Param) else Value(list(values))

    def compile(self, ctx: ParamCollector) -> str:
        """Return `col = ANY($n)` (Postgres) or the `json_each` form (SQLite)."""
        return ctx.dialect.any_of(self.column.compile(ctx), ctx.add(self.values, True))


def _is_query(value: Any) -> bool:
    """Tell whether `value` is a query builder (imported late: `_query` imports this module)."""
    from korbase._query import _Query

    return isinstance(value, _Query)


def check_subquery(query: Any, one_column: bool = True) -> Any:
    """Return `query` if it can be used inside an expression, else raise `KorbaseError`.

    With `one_column`, it must be a `columns(...)` query of exactly one item.
    """
    from korbase._query import SelectColumns, _Ordered

    if one_column and not (isinstance(query, SelectColumns) and len(query._columns) == 1):
        raise KorbaseError("a subquery here must select exactly one column: use .columns(one_column)")
    if not isinstance(query, _Ordered):
        raise KorbaseError("a subquery must be a select(...) query")
    return query


def _subquery_sql(query: Any, ctx: ParamCollector) -> str:
    """Compile `query` into the outer `ctx`, so placeholders keep counting and outer tables stay visible."""
    outer = ctx.visible
    try:
        return query._build(ctx)
    finally:
        ctx.visible = outer


class InSub(Expr):
    """`col IN (SELECT ...)`."""

    __slots__ = ("column", "query")

    def __init__(self, column: Expr, query: Any) -> None:
        """Match `column` against the rows of a one-column query."""
        self.column = column
        self.query = check_subquery(query)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `col IN (SELECT ...)`."""
        return f"{self.column.compile(ctx)} IN ({_subquery_sql(self.query, ctx)})"


class Exists(Expr):
    """`EXISTS (SELECT ...)`; build it with `exists()`."""

    __slots__ = ("query",)

    def __init__(self, query: Any) -> None:
        """Test whether `query` gives at least one row."""
        self.query = check_subquery(query, one_column=False)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `EXISTS (SELECT ...)`."""
        return f"EXISTS ({_subquery_sql(self.query, ctx)})"


def exists(query: Any) -> Exists:
    """SQL `EXISTS (SELECT ...)`: true when `query` gives at least one row.

    Columns of the enclosing query may be used inside `query` (a correlated
    subquery). Combine it with `~`, `&` and `|`, and use it in `where()`.
    """
    return Exists(query)


class And(Expr):
    """Both sides must hold."""

    __slots__ = ("left", "right")

    def __init__(self, left: Any, right: Any) -> None:
        """Build `left AND right`."""
        self.left = _condition(left)
        self.right = _condition(right)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `(left AND right)`."""
        return f"({_sql(self.left, ctx)} AND {_sql(self.right, ctx)})"


class Or(Expr):
    """At least one side must hold."""

    __slots__ = ("left", "right")

    def __init__(self, left: Any, right: Any) -> None:
        """Build `left OR right`."""
        self.left = _condition(left)
        self.right = _condition(right)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `(left OR right)`."""
        return f"({_sql(self.left, ctx)} OR {_sql(self.right, ctx)})"


class Not(Expr):
    """Negates an expression."""

    __slots__ = ("inner",)

    def __init__(self, inner: Any) -> None:
        """Build `NOT inner`."""
        self.inner = _condition(inner)

    def compile(self, ctx: ParamCollector) -> str:
        """Return `(NOT inner)`."""
        return f"(NOT {_sql(self.inner, ctx)})"


class RelRef(Generic[M]):
    """A reference to a relation field, used by `.load`."""

    __slots__ = ("table", "rel")

    def __init__(self, table: TableMeta, rel: RelMeta) -> None:
        """Bind to `table` and its relation `rel`."""
        self.table = table
        self.rel = rel


class Cols(Generic[T]):
    """Attribute access to a model's columns: `cols(User).name`."""

    def __init__(self, meta: TableMeta, ref: str | None = None) -> None:
        """Index the columns and relations of `meta`, bound to the reference `ref`."""
        self._meta = meta
        self._items: dict[str, Union[Column[Any], RelRef[Any]]] = {}
        for c in meta.columns:
            self._items[c.name] = Column(meta, c.name, ref)
        for r in meta.relations:
            self._items[r.name] = RelRef(meta, r)

    def __getattr__(self, name: str) -> Any:
        """Return the column or relation `name`, or raise `KorbaseError`."""
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return self._items[name]
        except KeyError:
            raise KorbaseError(f"table {self._meta.name!r} has no column {name!r}") from None


_COLS: dict[type, Cols[Any]] = {}
_ALIAS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class Aliased(Generic[T]):
    """A model under another name in a query, made by `alias(Model, "f2")`.

    `cols(alias)` gives the model's columns written as `"f2"."col"`.
    """

    __slots__ = ("model", "name", "meta", "_cols")

    def __init__(self, model: type[T], name: str) -> None:
        """Alias the `@table` model `model` as `name`."""
        self.model = model
        self.name = name
        self.meta = table_meta(model)
        self._cols: Cols[Any] = Cols(self.meta, name)


def alias(model: type[T], name: str) -> Aliased[T]:
    """Return `model` under the table alias `name`, for self-joins and subqueries.

    `name` may hold only letters, digits and underscores and must not start
    with a digit, otherwise `KorbaseError` is raised.
    """
    if not isinstance(name, str) or _ALIAS.fullmatch(name) is None:
        raise KorbaseError(f"invalid table alias: {name!r}")
    return Aliased(model, name)


def cols(model: Any) -> Cols[Any]:
    """Return the `Cols` of a `@table` model (cached) or of an `alias()` of one."""
    if isinstance(model, Aliased):
        return model._cols
    found = _COLS.get(model)
    if found is None:
        found = _COLS[model] = Cols(table_meta(model))
    return found


_EXCLUDED: dict[type, Cols[Any]] = {}


def excluded(model: Any) -> Cols[Any]:
    """Return the columns of the row an upsert tried to insert, for `.set(...)`.

    They are written `"excluded"."col"`, typed like `cols(model)`.
    """
    found = _EXCLUDED.get(model)
    if found is None:
        found = _EXCLUDED[model] = Cols(table_meta(model), "excluded")
    return found


def compile_expr(expr: Any, ctx: ParamCollector) -> str:
    """Compile an expression, order or operand to SQL, collecting params."""
    if isinstance(expr, Order):
        return expr.compile(ctx)
    return _sql(expr, ctx)
