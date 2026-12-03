"""Time each layer of a korbase select-by-PK on SQLite, to see where the overhead goes."""

import asyncio
import sqlite3
import statistics
import tempfile
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from cases_sqlite import SELECT_PK, _open_raw, _seed

from korbase import Database
from korbase._db import _args, _row_builder
from korbase._sqlite import _encode

WARMUP = 2_000
LOOPS = 20_000

Fn = Callable[[], Awaitable[object]]


def _noop() -> None:
    """Do nothing; stands in for the work on the worker thread."""


async def _median_sync(fn: Callable[[], object]) -> float:
    """Return the median time in microseconds of a synchronous call."""
    for _ in range(WARMUP):
        fn()
    times = []
    for _ in range(LOOPS):
        start = time.perf_counter_ns()
        fn()
        times.append(time.perf_counter_ns() - start)
    return statistics.median(times) / 1e3


async def _median_async(fn: Fn) -> float:
    """Return the median time in microseconds of an awaited call."""
    for _ in range(WARMUP):
        await fn()
    times = []
    for _ in range(LOOPS):
        start = time.perf_counter_ns()
        await fn()
        times.append(time.perf_counter_ns() - start)
    return statistics.median(times) / 1e3


async def _measure(db: Database, raw_path: str) -> list[tuple[str, float]]:
    """Time every layer and return `(name, median_us)` pairs, the full call last."""

    con = sqlite3.connect(raw_path, isolation_level=None)
    sql_text = SELECT_PK.compile(db._dialect).sql
    compiled = SELECT_PK.compile(db._dialect)
    params = {"id": 1}
    args = _args(compiled, params)
    builder = _row_builder(SELECT_PK, False, db._dialect)
    row = con.execute(sql_text, (1,)).fetchone()
    loop = asyncio.get_running_loop()
    ex = ThreadPoolExecutor(max_workers=1)

    async def hop() -> object:
        return await loop.run_in_executor(ex, _noop)

    async def hop_shield() -> object:
        return await asyncio.shield(loop.run_in_executor(ex, _noop))

    async def pool() -> object:
        async with db._pool.acquire():
            return None

    async def full() -> object:
        return await db.first(SELECT_PK, id=1)

    out = [
        ("raw sqlite3 execute+fetchone", await _median_sync(lambda: con.execute(sql_text, (1,)).fetchone())),
        ("compile() cached", await _median_sync(lambda: SELECT_PK.compile(db._dialect))),
        ("_args", await _median_sync(lambda: _args(compiled, params))),
        ("_encode", await _median_sync(lambda: _encode(args))),
        ("_row_builder (build)", await _median_sync(lambda: _row_builder(SELECT_PK, False, db._dialect))),
        ("builder(row)", await _median_sync(lambda: builder(row))),
        ("run_in_executor no-op", await _median_async(hop)),
        ("run_in_executor + shield", await _median_async(hop_shield)),
        ("pool acquire/release", await _median_async(pool)),
        ("full db.first", await _median_async(full)),
    ]
    ex.shutdown()
    con.close()
    return out


def _print(results: list[tuple[str, float]]) -> None:
    """Print the table and the sum of the layers against the full call."""
    full = results[-1][1]
    print(f"{'layer':32} {'median us':>10} {'% of full':>10}")
    for name, us in results:
        print(f"{name:32} {us:10.2f} {us / full * 100:9.1f}%")
    parts: Any = {n: u for n, u in results}
    layers = (
        parts["compile() cached"]
        + parts["_args"]
        + parts["_encode"]
        + parts["_row_builder (build)"]
        + parts["builder(row)"]
        + parts["run_in_executor + shield"]
        + parts["pool acquire/release"]
        + parts["raw sqlite3 execute+fetchone"]
    )
    print(f"sum of layers {layers:.2f} us vs full call {full:.2f} us ({layers / full * 100:.0f}%)")


async def main() -> None:
    """Seed a file database, time the layers and print the table."""
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "layers.db")
        dsn = f"sqlite:///{path}"
        seed = _open_raw(dsn)
        _seed(seed)
        async with await Database.connect(dsn) as db:
            _print(await _measure(db, path))
        seed.close()


if __name__ == "__main__":
    asyncio.run(main())
