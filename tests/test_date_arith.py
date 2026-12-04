"""Tests for `datetime_col +/- timedelta` and `date_col +/- timedelta`."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Any, Optional

import pytest

from korbase import PK, Database, KorbaseError, cols, insert, select, table, update
from korbase._dialect import PG, SQLITE
from korbase._expr import param


@table("events")
@dataclass
class Event:
    id: Annotated[int, PK()]
    at: datetime
    day: date
    opt: Optional[datetime]
    clock: time
    n: int


@table("shifts")
@dataclass
class Shift:
    id: Annotated[int, PK()]
    at: datetime
    day: date


E: Any = cols(Event)
S: Any = cols(Shift)
DIALECTS = [PG, SQLITE]
DAY = timedelta(days=1)


def ph(dialect: Any, n: int) -> str:
    return f"${n}" if dialect is PG else f"?{n}"


def where_sql(expr: Any, dialect: Any) -> Any:
    return select(Event).where(expr > param("p")).compile(dialect)


def test_pg_datetime_sql() -> None:
    c = select(Event).columns(E.at + timedelta(seconds=1, microseconds=5)).compile(PG)
    assert '("events"."at" + $1::bigint * interval \'1 microsecond\')' in c.sql
    assert [s.value for s in c.slots] == [1_000_005]


def test_pg_datetime_minus_and_reversed() -> None:
    c = select(Event).columns(E.at - DAY).compile(PG)
    assert '("events"."at" - $1::bigint * interval' in c.sql
    assert [s.value for s in c.slots] == [86_400_000_000]
    c = select(Event).columns(DAY + E.at).compile(PG)
    assert '("events"."at" + $1::bigint' in c.sql


def test_pg_date_sql() -> None:
    c = select(Event).columns(E.day + timedelta(days=3)).compile(PG)
    assert '("events"."day" + $1::int)' in c.sql
    assert [s.value for s in c.slots] == [3]
    assert '("events"."day" - $1::int)' in select(Event).columns(E.day - DAY).compile(PG).sql


def test_sqlite_date_sql() -> None:
    c = select(Event).columns(E.day - timedelta(days=2)).compile(SQLITE)
    assert 'date("events"."day", printf(\'%+d days\', -(?1)))' in c.sql
    assert [s.value for s in c.slots] == [2]


def test_sqlite_datetime_sql() -> None:
    c = select(Event).columns(E.at + timedelta(hours=1)).compile(SQLITE)
    assert 'strftime(\'%s\', substr("events"."at", 1, 19))' in c.sql
    assert 'substr("events"."at", 27)' in c.sql
    assert "+ ?1)" in c.sql
    assert [s.value for s in c.slots] == [3_600_000_000]


@pytest.mark.parametrize("d", DIALECTS)
def test_param_delta(d: Any) -> None:
    c = select(Event).columns(E.at + param("d")).compile(d)
    assert c.arith == (("d", (timedelta,)),)
    assert ph(d, 1) in c.sql


def test_param_delta_pg_and_sqlite_sql() -> None:
    assert '("events"."at" - $1::interval)' in select(Event).columns(E.at - param("d")).compile(PG).sql
    assert '(("events"."day" + $1::interval)::date)' in select(Event).columns(E.day + param("d")).compile(PG).sql
    assert "?1 / 86400000000" in select(Event).columns(E.day + param("d")).compile(SQLITE).sql


@pytest.mark.parametrize("d", DIALECTS)
def test_usable_in_where_and_order(d: Any) -> None:
    c = select(Event).where(E.at + DAY > param("p")).order_by((E.day - DAY).desc()).compile(d)
    assert "WHERE" in c.sql and "ORDER BY" in c.sql


def test_chained_shift() -> None:
    c = select(Event).columns((E.day + DAY) - DAY).compile(SQLITE)
    assert c.sql.count("date(") == 2


def test_nullable_column_ok() -> None:
    assert select(Event).columns(E.opt + DAY).compile(PG).sql


def test_refusals() -> None:
    with pytest.raises(KorbaseError, match="whole days"):
        E.day + timedelta(hours=1)
    with pytest.raises(KorbaseError, match="time column"):
        E.clock + DAY
    with pytest.raises(KorbaseError, match="two dates"):
        E.at - E.at
    with pytest.raises(KorbaseError, match="two dates"):
        E.day - E.day
    with pytest.raises(KorbaseError, match="not a number"):
        E.at + 1
    with pytest.raises(KorbaseError, match="timedelta"):
        E.at * 2
    with pytest.raises(KorbaseError, match="timedelta"):
        DAY - E.at
    with pytest.raises(KorbaseError, match="needs a number"):
        select(Event).columns(E.n + DAY).compile(PG)


def test_temporal_arith_is_not_a_condition() -> None:
    with pytest.raises(KorbaseError):
        select(Event).where(E.at + DAY)


# Database tests ---------------------------------------------------------

SQLITE_DDL = (
    "DROP TABLE IF EXISTS shifts; CREATE TABLE shifts (id INTEGER PRIMARY KEY, at TEXT NOT NULL, day TEXT NOT NULL);"
)
PG_DDL = (
    "DROP TABLE IF EXISTS shifts; CREATE TABLE shifts (id int PRIMARY KEY, at timestamptz NOT NULL, day date NOT NULL);"
)


def run_db(fn: Callable[[Database], Awaitable[None]], dsn: str) -> None:
    async def main() -> None:
        async with await Database.connect(dsn) as db:
            async with db._pool.acquire() as conn:
                await conn.execute_script(SQLITE_DDL if dsn.startswith("sqlite") else PG_DDL)
            await fn(db)

    asyncio.run(main())


def random_datetime(rng: random.Random) -> datetime:
    base = datetime(1900, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=rng.randrange(0, 4_600_000_000))
    return base.replace(microsecond=rng.randrange(0, 1_000_000))


def random_delta(rng: random.Random) -> timedelta:
    return timedelta(
        days=rng.randrange(-800, 800),
        seconds=rng.randrange(-90_000, 90_000),
        microseconds=rng.randrange(-999_999, 999_999),
    )


def test_datetime_shift_matches_python(backend_dsn: str) -> None:
    rng = random.Random(7)
    leap = [
        datetime(2024, 2, 28, 23, 59, 59, 999_999, tzinfo=timezone.utc),
        datetime(1969, 12, 31, 23, 59, 59, 5, tzinfo=timezone.utc),
    ]
    values = leap + [random_datetime(rng) for _ in range(198)]
    deltas = [timedelta(days=1, microseconds=2), timedelta(microseconds=-7)] + [random_delta(rng) for _ in range(198)]

    async def body(db: Database) -> None:
        for i, v in enumerate(values):
            await db.run(insert(Shift).values(id=i, at=v, day=v.date()))
        for sign in (1, -1):
            for i, (v, dl) in enumerate(zip(values, deltas, strict=True)):
                row = await db.run(select(Shift).columns(S.at + dl if sign == 1 else S.at - dl).where(id=i))
                assert row[0][0] == v + sign * dl, (v, dl)

    run_db(body, backend_dsn)


def test_datetime_shift_param_and_order(backend_dsn: str) -> None:
    rng = random.Random(11)
    values = [random_datetime(rng) for _ in range(200)]
    delta = timedelta(days=-400, seconds=12_345, microseconds=678_901)

    async def body(db: Database) -> None:
        for i, v in enumerate(values):
            await db.run(insert(Shift).values(id=i, at=v, day=v.date()))
        rows = await db.run(select(Shift).columns(S.id, S.at + param("d")).order_by((S.at + param("d")).asc()), d=delta)
        expected = sorted(range(len(values)), key=lambda i: values[i] + delta)
        assert [r[0] for r in rows] == expected
        assert [r[1] for r in rows] == [values[i] + delta for i in expected]
        newer = await db.run(select(Shift).columns(S.id).where(S.at - delta > values[100]).order_by(S.id))
        assert [r[0] for r in newer] == [i for i, v in enumerate(values) if v - delta > values[100]]

    run_db(body, backend_dsn)


def test_date_shift_matches_python(backend_dsn: str) -> None:
    rng = random.Random(3)
    days = [date(2000, 1, 1) + timedelta(days=rng.randrange(-40_000, 40_000)) for _ in range(150)] + [
        date(2024, 2, 29),
        date(1899, 12, 31),
    ]
    shifts = [timedelta(days=rng.randrange(-1500, 1500)) for _ in days]

    async def body(db: Database) -> None:
        for i, v in enumerate(days):
            await db.run(insert(Shift).values(id=i, at=datetime(2000, 1, 1, tzinfo=timezone.utc), day=v))
        for i, (v, dl) in enumerate(zip(days, shifts, strict=True)):
            plus = await db.run(select(Shift).columns(S.day + dl).where(id=i))
            minus = await db.run(select(Shift).columns(S.day - param("d")).where(id=i), d=dl)
            assert plus[0][0] == v + dl and minus[0][0] == v - dl

    run_db(body, backend_dsn)


def test_param_must_be_timedelta(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        with pytest.raises(KorbaseError, match="timedelta"):
            await db.run(select(Shift).columns(S.at + param("d")), d=5)

    run_db(body, backend_dsn)


def test_update_set_shifted_datetime_and_date(backend_dsn: str) -> None:
    at, day = datetime(2024, 2, 28, 23, 0, tzinfo=timezone.utc), date(2024, 2, 28)

    async def body(db: Database) -> None:
        await db.run(insert(Shift).values(id=1, at=at, day=day))
        await db.run(update(Shift).set(at=S.at + DAY, day=S.day + param("d")).where(id=1), d=DAY)
        row = await db.run(select(Shift).columns(S.at, S.day).where(id=1))
        assert row[0] == (at + DAY, day + DAY)

    run_db(body, backend_dsn)


def test_update_set_wrong_temporal_type() -> None:
    with pytest.raises(KorbaseError, match="cannot be set"):
        update(Shift).set(day=S.at + DAY)
    with pytest.raises(KorbaseError, match="cannot be set"):
        update(Shift).set(at=S.day + DAY)


def test_date_param_must_be_whole_days(backend_dsn: str) -> None:
    async def body(db: Database) -> None:
        with pytest.raises(KorbaseError, match="whole"):
            await db.run(select(Shift).columns(S.day + param("d")), d=timedelta(hours=5))

    run_db(body, backend_dsn)
