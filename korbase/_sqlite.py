"""The SQLite backend, on the standard library `sqlite3` module."""

from __future__ import annotations

import asyncio
import contextlib
import queue
import re
import sqlite3
import sys
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, TypeVar

from korbase._backend import M, Pool, RowBuilder
from korbase._dialect import SQLITE
from korbase._errors import (
    CheckViolation,
    ConnectionFailed,
    DatabaseBusy,
    DatabaseError,
    ForeignKeyViolation,
    IntegrityError,
    NotNullViolation,
    UniqueViolation,
)
from korbase._ident import KorbaseError

__all__ = ["SqliteBackend"]

T = TypeVar("T")
_MIN_VERSION = (3, 35)
# Python 3.12+ controls transactions with `autocommit`; the legacy
# `isolation_level` is ignored once its default changes. 3.10/3.11 lack it.
_CONNECT_KWARGS: dict[str, Any] = {"autocommit": True} if sys.version_info >= (3, 12) else {"isolation_level": None}
_MEMORY = ":memory:"
_ABORTED = "the transaction was rolled back after a cancelled query"


def _closed_error() -> DatabaseError:
    """Return the error for a use after `close()`."""
    return DatabaseError("the database is closed")


def _parse_dsn(dsn: str) -> str:
    """Return the database path of a `sqlite:` DSN, or `:memory:`."""
    if dsn == "sqlite::memory:":
        return _MEMORY
    path = dsn[len("sqlite:///") :] if dsn.startswith("sqlite:///") else ""
    # `sqlite:///x` -> relative "x"; `sqlite:////x` -> absolute "/x"
    if not path or "?" in path or "\x00" in path:
        raise KorbaseError(
            "unsupported sqlite DSN: expected sqlite:///relative.db, sqlite:////absolute/path.db or sqlite::memory:"
        )
    return path


_LEADING_COMMENTS = re.compile(r"\A(?:\s+|--[^\n]*(?:\n|\Z)|/\*.*?\*/)*", re.S)


def _tag(sql: str, rowcount: int) -> str:
    """Build a Postgres-like status tag from the statement kind and row count."""
    words = _LEADING_COMMENTS.sub("", sql).split(None, 1)
    kind = words[0].upper() if words else ""
    n = max(rowcount, 0)
    if kind == "INSERT":
        return f"INSERT 0 {n}"
    if kind in ("UPDATE", "DELETE"):
        return f"{kind} {n}"
    if kind in ("SELECT", "WITH", "VALUES"):
        return f"SELECT {n}"
    return "OK"


def _split_statements(sql: str) -> list[str]:
    """Split a SQL text into complete statements (triggers and string literals stay whole)."""
    statements: list[str] = []
    current = ""
    for piece in sql.split(";"):
        current += piece + ";"
        if sqlite3.complete_statement(current):
            statements.append(current)
            current = ""
    current = current[:-1]
    if current.strip():
        statements.append(current)
    return statements


_VIOLATIONS: tuple[tuple[str, type[IntegrityError]], ...] = (
    ("UNIQUE constraint failed", UniqueViolation),
    ("FOREIGN KEY constraint failed", ForeignKeyViolation),
    ("NOT NULL constraint failed", NotNullViolation),
    ("CHECK constraint failed", CheckViolation),
)
_BUSY = ("database is locked", "database table is locked")


def _translate(exc: sqlite3.Error) -> DatabaseError:
    """Turn a sqlite3 error into the matching Korbase error.

    The message prefix is used on every Python version: SQLite words its
    constraint messages the same way for all of them.
    """
    message = str(exc)
    if isinstance(exc, sqlite3.IntegrityError):
        for prefix, cls in _VIOLATIONS:
            if message.startswith(prefix):
                column = message[len(prefix) + 2 :] if cls in (UniqueViolation, NotNullViolation) else ""
                return cls(message, constraint=column or None)
        return IntegrityError(message)
    if message in _BUSY:
        return DatabaseBusy(message)
    if message == "unable to open database file":
        return ConnectionFailed(message)
    return DatabaseError(message)


_PLAIN = frozenset({int, str, bytes, type(None)})


def _encode(args: Sequence[object]) -> tuple[Any, ...]:
    """Convert every argument to what SQLite stores (plain int, str, bytes and None pass as is)."""
    return tuple(a if type(a) in _PLAIN else SQLITE.encode_param(a) for a in args)


def _resolve(fut: asyncio.Future[Any], result: object, exc: BaseException | None) -> None:
    """Settle `fut` with a job's outcome unless it is already done (loop thread)."""
    if fut.done():
        return
    if exc is not None:
        fut.set_exception(exc)
    else:
        fut.set_result(result)


