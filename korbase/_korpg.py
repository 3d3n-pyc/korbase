"""The korpg backend: a `Conn` over one korpg connection."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager, suppress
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


def _translated(fn: Callable[_P, CoroutineType[Any, Any, _T]]) -> Callable[_P, CoroutineType[Any, Any, _T]]:
    """Re-raise korpg errors from the async function `fn` as Korbase errors."""

    @functools.wraps(fn)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        """Call `fn`; translate errors only on the failure path."""
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            err = _translate(exc)
            if err is None:
                raise
            raise err from exc

    return wrapper


class _Transaction:
    """A transaction on one connection: `BEGIN` at the top, `SAVEPOINT` when nested."""

    def __init__(self, conn: KorpgConn) -> None:
        """Remember the connection; nothing runs until `async with`."""
        self._conn = conn
        self._savepoint: str | None = None

    @_translated
    async def __aenter__(self) -> None:
        """Start the transaction, or a savepoint inside one."""
        conn = self._conn
        if conn._depth == 0:
            await conn._conn.execute("BEGIN")
        else:
            self._savepoint = f"korbase_sp_{conn._depth}"
            await conn._conn.execute(f"SAVEPOINT {self._savepoint}")
        conn._depth += 1

    async def __aexit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> None:
        """Commit, or roll back when the body raised; a body error is never masked."""
        self._conn._depth -= 1
        try:
            await self._finish(exc is None)
        except Exception as end_exc:
            if exc is not None:
                return
            err = _translate(end_exc)
            if err is None:
                raise
            raise err from end_exc

    async def _finish(self, commit: bool) -> None:
        """Run the `COMMIT`, `ROLLBACK`, `RELEASE` or `ROLLBACK TO` that ends this level."""
        run = self._conn._conn.execute
        if self._savepoint is None:
            await run("COMMIT" if commit else "ROLLBACK")
        elif commit:
            await run(f"RELEASE SAVEPOINT {self._savepoint}")
        else:
            await run(f"ROLLBACK TO SAVEPOINT {self._savepoint}")


class KorpgConn:
    """A `Conn` over one korpg connection."""

    def __init__(self, conn: Any) -> None:
        """Wrap a korpg connection."""
        self._conn = conn
        self._depth = 0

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
        """Run `sql`; return the column names and the rows as tuples.

        korpg does not expose column names, so this reads them from the
        row description of the answer through its internal round trip.
        """
        from korpg import _connection

        args = tuple(args)
        messages, retry = await self._conn._attempt(sql, args, None)
        if retry:
            messages, _ = await self._conn._attempt(sql, args, None)
        rows, _ = _connection._collect(messages)
        names = next((tuple(n for n, _ in p) for kind, p in messages if kind == _connection._core.ROWDESC), ())
        return list(names), rows

    @_translated
    async def execute(self, sql: str, args: Sequence[object]) -> str:
        """Run `sql` and return the status tag."""
        return await self._conn.execute(sql, *args)

    @_translated
    async def execute_script(self, sql: str) -> None:
        """Run a multi-statement SQL text with the simple protocol."""
        await self._conn.execute_script(sql)

    def transaction(self) -> AbstractAsyncContextManager[None]:
        """Open a transaction, or a savepoint when one is already open."""
        return _Transaction(self)


class _KorpgPool:
    """A `Pool` of lazily opened korpg connections, at most `max_size` at once."""

    def __init__(self, dsn: str, max_size: int, opts: dict[str, Any]) -> None:
        """Remember how to open connections; none is opened yet."""
        self._dsn = dsn
        self._opts = opts
        self._slots = asyncio.Semaphore(max_size)
        self._idle: list[KorpgConn] = []
        self._busy: set[KorpgConn] = set()
        self._idle_again = asyncio.Event()
        self._idle_again.set()
        self._closed = False

    def acquire(self) -> AbstractAsyncContextManager[KorpgConn]:
        """Borrow a connection; wait when all of them are busy."""
        return _Acquire(self)

    async def _take(self) -> KorpgConn:
        """Wait for a free slot, then reuse an idle connection or open a new one."""
        if self._closed:
            raise ConnectionFailed("the pool is closed")
        await self._slots.acquire()
        try:
            if self._closed:
                raise ConnectionFailed("the pool is closed")
            conn = self._idle.pop() if self._idle else await self._open()
        except BaseException:
            self._slots.release()
            raise
        self._busy.add(conn)
        self._idle_again.clear()
        return conn

    async def _open(self) -> KorpgConn:
        """Open one new connection."""
        import korpg

        return KorpgConn(await korpg.connect(self._dsn, **self._opts))

    async def _give_back(self, conn: KorpgConn, drop: bool) -> None:
        """Return `conn` to the pool, or close it when it cannot be reused."""
        self._busy.discard(conn)
        reusable = not (drop or self._closed or conn._depth or conn._conn.is_closed())
        if reusable:
            self._idle.append(conn)
        if not self._busy:
            self._idle_again.set()
        self._slots.release()
        if not reusable:
            await _close_quietly(conn)

    async def close(self) -> None:
        """Close the pool; close connections still borrowed after ten seconds."""
        self._closed = True
        idle, self._idle = self._idle, []
        for conn in idle:
            await _close_quietly(conn)
        try:
            await asyncio.wait_for(self._idle_again.wait(), _CLOSE_TIMEOUT)
        except asyncio.TimeoutError:
            for conn in list(self._busy):
                await _close_quietly(conn)


async def _close_quietly(conn: KorpgConn) -> None:
    """Close a connection, ignoring errors: it is being thrown away."""
    with suppress(Exception):
        await conn._conn.close()


class _Acquire:
    """Async context manager that yields a pooled connection."""

    def __init__(self, pool: _KorpgPool) -> None:
        """Remember the pool to borrow from."""
        self._pool = pool
        self._conn: KorpgConn | None = None

    @_translated
    async def __aenter__(self) -> KorpgConn:
        """Borrow a connection."""
        self._conn = await self._pool._take()
        return self._conn

    async def __aexit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> None:
        """Give the connection back; one cancelled mid-query is closed, never reused."""
        conn, self._conn = self._conn, None
        if conn is not None:
            cancelled = exc is not None and not isinstance(exc, Exception)
            await self._pool._give_back(conn, cancelled)


class KorpgBackend:
    """Backend on `korpg`. Install `korbase[korpg]` to use it."""

    @_translated
    async def connect(self, dsn: str, **opts: Any) -> Pool:
        """Create a pool; `max_size` sets its size, the other `opts` go to `korpg.connect`."""
        try:
            import korpg  # noqa: F401
        except ImportError:
            raise KorbaseError("korpg is not installed: install `korbase[korpg]`") from None
        max_size = opts.pop("max_size", _MAX_SIZE)
        opts.pop("min_size", None)  # connections are opened lazily
        if not isinstance(max_size, int) or max_size < 1:
            raise KorbaseError("max_size must be a positive integer")
        return _KorpgPool(dsn.replace("+korpg:", ":", 1), max_size, opts)  # type: ignore[return-value]
