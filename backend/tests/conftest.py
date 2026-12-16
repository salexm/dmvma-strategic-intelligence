"""Shared fixtures. Tests never read the real .env and never use real organizational data."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from dmvma_intel.config import DEV_DATABASE_URL, Settings

SECRET_ENV_VARS = (
    "OPENAI_API_KEY",
    "FIRECRAWL_API_KEY",
    "DATABASE_URL",
    "ALLOW_INTERNAL_TEXT_TO_OPENAI",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in SECRET_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch) -> Settings:
    """Settings isolated from the developer's real .env file."""
    return Settings(_env_file=None)


def _test_database_url() -> str:
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    return make_url(DEV_DATABASE_URL).set(database="dmvma_test").render_as_string(
        hide_password=False
    )


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    """URL of a dedicated test database; skips integration tests if Postgres is down."""
    url = make_url(_test_database_url())
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    except Exception as exc:  # noqa: BLE001 - any connection failure means "skip"
        pytest.skip(f"PostgreSQL not reachable for integration tests: {type(exc).__name__}")
    finally:
        admin.dispose()
    yield url.render_as_string(hide_password=False)
