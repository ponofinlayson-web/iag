"""Sequence numbers from a counter row, for ids that must never be reused.

`COUNT(*) + 1` is not a sequence: delete the highest row and the next insert
reuses its number with certainty, not only in a race. A counter row is
incremented in the same transaction as the insert it serves, so a rolled-back
insert rolls the counter back too (no number is burned), while a committed one
can never be handed out again.

Atomicity is the database's: `UPDATE ... RETURNING` locks the row on
PostgreSQL until the transaction ends, and SQLite has a single writer. Both
engines the project runs on support RETURNING on UPDATE and INSERT.
"""
from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models.counter import IdCounter

#: The counter behind `Entitlement.catalog_id` (`ENT-00001`).
ENTITLEMENTS = "entitlements"


async def _bump(db: AsyncSession, name: str) -> int | None:
    return (
        await db.execute(
            update(IdCounter)
            .where(IdCounter.name == name)
            .values(value=IdCounter.value + 1)
            .returning(IdCounter.value)
        )
    ).scalar_one_or_none()


async def next_id(db: AsyncSession, name: str) -> int:
    """Reserve and return the next number of the counter `name`."""
    bumped = await _bump(db, name)
    if bumped is not None:
        return bumped
    # No row yet: create it with ON CONFLICT DO NOTHING, so two concurrent
    # first-callers never abort the transaction. RETURNING yields a row only
    # for the caller whose insert happened; the other bumps the winner's row.
    dialect = db.bind.dialect.name if db.bind is not None else ""
    stmt = (sqlite_insert if dialect == "sqlite" else pg_insert)(IdCounter)
    created = (
        await db.execute(
            stmt.values(name=name, value=1)
            .on_conflict_do_nothing(index_elements=["name"])
            .returning(IdCounter.value)
        )
    ).scalar_one_or_none()
    if created is not None:
        return created
    again = await _bump(db, name)
    assert again is not None, f"counter {name!r} vanished between insert and update"
    return again
