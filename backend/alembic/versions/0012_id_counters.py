"""id_counters: sequence semantics for Entitlement.catalog_id

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-24

`catalog_id` was `COUNT(*) + 1` at both sites that create an entitlement.
That is not a sequence: delete the highest row and the next insert reuses
its number with certainty, not only under a race (REQUIREMENTS 3.4 wants a
stable, never-reused catalog id; the UNIQUE index cannot catch a reuse of a
deleted number, because the row that would collide is gone).

Sequence semantics without a PostgreSQL sequence (the tests run on SQLite):
one counter row per table in `id_counters`, bumped atomically with
`UPDATE ... RETURNING` in the insert's own transaction. The allocator is
`app.core.counters.next_id`.

The seed is MAX, not COUNT: the counter starts at the highest number any
existing catalog id carries, so the first id after this migration is one
past it - never an existing one. Catalog ids that are not `ENT-<digits>`
are ignored by the seed; the allocator only ever writes that shape.

Downgrade drops the table. It does not touch catalog ids: they are data.
"""
import re

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

_COUNTER = "entitlements"
_CATALOG_ID = re.compile(r"^ENT-(\d{1,16})$")


def _highest_catalog_number(conn: sa.Connection) -> int:
    """The highest number any `ENT-<digits>` catalog id carries, 0 if none.

    Done in Python, not SQL: the catalog is small, and a portable digit test
    does not exist (`GLOB` is SQLite, `~` is PostgreSQL, CAST raises on PG).
    """
    ids = conn.execute(sa.text("SELECT catalog_id FROM entitlements")).scalars()
    numbers = [int(m.group(1)) for i in ids if (m := _CATALOG_ID.match(i or ""))]
    return max(numbers, default=0)


def upgrade() -> None:
    op.create_table(
        "id_counters",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("value", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )
    conn = op.get_bind()
    highest = _highest_catalog_number(conn)
    if highest > 0:
        conn.execute(
            sa.text("INSERT INTO id_counters (name, value) VALUES (:name, :value)"),
            {"name": _COUNTER, "value": highest},
        )


def downgrade() -> None:
    op.drop_table("id_counters")
