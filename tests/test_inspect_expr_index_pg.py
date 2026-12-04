"""Tests for reading expression indexes back from a real Postgres."""

from __future__ import annotations

import asyncio
from typing import Any

from korbase._asyncpg import AsyncpgBackend
from korbase._inspect import inspect

SCHEMA = "korbase_test_inspect_expr"

DDL = f"""
DROP SCHEMA IF EXISTS {SCHEMA} CASCADE;
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}.users (id bigint PRIMARY KEY, username text, tag varchar(20), a int, b int);
CREATE UNIQUE INDEX users_lower_username_key ON {SCHEMA}.users (lower(username));
CREATE INDEX users_mixed_idx ON {SCHEMA}.users (a, upper(tag)) WHERE a > 0;
CREATE INDEX users_pattern_idx ON {SCHEMA}.users (lower(username) varchar_pattern_ops);
CREATE INDEX users_sum_idx ON {SCHEMA}.users ((a + b));
CREATE INDEX users_substr_idx ON {SCHEMA}.users (lower(substr(username, 1, 2)));
"""


def test_expression_indexes(dsn: str) -> None:
    """Managed expression indexes come back normalized; others are skipped."""

    async def check(conn: Any) -> None:
        await conn.execute_script(DDL)
        idx = {i.name: i for i in (await inspect(conn, SCHEMA)).tables["users"].indexes}
        assert set(idx) == {"users_lower_username_key", "users_mixed_idx"}
        assert idx["users_lower_username_key"].columns == ("lower(username)",)
        assert idx["users_lower_username_key"].unique
        assert idx["users_mixed_idx"].columns == ("a", "upper(tag)")
        assert idx["users_mixed_idx"].where is not None

    async def main() -> None:
        pool = await AsyncpgBackend().connect(dsn)
        try:
            async with pool.acquire() as conn:
                try:
                    await check(conn)
                finally:
                    await conn.execute_script(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        finally:
            await pool.close()

    asyncio.run(main())
