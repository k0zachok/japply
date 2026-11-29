"""Engine and session factory. Every connection runs in UTC so timestamptz values come back as UTC."""

from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker


def _set_utc(dbapi_connection: Any, _record: Any) -> None:  # noqa: ANN401  (DBAPI objects are untyped)
    with dbapi_connection.cursor() as cursor:
        cursor.execute("SET TIME ZONE 'UTC'")
    dbapi_connection.commit()


def make_engine(database_url: str) -> Engine:
    engine = create_engine(database_url, pool_pre_ping=True)
    event.listen(engine, "connect", _set_utc)
    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)
