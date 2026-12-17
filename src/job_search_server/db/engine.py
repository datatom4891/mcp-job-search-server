"""Async SQLAlchemy engine setup, SQLite PRAGMAs, and schema initialization."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from job_search_server.db.models import Base

logger = logging.getLogger(__name__)


def build_sqlite_url(db_path: Path | str) -> URL:
    """Build an async SQLite (`aiosqlite`) SQLAlchemy URL for a file path or `:memory:`."""
    if str(db_path) == ":memory:":
        return URL.create("sqlite+aiosqlite", database=":memory:")
    resolved = Path(db_path).expanduser().resolve()
    return URL.create("sqlite+aiosqlite", database=str(resolved))


def create_db_engine(db_path: Path | str) -> AsyncEngine:
    """Create an async SQLite engine with `WAL` mode and foreign keys enabled.

    Auto-creates parent directories when `db_path` points to a local file.
    """
    if str(db_path) != ":memory:":
        resolved = Path(db_path).expanduser().resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)

    engine = create_async_engine(build_sqlite_url(db_path), future=True)

    @event.listens_for(engine.sync_engine, "connect")
    def _configure_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
        """Enforce foreign keys and WAL journaling on every new SQLite connection."""
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA journal_mode = WAL")
            cursor.execute("PRAGMA busy_timeout = 5000")
        finally:
            cursor.close()

    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory safe for post-commit attribute access."""
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_db(engine: AsyncEngine) -> None:
    """Create all database tables if they do not already exist."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("SQLite database initialized.")
