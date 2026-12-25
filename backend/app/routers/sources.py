"""Data source and account router."""
from __future__ import annotations
import asyncio
import csv
import io
import json
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from app.core.audit_service import append_audit
from app.core import vault
from app.core.connectors import get_adapter
from app.core.counters import ENTITLEMENTS, next_id
from app.core.settings import Settings
from app.core.sync_worker import enqueue_manual
from app.models.entitlement import Entitlement
from app.models.identity import Identity, utcnow
from app.models.sod import SodRule
from app.models.source import Account, DataSource, SourceType
from app.models.sync import SyncRun
from app.routers.deps import AnyUser, CertAdminUser, DbSession, get_settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sources", tags=["sources"])
PRIVILEGE_LEVELS = {"low", "moderate", "high", "very_high"}
class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    source_type: str
    description: str | None = None
    owner_employee_id: str | None = None
class SourceUpdate(BaseModel):
    """Partial update: keys that are ABSENT keep their stored value, so a
    partial PUT cannot silently wipe fields. An explicit null or blank
    clears where clearing is meaningful (description, owner); the boolean
    is_active has no "cleared" state, so an explicit null is a no-op."""
    name: str | None = Field(default=None, min_length=1, max_length=255)
    source_type: str | None = None
    description: str | None = None
    owner_employee_id: str | None = None
    is_active: bool | None = None
class LinkIn(BaseModel):
    identity_id: int
class BulkLinkIn(BaseModel):
    match_on: str = Field(pattern="^(username|email)$")
class ConnectorIn(BaseModel):
    config: dict
    secret: str = ""
    sync_interval_minutes: int | None = Field(default=None, ge=1, le=525600)


def _stored_config(s: DataSource) -> dict:
    """Parsed connector config, tolerating a malformed or empty blob.

    put_connector writes `json.dumps(config)`, so an admin who blanks every
    key leaves the string "{}" behind - which is TRUTHY. Testing
    `s.connector_config` directly therefore reports a cleared connector as
    still configured, and makes "clear the config before retyping" an
    impossible instruction to follow.
    """
    if not s.connector_config:
        return {}
    try:
        parsed = json.loads(s.connector_config)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _connector_block(s: DataSource, last_run_status: str | None) -> dict:
    config = _stored_config(s)
    return {
        "configured": bool(config),
        # Non-secret config echo so the UI can prefill the connector
        # panel; the secret stays write-only (has_secret only).
        "config": config,
        "interval_minutes": s.sync_interval_minutes,
        "next_sync_at": s.next_sync_at.isoformat() if s.next_sync_at else None,
        "has_secret": bool(s.connector_secret),
        "last_run_status": last_run_status,
    }


async def _latest_run_status(db, source_id: int) -> str | None:
    row = (
        await db.execute(
            select(SyncRun.status).where(SyncRun.data_source_id == source_id)
            .order_by(SyncRun.id.desc()).limit(1)
        )
    ).scalar_one_or_none()
    return row
@router.get("")
async def list_sources(db: DbSession, user: AnyUser):
    rows = (await db.execute(select(DataSource).order_by(DataSource.id))).scalars().all()
    # latest run status per source, dialect-portable (DISTINCT ON is PG-only)
    last_status: dict[int, str] = {}
    for sid, status in (await db.execute(
        select(SyncRun.data_source_id, SyncRun.status).order_by(SyncRun.id)
    )).all():
        last_status[sid] = status
    # Owner resolution in one query: the owner drives source_owner reviewer
    # resolution, so a client must be able to see who it is.
    owner_ids = {s.owner_identity_id for s in rows if s.owner_identity_id}
    owners: dict[int, dict] = {}
    if owner_ids:
        for i in (await db.execute(select(Identity).where(Identity.id.in_(owner_ids)))).scalars().all():
            owners[i.id] = {"identity_id": i.id, "employee_id": i.employee_id, "username": i.username}
    out = []
    for s in rows:
        account_count = (
            await db.execute(select(func.count()).select_from(Account).where(Account.data_source_id == s.id))
        ).scalar_one()
        unlinked = (
            await db.execute(
                select(func.count()).select_from(Account).where(
                    Account.data_source_id == s.id, Account.identity_id.is_(None)
                )
            )
        ).scalar_one()
        out.append({
            "id": s.id,
            "name": s.name,
            "source_type": s.source_type.value if s.source_type else None,
            "description": s.description,
            "is_active": s.is_active,
            "account_count": account_count,
            "unlinked_count": unlinked,
            "owner_identity_id": s.owner_identity_id,
            "owner": owners.get(s.owner_identity_id),
            "connector": _connector_block(s, last_status.get(s.id)),
        })
    return {"items": out}
