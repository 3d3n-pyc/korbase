"""Shared test fixtures for korbase."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def _pg_dsn(asyncpg_only: bool = False) -> str:
    """Return KORBASE_TEST_DSN, rewritten for korpg when KORBASE_TEST_BACKEND=korpg.

    The test server has no TLS, so the korpg DSN gets sslmode=disable.
    With `asyncpg_only` the DSN is returned unchanged.
    """
    value = os.environ.get("KORBASE_TEST_DSN")
    if not value:
        pytest.skip("KORBASE_TEST_DSN is not set; run tests/pg/start.sh")
    if not asyncpg_only and os.environ.get("KORBASE_TEST_BACKEND") == "korpg":
        value = value.replace("postgresql://", "postgresql+korpg://", 1)
        if "sslmode" not in value:
            value += ("&" if "?" in value else "?") + "sslmode=disable"
    return value


@pytest.fixture
def dsn(request: pytest.FixtureRequest) -> str:
    """Return the Postgres DSN for database tests.

    Set KORBASE_TEST_DSN (see tests/pg/start.sh). When it is unset the
    calling test is skipped, so the suite still runs without a database.
    Tests in a module that drives asyncpg directly always get the plain DSN.
    """
    source = Path(str(request.module.__file__)).read_text()
    return _pg_dsn("asyncpg" in source or "AsyncpgBackend" in source)


@pytest.fixture(params=["sqlite", "pg"], ids=["sqlite", "pg"])
def backend_dsn(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    """Return a DSN for each backend: a fresh SQLite file, and Postgres when configured.

    The `pg` variant is skipped when KORBASE_TEST_DSN is unset.
    """
    if request.param == "sqlite":
        return f"sqlite:///{tmp_path / 'test.db'}"
    return _pg_dsn()
