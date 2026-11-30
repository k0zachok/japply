"""Postgres fixtures. Every test here is marked `postgres` and runs in a throwaway database.

Needs `docker compose up -d` and DATABASE_URL (from .env). The throwaway database
`jobman_test_<hex>` is created next to the development database and dropped afterwards.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from jobman.config import Settings
from jobman.storage.db import make_engine, make_session_factory

ROOT = Path(__file__).resolve().parents[2]
TABLES = ("posting", "raw_posting", "fetch_run", "crawl_target", "company", "source")


def alembic_config(database_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    config.attributes["configure_logger"] = False
    return config


def _admin_engine() -> Engine:
    url = Settings().database_url
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect():
            pass
    except OperationalError as exc:
        engine.dispose()
        pytest.fail(
            f"Postgres is not reachable at {make_url(url).render_as_string(hide_password=True)} "
            f"({type(exc).__name__}): run `docker compose up -d`, or deselect with -m 'not postgres'",
            pytrace=False,
        )
    return engine


def create_throwaway_database() -> str:
    name = f"jobman_test_{uuid.uuid4().hex[:12]}"
    admin = _admin_engine()
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    return make_url(Settings().database_url).set(database=name).render_as_string(hide_password=False)


def drop_database(database_url: str) -> None:
    name = make_url(database_url).database
    admin = _admin_engine()
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    url = create_throwaway_database()
    try:
        command.upgrade(alembic_config(url), "head")
        yield url
    finally:
        drop_database(url)


@pytest.fixture
def empty_database_url() -> Iterator[str]:
    """A fresh throwaway database without migrations, for migration tests."""
    url = create_throwaway_database()
    try:
        yield url
    finally:
        drop_database(url)


@pytest.fixture(scope="session")
def engine(database_url: str) -> Iterator[Engine]:
    engine = make_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def sessions(engine: Engine) -> Iterator[sessionmaker[Session]]:
    yield make_session_factory(engine)
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {', '.join(TABLES)} CASCADE"))


class Clock:
    """Deterministic clock: every call is one minute after the previous one."""

    def __init__(self) -> None:
        self._ticks = count()
        self.start = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.start + timedelta(minutes=next(self._ticks))

    def advance(self, delta: timedelta) -> None:
        """Jump the clock forward without sleeping."""
        self.start += delta


@pytest.fixture
def clock() -> Clock:
    return Clock()
