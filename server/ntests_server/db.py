"""The database: one PostgreSQL schema, migrated by Alembic (server/migrations)."""

from collections.abc import Iterator
from datetime import UTC, datetime
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


def now() -> datetime:
    return datetime.now(UTC)


@lru_cache
def engine() -> Engine:
    return create_engine(settings().database_url, pool_pre_ping=True)


@lru_cache
def _sessions() -> sessionmaker[Session]:
    return sessionmaker(engine(), expire_on_commit=False)


def session() -> Iterator[Session]:
    """One session per request, committed by the route when it changes something."""
    with _sessions()() as s:
        yield s