class _SqliteConn:
    """A `Conn` over one sqlite3 connection that lives on its own thread."""

    def __init__(self, path: str, busy_timeout_ms: int) -> None:
        """Remember the settings; the connection opens on the worker thread."""
        self._path = path
        self._busy = int(busy_timeout_ms)
        self._jobs: queue.SimpleQueue[tuple[Callable[[], Any], asyncio.AbstractEventLoop, asyncio.Future[Any]]] = (
            queue.SimpleQueue()
        )
        self._thread: threading.Thread | None = None
        self._stopped = False  # touched by the worker thread only
        self._db: sqlite3.Connection | None = None
        self._depth = 0
        self._aborted = False  # a cancelled query rolled the open transaction back
        self._closed: asyncio.Future[None] | None = None  # set once a close() has finished

    def _work(self) -> None:
        """Worker thread: run queued jobs in order until a job asks to stop."""
        while True:
            fn, loop, fut = self._jobs.get()
            try:
                result, exc = fn(), None
            except BaseException as err:
                result, exc = None, err
            with contextlib.suppress(RuntimeError):  # the loop is closed: nobody is waiting
                loop.call_soon_threadsafe(_resolve, fut, result, exc)
            if self._stopped:
                return

    def _submit(self, fn: Callable[[], T]) -> asyncio.Future[T]:
        """Queue `fn` for the worker thread and return the future of its result."""
        if self._thread is None:
            raise _closed_error()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[T] = loop.create_future()
        self._jobs.put((fn, loop, fut))
        return fut

    async def _run(self, fn: Callable[[], T]) -> T:
        """Run `fn` on this connection's thread; if cancelled, let it finish, then roll back."""
        if self._aborted:
            raise DatabaseError(_ABORTED)
        fut = self._submit(fn)
        try:
            return await fut
        except sqlite3.Error as exc:
            raise _translate(exc) from exc
        except asyncio.CancelledError:
            await self._rollback_after()
            raise

    @staticmethod
    async def _settle(fut: asyncio.Future[Any]) -> bool:
        """Wait until `fut` is done, even if cancelled meanwhile; return whether it was."""
        cancelled = False
        while not fut.done():
            try:
                await asyncio.wait([fut])
            except asyncio.CancelledError:
                cancelled = True
        if not fut.cancelled():
            fut.exception()  # mark as retrieved
        return cancelled

    async def _rollback_after(self) -> None:
        """Queue a rollback behind the running job (it cannot be interrupted) and wait for it."""
        if self._thread is not None:
            await self._settle(self._submit(self._rollback))
        if self._depth:
            self._aborted = True  # the blocks still open must not go on or commit

    async def reset(self) -> None:
        """Roll back any open transaction and forget the nesting depth."""
        db = self._db
        if db is not None and db.in_transaction:
            await self._rollback_after()
        self._depth = 0
        self._aborted = False

    def _rollback(self) -> None:
        """Roll back the open transaction, if any (worker thread)."""
        if self._db is not None and self._db.in_transaction:
            self._db.execute("ROLLBACK")

    async def open(self) -> None:
        """Start the worker thread, open the database and apply the settings."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name="korbase-sqlite", daemon=True)
            self._thread.start()
        await self._run(self._open)

    def _open(self) -> None:
        """Open the sqlite3 connection (worker thread)."""
        db = sqlite3.connect(self._path, **_CONNECT_KWARGS)
        try:
            if self._path != _MEMORY:
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(f"PRAGMA busy_timeout={self._busy}")
        except BaseException:
            db.close()
            raise
        self._db = db

    def _conn(self) -> sqlite3.Connection:
        """Return the open connection (worker thread)."""
        if self._db is None:
            raise _closed_error()
        return self._db

    async def fetch(self, sql: str, args: Sequence[object], builder: RowBuilder[M]) -> list[M]:
        """Run `sql` and build one model per row."""
        _, rows = await self.fetch_columns(sql, args)
        return [builder(r) for r in rows]

    async def fetchrow(self, sql: str, args: Sequence[object], builder: RowBuilder[M]) -> M | None:
        """Run `sql` and build the first row, or return `None`."""
        bound = _encode(args)

        def work() -> Sequence[object] | None:
            return self._conn().execute(sql, bound).fetchone()

        row = await self._run(work)
        return builder(row) if row is not None else None

    async def fetch_columns(self, sql: str, args: Sequence[object]) -> tuple[Sequence[str], list[Sequence[object]]]:
        """Run `sql`; return the column names and the rows as tuples."""

        bound = _encode(args)

        def work() -> tuple[Sequence[str], list[Sequence[object]]]:
            cur = self._conn().execute(sql, bound)
            names = [d[0] for d in cur.description or ()]
            return names, cur.fetchall()

        return await self._run(work)

    async def execute(self, sql: str, args: Sequence[object]) -> str:
        """Run `sql` and return a Postgres-like status tag."""

        bound = _encode(args)

        def work() -> str:
            cur = self._conn().execute(sql, bound)
            rows = cur.fetchall()
            return _tag(sql, cur.rowcount if cur.rowcount >= 0 else len(rows))

        return await self._run(work)

    async def execute_script(self, sql: str) -> None:
        """Run a multi-statement text one statement at a time, without committing."""

        def work() -> None:
            db = self._conn()
            for stmt in _split_statements(sql):
                db.execute(stmt).fetchall()

        await self._run(work)

    def transaction(self) -> AbstractAsyncContextManager[None]:
        """Open a transaction, or a savepoint when already inside one."""
        return self._transaction()

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[None]:
        """Run `BEGIN IMMEDIATE` or `SAVEPOINT`, then commit or roll back."""
        nested = self._depth > 0
        name = f"k_{self._depth}"
        await self._run(lambda: self._conn().execute(f"SAVEPOINT {name}" if nested else "BEGIN IMMEDIATE"))
        self._depth += 1
        try:
            yield
        except BaseException:
            self._depth = max(self._depth - 1, 0)
            await self._finish(nested, name, commit=False)
            raise
        self._depth = max(self._depth - 1, 0)
        await self._finish(nested, name, commit=True)

    async def _finish(self, nested: bool, name: str, *, commit: bool) -> None:
        """Commit, release or roll back the current transaction level."""
        if self._aborted:
            self._aborted = self._depth > 0
            if commit:
                raise DatabaseError(_ABORTED)
            return
        if nested:
            stmts = [f"RELEASE {name}"] if commit else [f"ROLLBACK TO {name}", f"RELEASE {name}"]
        else:
            stmts = ["COMMIT" if commit else "ROLLBACK"]

        def work() -> None:
            if not commit and not self._conn().in_transaction:
                return  # already rolled back (after a cancellation)
            for s in stmts:
                self._conn().execute(s)

        await self._run(work)

    def _shutdown(self) -> None:
        """Close the sqlite3 connection and tell the worker to exit (worker thread)."""
        self._stopped = True
        db, self._db = self._db, None
        if db is not None:
            db.close()

    async def close(self) -> None:
        """Close the connection and stop its thread. Safe to call twice."""
        thread = self._thread
        if thread is None:
            if self._closed is not None and await self._settle(self._closed):
                raise asyncio.CancelledError
            return
        fut = self._submit(self._shutdown)
        self._thread = None  # no job may be queued behind the shutdown
        done = self._closed = fut.get_loop().create_future()
        cancelled = await self._settle(fut)
        thread.join()
        done.set_result(None)
        if cancelled:
            raise asyncio.CancelledError


class _SqlitePool:
    """A `Pool` of `_SqliteConn`, handed out through a queue."""

    def __init__(self, conns: list[_SqliteConn]) -> None:
        """Fill the queue with the open connections."""
        self._conns = conns
        self._queue: asyncio.Queue[_SqliteConn] = asyncio.Queue()
        for c in conns:
            self._queue.put_nowait(c)

    def acquire(self) -> AbstractAsyncContextManager[_SqliteConn]:
        """Borrow a connection for an `async with` block."""
        return self._acquire()

    @asynccontextmanager
    async def _acquire(self) -> AsyncIterator[_SqliteConn]:
        """Take a connection from the queue and give it back after."""
        conn = await self._queue.get()
        try:
            yield conn
        finally:
            try:
                db = conn._db
                if db is not None and db.in_transaction:
                    await conn.reset()
            finally:
                self._queue.put_nowait(conn)

    async def close(self) -> None:
        """Close every connection and stop the threads."""
        for c in self._conns:
            await c.close()


class SqliteBackend:
    """Backend on the standard library `sqlite3`. Needs SQLite 3.35 or later."""

    dialect = SQLITE

    async def connect(self, dsn: str, *, size: int = 1, busy_timeout_ms: int = 5000, **opts: Any) -> Pool:
        """Open a pool on `sqlite:///path.db` or `sqlite::memory:`.

        `:memory:` always uses one connection: sharing one in-memory
        database between connections is not supported.
        """
        if opts:
            raise TypeError(f"unknown sqlite options: {', '.join(sorted(opts))}")
        if sqlite3.sqlite_version_info < _MIN_VERSION:
            raise RuntimeError(f"Korbase needs SQLite 3.35 or later, found {sqlite3.sqlite_version}")
        path = _parse_dsn(dsn)
        count = 1 if path == _MEMORY else max(1, int(size))
        conns = [_SqliteConn(path, busy_timeout_ms) for _ in range(count)]
        try:
            for c in conns:
                await c.open()
        except BaseException:
            for c in conns:
                await c.close()
            raise
        return _SqlitePool(conns)  # type: ignore[return-value]
