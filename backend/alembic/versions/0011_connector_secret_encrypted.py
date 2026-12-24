"""connector secrets: seal every stored plaintext under IAG_CONNECTOR_KEY
Revision ID: 0011
Revises: 0010
Create Date: 2026-12-24

Reverses the 2026-08-20 decision recorded in 0004 ("plaintext by USER
DECISION, D2 deferred"). Design: briefs/006-security-2a-design.md.

Data migration, not a schema change: every non-empty `connector_secret`
that is not already an `enc:v1:` envelope is sealed with the key the
process is running under (validated at boot by Settings). Rows already
sealed are left byte-for-byte alone, so the revision is idempotent.

Run with the app stopped and the key that the deployment will keep: a
replica that saves a connector meanwhile writes plaintext after this pass
and the next reader refuses it (vault.open never falls back to plaintext).

The reverse is NOT downgrade(): that would seal nothing back. Use
`python -m app.core.vault decrypt-all` (app stopped) and THEN
`alembic downgrade 0010`, in that order, so the downgrade never finds a
value it did not write.
"""
import sqlalchemy as sa
from alembic import op

from app.core import vault

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def _key() -> str:
    """The key this process runs under - the one the app will read with
    after the migration. Refuses to run without a valid key: sealing with
    an ephemeral or ad-hoc key would make every secret unreadable at the
    next restart (the one thing this migration must never do)."""
    from app.core.settings import Settings

    settings = Settings()
    return vault.validate_key(settings.connector_key, env=settings.env)


def upgrade() -> None:
    key = _key()
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, connector_secret FROM data_sources "
            "WHERE connector_secret IS NOT NULL AND connector_secret <> '' "
            "ORDER BY id"
        )
    ).all()
    sealed = 0
    foreign: list[int] = []
    for row_id, stored in rows:
        if stored.startswith(vault.PREFIX):
            continue  # already sealed (re-run, or a replica that wrote one)
        if stored.startswith("enc:"):
            # An envelope this build does not know (enc:v9:...). Sealing it
            # would double-wrap it and the next reader would hand the inner
            # envelope text to the adapter. Leave it; report it by id.
            foreign.append(row_id)
            continue
        bind.execute(
            sa.text("UPDATE data_sources SET connector_secret = :s WHERE id = :id"),
            {"s": vault.seal(stored, key), "id": row_id},
        )
        sealed += 1
    print(
        f"0011: sealed {sealed} connector secret(s); left {len(rows) - sealed - len(foreign)} "
        f"already sealed; foreign envelopes left untouched: {foreign or 'none'}"
    )


def downgrade() -> None:
    # Deliberately not a reverse: unsealing in a migration would put
    # plaintext back without the operator's explicit `decrypt-all`. See
    # the module docstring for the downgrade path.
    pass
