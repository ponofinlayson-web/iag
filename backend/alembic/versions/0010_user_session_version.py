"""users.session_version: a cookie stays dead after its login is re-enabled
Revision ID: 0010
Revises: 0009
Create Date: 2026-12-23
"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Guarded like 0004/0008: 0001 builds `users` from CURRENT metadata
    # (create_all), so on a fresh volume the column already exists by the
    # time this revision runs and a blind add_column would die. Existing
    # volumes get it here. Every login starts at 0, which is also the
    # version claimed by cookies issued before this revision (none), so
    # the upgrade logs nobody out.
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "session_version" not in {c["name"] for c in insp.get_columns("users")}:
        op.add_column(
            "users",
            sa.Column("session_version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )


def downgrade() -> None:
    op.drop_column("users", "session_version")
