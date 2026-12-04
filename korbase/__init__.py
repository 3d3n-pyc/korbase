"""Async ORM for Postgres and SQLite, built the Korvex way.

@table("users")
class User(msgspec.Struct):
    id: Annotated[int, PK()]
    name: str

db = await Database.connect(dsn)
users = await db.run(select(User).where(cols(User).name == param("n")), n="Ada")
"""

from __future__ import annotations

from importlib.metadata import version

from korbase._backend import Backend
from korbase._cte import Cte, cte, recursive
from korbase._db import Database, Transaction
from korbase._errors import (
    CheckViolation,
    ConnectionFailed,
    DatabaseBusy,
    DatabaseError,
    ForeignKeyViolation,
    IntegrityError,
    KorbaseError,
    NotNullViolation,
    UniqueViolation,
)
from korbase._expr import (
    Aggregate,
    Aliased,
    Column,
    Expr,
    Param,
    RelRef,
    Scalar,
    alias,
    case,
    coalesce,
    cols,
    count,
    excluded,
    exists,
    func,
    length,
    lower,
    now,
    param,
    upper,
)
from korbase._meta import FK, PK, Default, Index, Rel, SqlType, Unique, table
from korbase._query import delete, insert, select, update, upsert

__all__ = [
    "table",
    "PK",
    "FK",
    "Unique",
    "Default",
    "SqlType",
    "Index",
    "Rel",
    "Column",
    "Aggregate",
    "Expr",
    "Param",
    "RelRef",
    "cols",
    "excluded",
    "alias",
    "Aliased",
    "Cte",
    "recursive",
    "cte",
    "param",
    "count",
    "exists",
    "Scalar",
    "func",
    "coalesce",
    "lower",
    "upper",
    "length",
    "now",
    "case",
    "select",
    "insert",
    "update",
    "delete",
    "upsert",
    "Database",
    "Transaction",
    "KorbaseError",
    "DatabaseError",
    "IntegrityError",
    "UniqueViolation",
    "ForeignKeyViolation",
    "NotNullViolation",
    "CheckViolation",
    "DatabaseBusy",
    "ConnectionFailed",
    "Backend",
    "__version__",
]

__version__: str = version("korbase")
