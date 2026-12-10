"""SQLAlchemy 2.x database engine and session configuration (psycopg 3)."""

from collections.abc import Generator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base declarative class for Night Watch ORM models."""


@lru_cache
def get_engine() -> Engine:
    """Create and cache the SQLAlchemy engine using DATABASE_URL."""
    database_url = get_settings().sqlalchemy_database_url
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set it in .env or environment variables."
        )
    return create_engine(
        database_url,
        pool_size=6,
        max_overflow=4,
        pool_timeout=30,
        pool_pre_ping=True,
        # Disables psycopg3 server-side prepared statements for Supabase PgBouncer compatibility.
        connect_args={"prepare_threshold": None},
    )


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    """Create and cache the SQLAlchemy session factory."""
    return sessionmaker(
        bind=get_engine(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def get_db() -> Generator[Session, None, None]:
    """Yield a short-lived database session for FastAPI route dependencies."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Provide a short-lived transactional database session scope."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
