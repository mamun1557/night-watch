"""Alembic environment configuration for Night Watch (SQLAlchemy 2.x + psycopg 3)."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import get_settings
from app.database import models as _models  # noqa: F401 - register ORM models
from app.database.connection import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_database_url(require_configured: bool) -> str:
    database_url = get_settings().sqlalchemy_database_url
    if database_url:
        return database_url
    if require_configured:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set it in .env or environment variables."
        )
    return config.get_main_option("sqlalchemy.url") or "postgresql+psycopg://localhost/night_watch"


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = _get_database_url(require_configured=False)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    url = _get_database_url(require_configured=True)
    connectable = create_engine(
        url,
        poolclass=pool.NullPool,
        connect_args={"prepare_threshold": None},
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
