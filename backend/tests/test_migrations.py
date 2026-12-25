"""Migration harness: the alembic chain, run for real on a temp SQLite file.

Every test here runs `alembic upgrade`/`downgrade` in-process (the real
`env.py`, the real versions) against a file in tmp_path, with
`IAG_DATABASE_URL` pointed at it. The suite used to name the alembic command
in the docs and never run it; the 0012 seed was proven once by hand and
would have had nothing to say if a later migration broke it.

Three guards, written to hold for every future migration:
  - one head (`alembic heads` has a single leaf - two leaves is the classic
    silent failure, every upgrade after it applies to the wrong branch);
  - the chain is replayable: upgrade -> downgrade -> upgrade on seeded data
    gives the same state twice (a seed that re-runs must not double-insert);
  - `upgrade head` on an empty file yields exactly the tables and columns of
    `Base.metadata.create_all` (a model column added without a migration, or
    the reverse, fails here instead of on a fresh install).
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from app.db import build_engine_sync, build_engine

from app.db import Base
from app.models import *  # noqa: F401,F403 - register every model on Base.metadata

BACKEND = Path(__file__).resolve().parents[1]


def _alembic() -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    # env.py must not run fileConfig here: it would disable every existing
    # logger (the app's included) for the rest of the pytest session.
    cfg.attributes["configure_logger"] = False
    return cfg


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "migrations.db"
    monkeypatch.setenv("IAG_DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    monkeypatch.setenv("IAG_CONNECTOR_KEY", "x" * 32)
    monkeypatch.chdir(BACKEND)  # alembic.ini prepends "." to sys.path for env.py
    return path


def test_running_the_chain_in_process_leaves_the_loggers_alone(db_path: Path):
    """env.py's fileConfig disables existing loggers unless the caller opts
    out (N1, review 062). A later test that asserts on caplog - the generic-409
    constraint log is one - would otherwise see an empty caplog, and a
    negative assertion would pass vacuously."""
    probe = logging.getLogger("iag")  # exists before the run, as the app's do in the suite
    probe.disabled = False
    command.upgrade(_alembic(), "head")
    assert not probe.disabled
    assert not logging.getLogger("app.core.sync_worker").disabled


def _sql(path: Path, statement: str, params: tuple = ()) -> list:
    con = sqlite3.connect(path)
    try:
        cur = con.execute(statement, params)
        rows = cur.fetchall() if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


def _seed_0011_rows(path: Path) -> None:
    """Rows as they looked at 0011: a MAX to find (7), a lower number, and two
    ids that are not `ENT-<digits>` and must be ignored by the seed. The rows
    differ in `source_value` - the natural key
    UNIQUE(data_source_id, source_column, source_value) would otherwise refuse them."""
    _sql(path, "INSERT INTO data_sources (name, source_type, is_active, created_at, updated_at) "
               "VALUES ('S', 'csv', 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00')")
    for cid, name in (("ENT-00007", "Seven"), ("ENT-00003", "Three"), ("legacy-x", "Legacy"),
                      ("ENT-00002-x", "Weird")):
        _sql(path, "INSERT INTO entitlements (data_source_id, catalog_id, name, source_column, source_value, "
                   "is_active, created_at) VALUES (1, ?, ?, 'c', ?, 1, '2026-01-01 00:00:00')", (cid, name, name))


def test_exactly_one_head():
    heads = ScriptDirectory.from_config(_alembic()).get_heads()
    assert len(heads) == 1, f"alembic heads must be one leaf, got {heads}"


def test_upgrade_from_0011_seeds_the_counter_from_the_max(db_path: Path):
    command.upgrade(_alembic(), "0011")
    _seed_0011_rows(db_path)
    assert _sql(db_path, "SELECT catalog_id FROM entitlements ORDER BY catalog_id") == [
        ("ENT-00002-x",), ("ENT-00003",), ("ENT-00007",), ("legacy-x",)]

    command.upgrade(_alembic(), "head")

    assert _sql(db_path, "SELECT version_num FROM alembic_version") == [("0012",)]
    assert _sql(db_path, "SELECT name, value FROM id_counters") == [("entitlements", 7)]

    import asyncio

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.counters import ENTITLEMENTS, next_id

    async def allocate() -> list[int]:
        engine = build_engine(f"sqlite+aiosqlite:///{db_path}")
        try:
            async with async_sessionmaker(engine, class_=AsyncSession, autoflush=False)() as s:
                return [await next_id(s, ENTITLEMENTS), await next_id(s, ENTITLEMENTS)]
        finally:
            await engine.dispose()

    assert asyncio.run(allocate()) == [8, 9]  # one past the highest existing, never an existing one


def test_downgrade_then_upgrade_seeds_the_same_again(db_path: Path):
    command.upgrade(_alembic(), "0011")
    _seed_0011_rows(db_path)
    command.upgrade(_alembic(), "head")
    command.downgrade(_alembic(), "0011")
    assert _sql(db_path, "SELECT COUNT(*) FROM sqlite_master WHERE name = 'id_counters'") == [(0,)]
    assert _sql(db_path, "SELECT COUNT(*) FROM entitlements") == [(4,)]  # data survives the downgrade

    command.upgrade(_alembic(), "head")

    assert _sql(db_path, "SELECT name, value FROM id_counters") == [("entitlements", 7)]
    assert _sql(db_path, "SELECT COUNT(*) FROM id_counters") == [(1,)]  # a re-run must not double-insert


def test_upgrade_head_on_an_empty_file_matches_the_models(db_path: Path):
    """The schema the migrations build == the schema the models declare, by
    table and column NAME. Types, nullability, unique constraints and indexes
    are not compared (a follow-up if that is wanted); the two halves of this
    file - a model column with no migration, the reverse - are caught."""
    command.upgrade(_alembic(), "head")
    models_path = db_path.parent / "create_all.db"
    models_engine = build_engine_sync(f"sqlite:///{models_path}")
    Base.metadata.create_all(models_engine)
    models_engine.dispose()

    def schema_of(url: str) -> dict[str, set[str]]:
        engine = build_engine_sync(url)
        try:
            with engine.connect() as conn:
                insp = inspect(conn)
                return {t: {c["name"] for c in insp.get_columns(t)} for t in insp.get_table_names()
                        if t != "alembic_version"}
        finally:
            engine.dispose()

    migrated = schema_of(f"sqlite:///{db_path}")
    models = schema_of(f"sqlite:///{models_path}")

    assert set(migrated) == set(models), (
        f"tables only in migrations: {set(migrated) - set(models)}; only in models: {set(models) - set(migrated)}")
    for table in sorted(models):
        assert migrated[table] == models[table], f"{table}: migrations {migrated[table]} vs models {models[table]}"
