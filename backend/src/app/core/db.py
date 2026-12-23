"""Async SQLAlchemy engine/session setup."""

import logging
from collections.abc import AsyncIterator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

logger = logging.getLogger(__name__)

_NOT_INITIALIZED = "Engine not initialized — call init_engine() first"


class Base(DeclarativeBase):
    pass



class _DbState:
    """Process-wide engine and session factory (set by init_engine)."""

    engine: AsyncEngine | None = None
    session_factory: async_sessionmaker[AsyncSession] | None = None


_state = _DbState()


def _unwrap_sqlite_conn(dbapi_conn: object) -> object:
    """Unwrap aiosqlite/SQLAlchemy layers down to the raw sqlite3.Connection."""
    import sqlite3

    raw = dbapi_conn
    for _ in range(5):
        if isinstance(raw, sqlite3.Connection):
            break
        nxt = getattr(raw, "driver_connection", None) or getattr(
            raw, "_connection", None
        )
        if nxt is None or nxt is raw:
            break
        raw = nxt
    return raw


def _configure_sqlite_on_connect(dbapi_conn: object, _record: object) -> None:
    """Per-connection SQLite setup: WAL mode, busy timeout, sqlite-vec extension."""
    import sqlite3

    raw = _unwrap_sqlite_conn(dbapi_conn)
    if not isinstance(raw, sqlite3.Connection):
        return
    # WAL lets readers proceed during a writer's transaction; busy_timeout makes
    # writers wait instead of failing with "database is locked" under the
    # concurrent scheduler / LLM worker / API load.
    raw.execute("PRAGMA journal_mode=WAL")
    raw.execute("PRAGMA busy_timeout=30000")
    raw.execute("PRAGMA synchronous=NORMAL")
    # accent/case-insensitive keyword matching for story presets (services/story_presets.py)
    from app.services.story_presets import normalize_text

    raw.create_function("ng_norm", 1, normalize_text, deterministic=True)
    try:
        import sqlite_vec

        raw.enable_load_extension(True)
        sqlite_vec.load(raw)
    except Exception:
        # extension unavailable → in-memory vector fallback
        logger.debug("sqlite-vec extension unavailable", exc_info=True)


def init_engine(database_url: str) -> AsyncEngine:
    engine = create_async_engine(database_url, echo=False)
    _state.engine = engine
    if database_url.startswith("sqlite"):
        event.listens_for(engine.sync_engine, "connect")(_configure_sqlite_on_connect)
    _state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine


def get_engine() -> AsyncEngine:
    if _state.engine is None:
        raise RuntimeError(_NOT_INITIALIZED)
    return _state.engine


def new_session() -> AsyncSession:
    """A standalone session for work that outlives the request dependency (streaming)."""
    if _state.session_factory is None:
        raise RuntimeError(_NOT_INITIALIZED)
    return _state.session_factory()


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a session."""
    if _state.session_factory is None:
        raise RuntimeError(_NOT_INITIALIZED)
    async with _state.session_factory() as session:
        yield session