@router.post("")
async def create_source(body: SourceIn, db: DbSession, user: CertAdminUser):
    try:
        stype = SourceType(body.source_type)
    except ValueError:
        raise HTTPException(400, "Unsupported source_type")
    dup = (await db.execute(select(DataSource).where(DataSource.name == body.name))).scalars().first()
    if dup:
        raise HTTPException(409, "Source name already exists")
    owner_id = None
    if body.owner_employee_id:
        owner = (
            await db.execute(select(Identity).where(Identity.employee_id == body.owner_employee_id))
        ).scalars().first()
        if owner is None:
            raise HTTPException(400, "Unknown owner")
        owner_id = owner.id
    src = DataSource(name=body.name, source_type=stype, description=body.description, owner_identity_id=owner_id)
    db.add(src)
    await db.flush()
    await append_audit(db, actor_id=user.id, actor_username=user.identity.username or "",
                       action="source_created", entity_type="data_source", entity_id=src.id,
                       details={"name": src.name, "type": stype.value})
    await db.commit()
    return {"id": src.id, "name": src.name}
@router.put("/{source_id}")
async def update_source(source_id: int, body: SourceUpdate, db: DbSession, user: CertAdminUser):
    """Update source metadata. This is the U in the CRUD REQUIREMENTS 4
    promises; it was missing, so a source's owner could only be chosen at
    creation time and never corrected (which silently broke source_owner
    reviewer resolution for every existing source)."""
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    changes: dict = {}

    if body.name is not None and body.name != s.name:
        dup = (await db.execute(
            select(DataSource).where(DataSource.name == body.name, DataSource.id != source_id)
        )).scalars().first()
        if dup:
            raise HTTPException(409, "Source name already exists")
        changes["name"] = {"from": s.name, "to": body.name}
        s.name = body.name

    if body.source_type is not None:
        try:
            stype = SourceType(body.source_type)
        except ValueError:
            raise HTTPException(400, "Unsupported source_type")
        if stype != s.source_type:
            # A connector config is type-specific; retyping underneath it
            # would leave the worker holding config for a different adapter.
            # The secret is as type-specific as the config, and blanking
            # every key through PUT empties only the config. Both must go.
            if _stored_config(s) or s.connector_secret:
                raise HTTPException(
                    409, "Clear the connector config and secret before changing source_type "
                         "(DELETE /api/sources/{id}/connector)")
            changes["source_type"] = {
                "from": s.source_type.value if s.source_type else None, "to": stype.value}
            s.source_type = stype

    # `str | None = None` makes an explicit JSON null indistinguishable from
    # an omitted key, so "absent keeps the stored value" has to be decided on
    # model_fields_set, not on None. Same pattern as put_connector below.
    if "description" in body.model_fields_set:
        new_desc = (body.description or "").strip() or None
        if new_desc != s.description:
            changes["description"] = {"from": s.description, "to": new_desc}
            s.description = new_desc

    if "is_active" in body.model_fields_set and body.is_active is not None:
        if body.is_active != s.is_active:
            changes["is_active"] = {"from": s.is_active, "to": body.is_active}
            s.is_active = body.is_active

    if "owner_employee_id" in body.model_fields_set:
        wanted = (body.owner_employee_id or "").strip()
        # Audit in employee ids on BOTH sides. Recording the identity PK on
        # one side and the employee id on the other makes the audit-of-record
        # read as a change even when the owner did not change.
        old_employee_id = None
        if s.owner_identity_id is not None:
            old_ident = await db.get(Identity, s.owner_identity_id)
            old_employee_id = old_ident.employee_id if old_ident else None
        if not wanted:
            # explicit null or blank clears the owner
            if s.owner_identity_id is not None:
                changes["owner_employee_id"] = {"from": old_employee_id, "to": None}
                s.owner_identity_id = None
        else:
            owner = (await db.execute(
                select(Identity).where(Identity.employee_id == wanted)
                .order_by(Identity.id)
            )).scalars().first()
            if owner is None:
                raise HTTPException(400, "Unknown owner")
            if owner.id != s.owner_identity_id:
                changes["owner_employee_id"] = {"from": old_employee_id, "to": wanted}
                s.owner_identity_id = owner.id

    if changes:
        await append_audit(db, actor_id=user.id, actor_username=user.identity.username or "",
                           action="source_updated", entity_type="data_source", entity_id=source_id,
                           details={"changes": changes})
        await db.commit()
    # Echo the fields this endpoint can change, so a client need not GET to
    # confirm what it just set.
    return {"id": s.id, "name": s.name, "is_active": s.is_active,
            "source_type": s.source_type.value if s.source_type else None,
            "description": s.description,
            "owner_identity_id": s.owner_identity_id,
            "changed": sorted(changes.keys())}


