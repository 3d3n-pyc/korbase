"""The korpg backend: a `Conn` over one korpg connection."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from types import CoroutineType
from typing import Any, ParamSpec, TypeVar

from korbase._backend import M, Pool, RowBuilder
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

__all__ = ["KorpgBackend", "KorpgConn"]

_CLOSE_TIMEOUT = 10.0  # seconds `close()` waits for borrowed connections before closing them
_MAX_SIZE = 10  # same default as asyncpg's pool

_P = ParamSpec("_P")
_T = TypeVar("_T")

_INTEGRITY = {
    "23505": UniqueViolation,
    "23503": ForeignKeyViolation,
    "23502": NotNullViolation,
    "23514": CheckViolation,
}


def _translate_server(exc: Any) -> DatabaseError:
    """Return the Korbase error for an error the server reported.

    The message is the server's main message only: `exc.detail` can hold row
    values, so it stays on `__cause__`.
    """
    message = str(exc.message)
    state = exc.sqlstate or ""
    constraint = exc.constraint_name
    if state in _INTEGRITY:
        return _INTEGRITY[state](message, constraint=constraint)
    if state.startswith("23"):
        return IntegrityError(message, constraint=constraint)
    if state in ("55P03", "40P01"):
        return DatabaseBusy(message)
    if state.startswith("08"):
        return ConnectionFailed(message)
    return DatabaseError(message, constraint=constraint)


def _translate(exc: Exception) -> DatabaseError | None:
    """Return the Korbase error for a korpg or network error, or `None` to leave it alone."""
    import korpg

    if isinstance(exc, korpg.PostgresError):
        return _translate_server(exc)
    message = str(exc.args[0]) if exc.args else str(exc)
    if isinstance(exc, (korpg.ConnectionClosedError, korpg.AuthenticationError, korpg.ProtocolError)):
        return ConnectionFailed(message)
    if isinstance(exc, korpg.InterfaceError):
        return DatabaseError(message)
    if isinstance(exc, asyncio.TimeoutError):
        return ConnectionFailed("the operation timed out")
    if isinstance(exc, OSError):
        return ConnectionFailed(message)
    return None


def _row_error(exc: Exception) -> Exception | None:
    """Return the error raised while building a row, which korpg wraps in an `InterfaceError`."""
    import korpg

    cause = exc.__cause__
    if type(exc) is korpg.InterfaceError and cause is not None and not type(cause).__module__.startswith("korpg"):
        return cause if isinstance(cause, Exception) else None
    return None


def _translated(fn: Callable[_P, CoroutineType[Any, Any, _T]]) -> Callable[_P, CoroutineType[Any, Any, _T]]:
    """Re-raise korpg errors from the async function `fn` as Korbase errors."""

    @functools.wraps(fn)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        """Call `fn`; translate errors only on the failure path."""
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            row_error = _row_error(exc)
            if row_error is not None:
                raise row_error from None
            err = _translate(exc)
            if err is None:
                raise
            raise err from exc

    return wrapper


class KorpgConn:
    """A `Conn` over one korpg connection."""

    def __init__(self, conn: Any) -> None:
        """Wrap a korpg connection."""
        self._conn = conn

    @_translated
    async def fetch(self, sql: str, args: Sequence[object], builder: RowBuilder[M]) -> list[M]:
        """Run `sql` and build one model per row."""
        return await self._conn.fetch(sql, *args, row_type=lambda *row: builder(row))

    @_translated
    async def fetchrow(self, sql: str, args: Sequence[object], builder: RowBuilder[M]) -> M | None:
        """Run `sql` and build the first row, or return `None`."""
        return await self._conn.fetchrow(sql, *args, row_type=lambda *row: builder(row))

    @_translated
    async def fetch_columns(self, sql: str, args: Sequence[object]) -> tuple[Sequence[str], list[Sequence[object]]]:
        """Run `sql`; return the column names and the rows as tuples."""
        return await self._conn.fetch_columns(sql, *args)

    @_translated
    async def execute(self, sql: str, args: Sequence[object]) -> str:
        """Run `sql` and return the status tag."""
        return await self._conn.execute(sql, *args)

    @_translated
    async def execute_script(self, sql: str) -> None:
        """Run a multi-statement SQL text with the simple protocol."""
        await self._conn.execute_script(sql)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Open a transaction, or a savepoint when one is already open.

        Only korpg's own errors are translated; the body's exceptions pass through.
        """
        tx = self._conn.transaction()
        await _tx_step(tx.__aenter__)
        try:
            yield
        except BaseException as body:
            await _tx_step(tx.__aexit__, type(body), body, body.__traceback__)
            raise
        await _tx_step(tx.__aexit__, None, None, None)


async def _tx_step(step: Callable[..., Awaitable[Any]], *args: Any) -> None:
    """Run one korpg transaction command; its errors become Korbase errors."""
    try:
        await step(*args)
    except Exception as exc:
        err = _translate(exc)
        if err is None:
            raise
        raise err from exc


class _KorpgPool:
    """A `Pool` over a korpg pool; errors become Korbase errors."""

    def __init__(self, pool: Any) -> None:
        """Wrap a korpg pool."""
        self._pool = pool
        self._closed = False

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[KorpgConn]:
        """Borrow a connection; wait when all of them are busy."""
        if self._closed:
            raise ConnectionFailed("the pool is closed")
        async with AsyncExitStack() as stack:
            yield KorpgConn(await self._enter(stack))

    @_translated
    async def _enter(self, stack: AsyncExitStack[bool | None]) -> Any:
        """Borrow a korpg connection and register its release on `stack`."""
        return await stack.enter_async_context(self._pool.acquire())

    async def close(self) -> None:
        """Close the pool; close connections still borrowed after ten seconds."""
        self._closed = True
        await self._pool.close(_CLOSE_TIMEOUT)


class KorpgBackend:
    """Backend on `korpg`. Install `korbase[korpg]` to use it."""

    @_translated
    async def connect(self, dsn: str, **opts: Any) -> Pool:
        """Create a pool; `max_size` sets its size, the other `opts` go to `korpg.connect`."""
        try:
            import korpg
        except ImportError:
            raise KorbaseError("korpg is not installed: install `korbase[korpg]`") from None
        max_size = opts.pop("max_size", _MAX_SIZE)
        opts.pop("min_size", None)  # connections are opened lazily
        if not isinstance(max_size, int) or max_size < 1:
            raise KorbaseError("max_size must be a positive integer")
        return _KorpgPool(await korpg.create_pool(dsn.replace("+korpg:", ":", 1), max_size=max_size, **opts))
