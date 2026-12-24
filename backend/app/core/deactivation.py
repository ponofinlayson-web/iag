"""Login deactivation: the one path every "this person is now inactive"
write goes through (Identities tab, Users tab, SCIM), so no live login or
live session outlives the person it belongs to.

Sessions are stateless signed cookies - nothing to delete server-side.
Instead every login carries a `session_version` that the cookie embeds at
issue time; deactivation bumps the version and deps.get_current_user
refuses a cookie whose version is stale. Re-enabling a login later
therefore never resurrects a cookie issued before it was disabled.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit_service import append_audit
from app.models.identity import Identity
from app.models.user import User


def revoke_sessions(login: User) -> None:
    """Every cookie issued to this login so far dies at its next request.
    Called on deactivation, on re-enable, and on every credential change
    (self-service password change, admin reset) - including the caller's
    own cookie on a password change."""
    login.session_version = (login.session_version or 0) + 1


async def deactivate_logins(
    db: AsyncSession,
    ident: Identity,
    *,
    actor_id: int | None,
    actor_username: str,
    via: str = "identity_deactivated",
) -> int:
    """Disable every still-active login of `ident` inside the caller's
    transaction and return how many were; each one is audited on its own.
    Re-enabling stays an explicit admin action in the Users tab:
    reactivating the person never restores the login (least privilege).
    The caller commits."""
    logins = (
        await db.execute(select(User).where(User.identity_id == ident.id))
    ).scalars().all()
    count = 0
    for login in logins:
        if not login.is_active:
            continue
        login.is_active = False
        revoke_sessions(login)
        count += 1
        await append_audit(
            db,
            actor_id=actor_id,
            actor_username=actor_username,
            action="user_status_changed",
            entity_type="user",
            entity_id=login.id,
            details={"is_active": False, "via": via},
        )
    return count