@router.get("/{source_id}")
async def get_source(source_id: int, db: DbSession, user: AnyUser):
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    owner = None
    if s.owner_identity_id:
        oi = await db.get(Identity, s.owner_identity_id)
        if oi is not None:
            owner = {"identity_id": oi.id, "employee_id": oi.employee_id, "username": oi.username}
    return {"id": s.id, "name": s.name,
            "source_type": s.source_type.value if s.source_type else None,
            "description": s.description, "is_active": s.is_active,
            "owner_identity_id": s.owner_identity_id, "owner": owner,
            "connector": _connector_block(s, await _latest_run_status(db, source_id))}
@router.delete("/{source_id}")
async def delete_source(source_id: int, db: DbSession, user: CertAdminUser):
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    name = s.name

    # An ACTIVE SoD rule that points at this catalog blocks the delete: the
    # rule's FKs are ON DELETE CASCADE, so going ahead would silently remove
    # it (or leave it evaluating to nothing). Count and name what goes first -
    # the DB-level cascades are invisible to the ORM afterwards.
    catalog_ids = select(Entitlement.id).where(Entitlement.data_source_id == source_id)
    rules = (await db.execute(
        select(SodRule).where(SodRule.is_active.is_(True))
        .where((SodRule.entitlement_a_id.in_(catalog_ids))
               | (SodRule.entitlement_b_id.in_(catalog_ids)))
        .order_by(SodRule.name))).scalars().all()
    if rules:
        names = ", ".join(r.name for r in rules)
        raise HTTPException(
            409, f"Source is referenced by active SoD rule(s): {names}. "
                 "Deactivate or retarget the rule(s) before deleting the source.")
    inactive = (await db.execute(
        select(SodRule.name).where(SodRule.is_active.is_(False))
        .where((SodRule.entitlement_a_id.in_(catalog_ids))
               | (SodRule.entitlement_b_id.in_(catalog_ids)))
        .order_by(SodRule.name))).scalars().all()
    n_accounts = (await db.execute(
        select(func.count()).select_from(Account)
        .where(Account.data_source_id == source_id))).scalar_one()
    n_entitlements = (await db.execute(
        select(func.count()).select_from(Entitlement)
        .where(Entitlement.data_source_id == source_id))).scalar_one()

    await db.delete(s)
    await append_audit(db, actor_id=user.id, actor_username=user.identity.username or "",
                       action="source_deleted", entity_type="data_source", entity_id=source_id,
                       details={"name": name, "accounts_deleted": n_accounts,
                                "entitlements_deleted": n_entitlements,
                                "rules_removed": list(inactive)})
    await db.commit()
    return {"ok": True}
