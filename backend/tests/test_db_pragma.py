"""The SQLite FK pragma is bound to the engine it belongs to, not to a global.

`_fk_pragma` used to be registered on the `Engine` CLASS - so it ran for every
engine in the process - and then decided by reading the MODULE-GLOBAL `engine`'s
dialect. With the global engine on SQLite that happens to be right for every
SQLite engine and harmless for others; the day the global engine is Postgres
and a test engine is SQLite, the pragma silently stops firing and the tests'
delete semantics drift from production's (the source-delete cascade relies on ON DELETE
CASCADE being enforced in tests).

The fix is structural: `build_engine` registers the pragma listener on the
engine it builds, only when that engine is SQLite. Nothing reads a global.
"""
import asyncio

from sqlalchemy.event import contains

from app import db as db_module
from app.db import build_engine


class _FakeCursor:
    def __init__(self, log):
        self._log = log

    def execute(self, stmt, *args, **kwargs):
        self._log.append(stmt)

    def close(self):
        pass


class _FakeDbapiConnection:
    """Stand-in for the pool's dbapi_connection: records every statement.
    Only cursor().execute statements are recorded."""

    def __init__(self):
        self.statements = []

    def cursor(self):
        return _FakeCursor(self.statements)


def _engines_per_dialect():
    """Both engines come from the app's factory - that is where the binding lives.
    The app's production scheme (settings.py: db_url_sync); the engine builds without a server."""
    return {
        "sqlite": build_engine("sqlite+aiosqlite:///:memory:"),
        "postgresql": build_engine("postgresql+asyncpg://u:p@h/db"),
    }


def test_pragma_listener_is_on_the_sqlite_engine_only():
    engines = _engines_per_dialect()
    assert contains(engines["sqlite"].sync_engine, "connect", db_module._fk_pragma), \
        "the SQLite engine must carry the pragma listener"
    assert not contains(engines["postgresql"].sync_engine, "connect", db_module._fk_pragma), \
        "a Postgres engine must not carry a SQLite pragma listener"


def test_hook_is_bound_by_registration_not_by_a_global_check(monkeypatch):
    # The old hook decided with `engine.dialect.name` - the module-global app
    # engine - so its behaviour depended on which engine happened to be the
    # app's. The hook no longer looks at any engine: it is registered only on
    # SQLite engines, and does the same thing whatever the global is.
    fake = _FakeDbapiConnection()
    db_module._fk_pragma(fake, None)
    assert fake.statements == ["PRAGMA foreign_keys=ON"]
    # a class-wide listener would also fire for a Postgres engine; none exists
    pg = build_engine("postgresql+asyncpg://u:p@h/db")
    assert not contains(pg.sync_engine, "connect", db_module._fk_pragma)


def test_build_engine_registers_the_pragma_on_its_sqlite_engine():
    # build_engine - the app's own factory, the path production takes.
    eng = build_engine("sqlite+aiosqlite:///:memory:")
    assert contains(eng.sync_engine, "connect", db_module._fk_pragma)


def test_pragma_really_fires_on_a_real_sqlite_connection():
    eng = build_engine("sqlite+aiosqlite:///:memory:")

    async def probe():
        async with eng.connect() as conn:
            return (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar()
    assert asyncio.run(probe()) == 1


def test_no_test_builds_a_sqlite_engine_outside_the_factories():
    """A raw create_engine('sqlite://...') gets NO pragma (proved above), so a
    test that builds one runs without FK enforcement and silently drifts from
    production. This keeps every SQLite engine in the suite behind build_engine
    or build_engine_sync."""
    import re
    from pathlib import Path
    offenders = []
    for f in sorted(Path(__file__).parent.glob("*.py")):
        if f.name == Path(__file__).name:
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\b(create_engine|create_async_engine)\(", line) and "build_engine" not in line:
                offenders.append(f"{f.name}:{n}: {line.strip()}")
    assert not offenders, "raw engine construction in tests - use build_engine / build_engine_sync:\n" + "\n".join(offenders)
