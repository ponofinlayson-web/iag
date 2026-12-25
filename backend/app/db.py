"""Database engine and session management.
Async engine for the app; sync URL helper for Alembic/tests. Uses only
portable column types so the same models run on SQLite (tests) and
Postgres (production) without dialect-specific branches.
"""
from __future__ import annotations
from collections.abc import AsyncIterator
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool
from app.core.settings import Settings
_settings = Settings()
class Base(DeclarativeBase):
    pass
def _fk_pragma(dbapi_connection, connection_record):
    """SQLite: enforce FKs so tests exercise the same delete semantics as Postgres."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
def _sqlite_engine_kwargs() -> dict:
    return {"connect_args": {"check_same_thread": False}, "poolclass": StaticPool}
def build_engine(database_url: str) -> AsyncEngine:
    if database_url.startswith("sqlite"):
        eng = create_async_engine(database_url, **_sqlite_engine_kwargs())
        # Bound to THIS engine, not to the Engine class: a class-wide listener
        # runs for every engine in the process and then has to ask some global
        # which dialect it is serving. Every engine the app's ORM runs on is
        # built here or by build_engine_sync, so it gets the pragma by
        # construction, whatever the app engine is. Two deliberate exceptions
        # stay raw: connectors._sql_engine (a read-only SQL probe - FK
        # enforcement is irrelevant) and alembic/env.py (DDL only; SQLite batch
        # migrations are safer with FK enforcement off, per Alembic's guidance).
        event.listen(eng.sync_engine, "connect", _fk_pragma)
        return eng
    return create_async_engine(database_url, pool_pre_ping=True, pool_size=10, max_overflow=10)
def build_engine_sync(database_url: str) -> Engine:
    """Sync twin of build_engine (Alembic, scripts, sync probes in tests).
    Same rule: a SQLite engine carries the FK pragma, nothing else does."""
    if database_url.startswith("sqlite"):
        eng = create_engine(database_url)
        event.listen(eng, "connect", _fk_pragma)
        return eng
    return create_engine(database_url, pool_pre_ping=True, pool_size=10, max_overflow=10)
engine: AsyncEngine = build_engine(_settings.database_url)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