@router.get("/{source_id}/accounts")
async def list_accounts(source_id: int, db: DbSession, user: AnyUser,
                        linked: str = "all", page: int = 1, page_size: int = 50):
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    filters = [Account.data_source_id == source_id]
    if linked == "unlinked":
        filters.append(Account.identity_id.is_(None))
    elif linked == "linked":
        filters.append(Account.identity_id.is_not(None))
    total = (await db.execute(select(func.count()).select_from(Account).where(*filters))).scalar_one()
    rows = (await db.execute(
        select(Account).where(*filters).order_by(Account.id)
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    ent_ids = {a.entitlement_id for a in rows if a.entitlement_id}
    ents = {}
    if ent_ids:
        eres = await db.execute(select(Entitlement).where(Entitlement.id.in_(ent_ids)))
        ents = {e.id: e for e in eres.scalars().all()}
    items = []
    for a in rows:
        e = ents.get(a.entitlement_id)
        items.append({
            "id": a.id,
            "account_value": a.account_value,
            "account_type": a.account_type,
            "identity_id": a.identity_id,
            "entitlement_name": e.name if e else None,
            "privilege_level": a.privilege_level,
            "last_seen_at": a.last_seen_at.isoformat() if a.last_seen_at else None,
        })
    return {"total": total, "page": page, "items": items}
@router.put("/{source_id}/accounts/{account_id}/link")
async def link_account(source_id: int, account_id: int, body: LinkIn, db: DbSession, user: CertAdminUser):
    a = await db.get(Account, account_id)
    if a is None or a.data_source_id != source_id:
        raise HTTPException(404, "Account not found")
    ident = await db.get(Identity, body.identity_id)
    if ident is None:
        raise HTTPException(400, "Unknown identity")
    a.identity_id = ident.id
    await append_audit(db, actor_id=user.id, actor_username=user.identity.username or "",
                       action="account_linked", entity_type="account", entity_id=account_id,
                       details={"identity_id": ident.id})
    await db.commit()
    return {"ok": True}
@router.post("/{source_id}/accounts/bulk-link")
async def bulk_link(source_id: int, body: BulkLinkIn, db: DbSession, user: CertAdminUser):
    accounts = (
        await db.execute(select(Account).where(
            Account.data_source_id == source_id, Account.identity_id.is_(None)))
    ).scalars().all()
    if body.match_on == "username":
        idents = {
            i.username: i.id
            for i in (await db.execute(select(Identity).where(Identity.username.is_not(None)))).scalars().all()
        }
    else:
        idents = {
            i.email: i.id
            for i in (await db.execute(select(Identity).where(Identity.email.is_not(None)))).scalars().all()
        }
    linked = 0
    for a in accounts:
        ident_id = idents.get(a.account_value)
        if ident_id:
            a.identity_id = ident_id
            linked += 1
    await append_audit(db, actor_id=user.id, actor_username=user.identity.username or "",
                       action="account_bulk_link", entity_type="data_source", entity_id=source_id,
                       details={"match_on": body.match_on, "linked": linked})
    await db.commit()
    return {"linked": linked, "considered": len(accounts)}
@router.post("/{source_id}/upload")
async def upload_csv(source_id: int, file: UploadFile, db: DbSession, user: CertAdminUser,
                     account_column: str = "account", entitlement_column: str = "entitlement",
                     privilege_column: str = "privilege"):
    """CSV snapshot import: natural-key upsert for entitlements, per-(source,value)
    upsert for accounts. This is v1's best idea, kept intact."""
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "File must be UTF-8 CSV")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or account_column not in reader.fieldnames:
        raise HTTPException(400, f"CSV must include an {account_column} column")
    if entitlement_column not in (reader.fieldnames or []):
        raise HTTPException(400, f"CSV must include an {entitlement_column} column")
    seq = 0  # the last catalog number allocated, for the 409 message below
    try:
        now = utcnow()
        created_acc, created_ent = 0, 0
        # One account carries ONE entitlement reference (REQUIREMENTS 3.3), so a
        # snapshot that repeats an account value necessarily supersedes the earlier
        # row. Count those instead of silently dropping them.
        superseded = 0
        for row in reader:
            account_value = (row.get(account_column) or "").strip()
            if not account_value:
                continue
            ent_name = (row.get(entitlement_column) or "").strip()
            ent = None
            if ent_name:
                natural = ent_name.lower()
                ent = (
                    await db.execute(select(Entitlement).where(
                        Entitlement.data_source_id == source_id,
                        Entitlement.source_column == entitlement_column,
                        Entitlement.source_value == natural,
                    ))
                ).scalars().first()
                if ent is None:
                    seq = await next_id(db, ENTITLEMENTS)
                    ent = Entitlement(
                        data_source_id=source_id,
                        catalog_id=f"ENT-{seq:05d}",
                        name=ent_name,
                        source_column=entitlement_column,
                        source_value=natural,
                        last_seen_at=now,
                    )
                    db.add(ent)
                    await db.flush()
                    created_ent += 1
                else:
                    ent.last_seen_at = now
            privilege = (row.get(privilege_column) or "").strip().lower() or None
            if privilege and privilege not in PRIVILEGE_LEVELS:
                privilege = None
            acc = (
                await db.execute(select(Account).where(
                    Account.data_source_id == source_id, Account.account_value == account_value))
            ).scalars().first()
            if acc is None:
                db.add(Account(
                    data_source_id=source_id,
                    account_value=account_value,
                    account_type="username",
                    entitlement_id=ent.id if ent else None,
                    privilege_level=privilege,
                    last_seen_at=now,
                ))
                # Flush, or a later row for the SAME account value still SELECTs
                # nothing and queues a second INSERT that violates
                # uq_account_per_source at commit. (The entitlement branch above
                # already flushes for the same reason.)
                await db.flush()
                created_acc += 1
            else:
                # Only a REPLACEMENT is a supersede. A first assignment
                # (account existed with entitlement_id NULL) must not be counted,
                # or the audit trail reports drops that never happened.
                if ent is not None and acc.entitlement_id is not None and acc.entitlement_id != ent.id:
                    superseded += 1
                acc.entitlement_id = ent.id if ent else acc.entitlement_id
                acc.privilege_level = privilege or acc.privilege_level
                acc.last_seen_at = now
        await append_audit(db, actor_id=user.id, actor_username=user.identity.username or "",
                           action="source_upload", entity_type="data_source", entity_id=source_id,
                           details={"accounts_created": created_acc, "entitlements_created": created_ent,
                                    "entitlements_superseded": superseded})
        await db.commit()
    except IntegrityError as exc:
        # The UNIQUE(catalog_id) backstop fired: the counter is behind the data
        # (a row inserted outside the allocator, a restore with a stale counter).
        # Nothing of this upload was written; say which id collided, never 500.
        await db.rollback()
        allocated = f"ENT-{seq:05d}" if seq else None
        existing = None
        if allocated is not None:
            existing = (await db.execute(
                select(Entitlement.id).where(Entitlement.catalog_id == allocated)
            )).scalar_one_or_none()
        if existing is not None:
            raise HTTPException(
                409, f"catalog id {allocated} already exists; the counter is behind "
                     f"the data - nothing was written")
        logger.warning("upload %s: integrity error, rolled back: %s", source_id, exc.orig)
        raise HTTPException(409, "the upload conflicted with existing data - nothing was written")
    return {"accounts_created": created_acc, "entitlements_created": created_ent,
            "entitlements_superseded": superseded}


@router.put("/{source_id}/connector")
async def put_connector(
    source_id: int, body: ConnectorIn, db: DbSession, user: CertAdminUser,
    settings: Settings = Depends(get_settings),
):
    """Set connector config + secret + interval. Config is MERGED against
    the stored config: keys absent from the request keep their stored
    values, keys present-but-blank are cleared — so a partial PUT can
    no longer silently wipe fields (blank-string vs missing-key is the
    whole contract; an explicit JSON null clears like a blank). An empty
    `secret` keeps the stored secret, since a blank cannot be told apart
    from "unset" on a write-only value — DELETE /connector drops it.
    Adapter validate() runs synchronously (timeout-bounded) BEFORE saving
    — misconfig dies here, not at 03:00 in the worker (validate_smtp
    philosophy)."""
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    if s.source_type not in (SourceType.LDAP, SourceType.ENTRA, SourceType.SQL):
        raise HTTPException(400, f"Source type {s.source_type.value} does not support connectors")
    try:
        adapter = get_adapter(s.source_type.value)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    # Same emptiness rule as everywhere else: a malformed or non-dict blob
    # must not 500 here, and it must not be merged as if it were config.
    stored_config = _stored_config(s)
    config = {k: v for k, v in {**stored_config, **body.config}.items()
              if v is not None and v != ""}
    # `secret` is write-only and has no absent-vs-blank distinction (both
    # arrive as ""): blank KEEPS the stored secret, only DELETE /connector
    # clears it. The stored value is sealed, so the adapter validates the
    # opened plaintext - a wrong/rotated key surfaces here as a 400.
    try:
        secret = body.secret or vault.open(s.connector_secret, vault.key_for(settings))
    except (vault.ConnectorKeyError, ValueError) as exc:
        raise HTTPException(400, str(exc))
    try:
        await asyncio.wait_for(
            asyncio.to_thread(adapter.validate, config, secret),
            timeout=settings.connector_timeout_seconds,
        )
    except asyncio.TimeoutError:
        raise HTTPException(
            400, f"connector validation timed out ({settings.connector_timeout_seconds}s)"
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:  # noqa: BLE001 - any wire error is a 400 here
        raise HTTPException(400, f"connector validation failed: {exc}")
    s.connector_config = json.dumps(config)
    if body.secret:
        s.connector_secret = vault.seal(body.secret, vault.key_for(settings))
    if "sync_interval_minutes" in body.model_fields_set:
        s.sync_interval_minutes = body.sync_interval_minutes
        s.next_sync_at = utcnow() if body.sync_interval_minutes else None
    await append_audit(db, actor_id=user.id, actor_username=user.identity.username or "",
                       action="source_connector_configured", entity_type="data_source",
                       entity_id=source_id,
                       details={"type": s.source_type.value,
                                "interval_minutes": s.sync_interval_minutes,
                                "secret_changed": bool(body.secret)})
    await db.commit()
    return {"ok": True, "validated": True}


@router.delete("/{source_id}/connector")
async def delete_connector(source_id: int, db: DbSession, user: CertAdminUser):
    """Clear connector config, secret, and schedule.

    Without this, the 409 on retyping a connected source ("clear the
    connector config first") instructs an action that cannot be performed:
    put_connector merges and can never store an empty config, and nothing
    else clears it. A source can also be returned to plain CSV upload this
    way.
    """
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    if s.source_type not in (SourceType.LDAP, SourceType.ENTRA, SourceType.SQL):
        raise HTTPException(400, f"Source type {s.source_type.value} does not support connectors")
    if not _stored_config(s) and not s.connector_secret and s.sync_interval_minutes is None:
        return {"ok": True, "cleared": False}
    # Record what was actually dropped, like the round-1 owner fix.
    cleared = {"type": s.source_type.value,
               "had_secret": bool(s.connector_secret),
               "interval_minutes": s.sync_interval_minutes}
    # Not a cancel: a run that already claimed this source finishes with the
    # config it loaded into memory. Only the NEXT claim is prevented.
    s.connector_config = None
    s.connector_secret = None
    s.sync_interval_minutes = None
    s.next_sync_at = None
    await append_audit(db, actor_id=user.id, actor_username=user.identity.username or "",
                       action="source_connector_cleared", entity_type="data_source",
                       entity_id=source_id, details=cleared)
    await db.commit()
    return {"ok": True, "cleared": True}


@router.post("/{source_id}/sync")
async def trigger_sync(source_id: int, db: DbSession, user: CertAdminUser):
    """Enqueue a manual run now. 409 if one is already in-flight; 400 if
    the source type has no adapter or is not configured."""
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    try:
        get_adapter(s.source_type.value)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    # `_stored_config`, not raw truthiness: a stored "{}" is truthy but is
    # not a configuration, and would otherwise enqueue a run the UI shows
    # as "not configured".
    if not _stored_config(s):
        raise HTTPException(400, "Source has no connector config; set it first")
    run = await enqueue_manual(db, source_id)
    if run is None:
        raise HTTPException(409, "A sync run is already in-flight for this source")
    return {"run_id": run.id}


@router.get("/{source_id}/syncs")
async def list_syncs(source_id: int, db: DbSession, user: AnyUser,
                     page: int = 1, page_size: int = 20):
    s = await db.get(DataSource, source_id)
    if s is None:
        raise HTTPException(404, "Source not found")
    total = (await db.execute(
        select(func.count()).select_from(SyncRun)
        .where(SyncRun.data_source_id == source_id)
    )).scalar_one()
    rows = (await db.execute(
        select(SyncRun).where(SyncRun.data_source_id == source_id)
        .order_by(SyncRun.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    return {"total": total, "page": page, "items": [_run_out(r) for r in rows]}


def _run_out(r: SyncRun) -> dict:
    import json as _json
    return {
        "id": r.id,
        "data_source_id": r.data_source_id,
        "status": r.status,
        "triggered_by": r.triggered_by,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        "stats": _json.loads(r.stats) if r.stats else None,
        "error": r.error,
    }
