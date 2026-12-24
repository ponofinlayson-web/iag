"""Identity router: CRUD, CSV import/export."""
from __future__ import annotations
import csv
import io
import re
from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from app.core.audit_service import append_audit
from app.core.deactivation import deactivate_logins
from app.models.identity import Identity
from app.models.source import Account
from app.models.user import User
from app.routers.deps import AnyUser, CertAdminUser, DbSession
router = APIRouter(prefix="/api/identities", tags=["identities"])
IDENTITY_FIELDS = (
    "employee_id", "username", "email", "first_name", "last_name",
    "department", "job_title",
)
# Length caps mirror the identities columns (e-mail: the 254-character
# address limit). An over-long value answers 422 at the door instead of a
# database error at flush on PostgreSQL, and no pattern runs on unbounded text.
class IdentityIn(BaseModel):
    employee_id: str = Field(min_length=1, max_length=100)
    username: str | None = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=254)
    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    department: str | None = Field(default=None, max_length=100)
    job_title: str | None = Field(default=None, max_length=100)
    manager_employee_id: str | None = Field(default=None, max_length=100)
    # None means "not said". On PUT that keeps the current status, so a
    # call that only moves a person to another department can never flip
    # a deactivated person back to active - reactivation stays a
    # deliberate is_active=true. On POST None means active.
    is_active: bool | None = None
class IdentityOut(BaseModel):
    id: int
    employee_id: str
    username: str | None
    email: str | None
    first_name: str | None
    last_name: str | None
    department: str | None
    job_title: str | None = None
    manager_id: int | None
    # The manager as the key the API speaks (PUT takes manager_employee_id),
    # resolved server-side so clients never have to join it themselves.
    manager_employee_id: str | None = None
    is_active: bool
    source: str | None
    model_config = {"from_attributes": True}


async def _manager_map(db: DbSession, idents) -> dict[int, str]:
    """identity id -> employee_id for every manager referenced by `idents`
    (one query, independent of pagination)."""
    ids = {i.manager_id for i in idents if i.manager_id is not None}
    if not ids:
        return {}
    rows = await db.execute(
        select(Identity.id, Identity.employee_id).where(Identity.id.in_(ids))
    )
    return dict(rows.all())


def _out(ident: Identity, managers: dict[int, str]) -> dict:
    data = IdentityOut.model_validate(ident).model_dump()
    data["manager_employee_id"] = (
        managers.get(ident.manager_id) if ident.manager_id is not None else None
    )
    return data
async def _resolve_manager(db, manager_employee_id: str | None) -> int | None:
    if not manager_employee_id:
        return None
    m = (
        await db.execute(
            select(Identity).where(Identity.employee_id == manager_employee_id)
        )
    ).scalars().first()
    if m is None:
        raise HTTPException(400, f"Unknown manager_employee_id {manager_employee_id}")
    return m.id
async def _has_cycle(db: DbSession, identity_id: int, new_manager_id: int | None) -> bool:
    """True when making new_manager the manager of identity_id would close
    a loop (A -> B -> A): walk up the existing chain from the proposed
    manager; reaching identity_id means a cycle."""
    seen = set()
    current = new_manager_id
    while current is not None and current not in seen:
        if current == identity_id:
            return True
        seen.add(current)
        current = (await db.execute(select(Identity.manager_id).where(Identity.id == current))).scalar_one_or_none()
    return False


async def _check_cycle(db: DbSession, identity_id: int, new_manager_id: int | None) -> None:
    if await _has_cycle(db, identity_id, new_manager_id):
        raise HTTPException(400, "Manager cycle detected")


def _clean(value: str | None) -> str | None:
    """Blank means "not set" for optional identity fields - the same rule
    the CSV import applies, so a hand-typed "" never reaches a UNIQUE column."""
    return (value or "").strip() or None


def _clean_employee_id(value: str | None) -> str:
    """employee_id is the canonical join key (REQUIREMENTS 3.1): it is
    never stored padded and never stored blank. pydantic's min_length=1
    alone lets "   " through."""
    employee_id = (value or "").strip()
    if not employee_id:
        raise HTTPException(400, "employee_id is required")
    return employee_id


# local part, "@", then a domain whose dot has a character on each side. The
# class before "\." excludes the dot itself, so no two quantified runs can
# consume the same character and a failing value is rejected in linear time.
# (With one class shared by both runs - the first version - a value such as
# "a@!.!.!...! " backtracked quadratically; CodeQL, round 7.) \Z rather than
# $: $ also matches before a trailing newline, \Z only at the end.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+\Z")


def _check_email(email: str | None) -> None:
    """A hand-entered e-mail must at least be shaped like one - the browser's
    type="email" check never runs without a <form>, so the API is the only
    gate. Import paths (CSV, SCIM) are not policed here."""
    if email and not _EMAIL_RE.match(email):
        raise HTTPException(400, f"email {email!r} is not a valid address")


async def _find_taken(
    db: DbSession, *, username: str | None, email: str | None, exclude_id: int | None = None
) -> str | None:
    """'username' or 'email' when another identity already holds that
    value (both columns are UNIQUE), else None. One query for both."""
    clauses = []
    if username:
        clauses.append(Identity.username == username)
    if email:
        clauses.append(Identity.email == email)
    if not clauses:
        return None
    query = select(Identity.username, Identity.email).where(or_(*clauses))
    if exclude_id is not None:
        query = query.where(Identity.id != exclude_id)
    rows = (await db.execute(query)).all()
    if username and any(r.username == username for r in rows):
        return "username"
    if email and any(r.email == email for r in rows):
        return "email"
    return None


async def _reject_taken(db: DbSession, *, username: str | None, email: str | None,
                        exclude_id: int | None = None) -> None:
    """username and email are UNIQUE columns: answer 409 instead of
    letting a hand-entered duplicate surface as an IntegrityError 500."""
    label = await _find_taken(db, username=username, email=email, exclude_id=exclude_id)
    if label is not None:
        value = username if label == "username" else email
        raise HTTPException(409, f"{label} {value!r} is already in use")


async def _flush_or_409(db: DbSession, detail: str) -> None:
    """Race fallback. The friendly pre-checks can both pass when two
    requests are in flight; the UNIQUE constraints are the last word and
    must surface as 409, not 500. Rolls back - nothing half-written
    survives. (SQLite tests cannot reach this by contention; it is
    exercised by simulating a missed pre-check.)"""
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, detail) from exc


async def _snapshot(db: DbSession, ident: Identity) -> dict:
    """The mutable identity fields as the audit trail should name them
    (the manager by employee_id - the key admins speak)."""
    manager_employee_id = None
    if ident.manager_id is not None:
        manager_employee_id = (
            await db.execute(
                select(Identity.employee_id).where(Identity.id == ident.manager_id)
            )
        ).scalar_one_or_none()
    return {
        "employee_id": ident.employee_id,
        "username": ident.username,
        "email": ident.email,
        "first_name": ident.first_name,
        "last_name": ident.last_name,
        "department": ident.department,
        "job_title": ident.job_title,
        "manager_employee_id": manager_employee_id,
        "is_active": ident.is_active,
    }


async def _insert_identity(db: DbSession, body: "IdentityIn", actor: User) -> Identity:
    """Create a manual identity (source="manual") + its audit row. The
    caller commits - so `POST /api/users` can create person and login in
    one transaction. Shared by POST /api/identities and POST /api/users.
    `actor` is a session User: API keys are read-only, so no other
    principal shape can reach a write route."""
    employee_id = _clean_employee_id(body.employee_id)
    dup = (
        await db.execute(select(Identity).where(Identity.employee_id == employee_id))
    ).scalars().first()
    if dup:
        raise HTTPException(409, f"employee_id {employee_id} already exists")
    username, email = _clean(body.username), _clean(body.email)
    _check_email(email)
    await _reject_taken(db, username=username, email=email)
    manager_id = await _resolve_manager(db, _clean(body.manager_employee_id))
    ident = Identity(
        employee_id=employee_id,
        username=username,
        email=email,
        first_name=_clean(body.first_name),
        last_name=_clean(body.last_name),
        department=_clean(body.department),
        job_title=_clean(body.job_title),
        manager_id=manager_id,
        is_active=True if body.is_active is None else body.is_active,
        source="manual",
    )
    db.add(ident)
    await _flush_or_409(db, "employee_id, username or email is already in use")
    await append_audit(
        db,
        actor_id=actor.id,
        actor_username=actor.identity.username or "",
        action="identity_created",
        entity_type="identity",
        entity_id=ident.id,
        details={"employee_id": ident.employee_id},
    )
    return ident
@router.get("")
async def list_identities(
    db: DbSession,
    user: AnyUser,
    q: str = "",
    department: str = "",
    page: int = 1,
    page_size: int = 50,
    include_inactive: bool = False,
):
    # Default (and every pre-existing caller: typeaheads, tests) = active
    # people only. The Identities screen passes include_inactive=true so a
    # deactivated person stays visible - and reactivatable - instead of
    # vanishing from the only screen that could bring them back.
    filters = [] if include_inactive else [Identity.is_active == True]  # noqa: E712
    if q:
        like = f"%{q.lower()}%"
        filters.append(
            or_(
                func.lower(Identity.employee_id).like(like),
                func.lower(Identity.username).like(like),
                func.lower(Identity.email).like(like),
                func.lower(Identity.last_name).like(like),
            )
        )
    if department:
        filters.append(Identity.department == department)
    total = (
        await db.execute(select(func.count()).select_from(Identity).where(*filters))
    ).scalar_one()
    rows = (
        await db.execute(
            select(Identity)
            .where(*filters)
            .order_by(Identity.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    managers = await _manager_map(db, rows)
    return {
        "total": total,
        "page": page,
        "items": [_out(r, managers) for r in rows],
    }
@router.get("/export")
async def export_identities(db: DbSession, user: AnyUser):
    rows = (await db.execute(select(Identity).order_by(Identity.id))).scalars().all()
    def gen():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["employee_id", "username", "email", "first_name", "last_name",
                    "department", "job_title", "manager_employee_id", "is_active", "source"])
        manager_ids = {r.id: r.employee_id for r in rows}
        for r in rows:
            mgr = None
            if r.manager_id:
                mgr = manager_ids.get(r.manager_id)
            w.writerow([r.employee_id, r.username, r.email, r.first_name, r.last_name,
                        r.department, r.job_title, mgr, r.is_active, r.source])
        yield buf.getvalue()
    return StreamingResponse(gen(), media_type="text/csv")
@router.get("/{identity_id}")
async def get_identity(identity_id: int, db: DbSession, user: AnyUser):
    ident = await db.get(Identity, identity_id)
    if ident is None:
        raise HTTPException(404, "Identity not found")
    return _out(ident, await _manager_map(db, [ident]))
@router.post("")
async def create_identity(body: IdentityIn, db: DbSession, user: CertAdminUser):
    ident = await _insert_identity(db, body, user)
    await db.commit()
    return _out(ident, await _manager_map(db, [ident]))
@router.put("/{identity_id}")
async def update_identity(identity_id: int, body: IdentityIn, db: DbSession, user: CertAdminUser):
    ident = await db.get(Identity, identity_id)
    if ident is None:
        raise HTTPException(404, "Identity not found")
    before = await _snapshot(db, ident)
    employee_id = _clean_employee_id(body.employee_id)
    if employee_id != ident.employee_id:
        clash = (
            await db.execute(select(Identity).where(Identity.employee_id == employee_id))
        ).scalars().first()
        if clash:
            raise HTTPException(409, "employee_id already in use")
        ident.employee_id = employee_id
    username, email = _clean(body.username), _clean(body.email)
    if email != ident.email:
        # Only a *changed* e-mail is held to the shape rule: imports are not
        # policed, so a person provisioned by CSV/SCIM with e.g.
        # root@localhost must stay editable - and deactivatable, since the
        # screen PUTs the whole row (review PASS I S3).
        _check_email(email)
    await _reject_taken(db, username=username, email=email, exclude_id=identity_id)
    manager_id = await _resolve_manager(db, _clean(body.manager_employee_id))
    await _check_cycle(db, identity_id, manager_id)
    logins_deactivated = 0
    if body.is_active is False and ident.is_active:
        if identity_id == user.identity_id:
            raise HTTPException(400, "Cannot deactivate your own identity")
        # One act, one outcome - through the same helper the Users tab and
        # SCIM use: deactivating the person also deactivates their
        # login(s), so no live login outlives the person. Reactivating the
        # person does NOT restore logins - that stays an explicit admin
        # action in the Users tab (least privilege).
        logins_deactivated = await deactivate_logins(
            db, ident, actor_id=user.id, actor_username=user.identity.username or ""
        )
    ident.username = username
    ident.email = email
    ident.first_name = _clean(body.first_name)
    ident.last_name = _clean(body.last_name)
    ident.department = _clean(body.department)
    ident.job_title = _clean(body.job_title)
    ident.manager_id = manager_id
    if body.is_active is not None:
        ident.is_active = body.is_active
    after = await _snapshot(db, ident)
    # Race fallback for the SELECT-then-write checks above: let the UNIQUE
    # constraints speak here, as 409. (append_audit flushes first - an
    # IntegrityError raised there would otherwise be a 500.)
    await _flush_or_409(db, "employee_id, username or email is already in use")
    await append_audit(
        db,
        actor_id=user.id,
        actor_username=user.identity.username or "",
        action="identity_updated",
        entity_type="identity",
        entity_id=identity_id,
        details={
            "employee_id": ident.employee_id,
            "is_active": ident.is_active,
            "logins_deactivated": logins_deactivated,
            # what actually changed, before -> after, so a renamed login
            # name or a new manager can be reconstructed from the trail
            "changes": {
                key: {"from": before[key], "to": after[key]}
                for key in before if before[key] != after[key]
            },
        },
    )
    await db.commit()
    return _out(ident, await _manager_map(db, [ident]))
@router.delete("/{identity_id}")
async def delete_identity(identity_id: int, db: DbSession, user: CertAdminUser):
    ident = await db.get(Identity, identity_id)
    if ident is None:
        raise HTTPException(404, "Identity not found")
    # Referential guard: a person with a login or linked accounts is
    # deactivated, not deleted (the audit chain keeps actor ids; accounts
    # keep their owner). Answer 409 instead of an IntegrityError 500.
    # This also refuses deleting your own identity, emergently: every
    # authenticated principal has a login, so n_logins >= 1 for yourself.
    n_logins = await db.scalar(
        select(func.count()).select_from(User).where(User.identity_id == identity_id)
    )
    n_accounts = await db.scalar(
        select(func.count()).select_from(Account).where(Account.identity_id == identity_id)
    )
    if n_logins or n_accounts:
        raise HTTPException(
            409,
            f"Identity has {n_logins} login(s) and {n_accounts} linked account(s) - deactivate it instead of deleting",
        )
    employee_id = ident.employee_id
    await db.delete(ident)
    await append_audit(
        db,
        actor_id=user.id,
        actor_username=user.identity.username or "",
        action="identity_deleted",
        entity_type="identity",
        entity_id=identity_id,
        details={"employee_id": employee_id},
    )
    await db.commit()
    return {"ok": True}
@router.post("/import")
async def import_identities(file: UploadFile, db: DbSession, user: CertAdminUser):
    """CSV import with upsert-by-employee_id semantics and full row report.
    A row that would clash (username / e-mail already in use) or close a
    manager cycle is reported on its own line and skipped - the rest of
    the file still imports, and nothing reaches an IntegrityError 500."""
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "File must be UTF-8 CSV")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or "employee_id" not in reader.fieldnames:
        raise HTTPException(400, "CSV must include an employee_id column")
    created, updated, errors = 0, 0, []

    def _taken(lineno: int, label: str, value: str | None) -> None:
        errors.append({"line": lineno, "error": f"{label} {value!r} is already in use"})

    for lineno, row in enumerate(reader, start=2):
        employee_id = (row.get("employee_id") or "").strip()
        if not employee_id:
            errors.append({"line": lineno, "error": "empty employee_id"})
            continue
        username, email = _clean(row.get("username")), _clean(row.get("email"))
        manager_id = None
        mgr_key = _clean(row.get("manager_employee_id"))
        if mgr_key == employee_id:
            errors.append({"line": lineno, "error": "manager cycle detected"})
            continue
        if mgr_key:
            m = (
                await db.execute(
                    select(Identity).where(Identity.employee_id == mgr_key)
                )
            ).scalars().first()
            if m is None:
                errors.append({"line": lineno, "error": f"unknown manager {mgr_key}"})
                continue
            manager_id = m.id
        existing = (
            await db.execute(
                select(Identity).where(Identity.employee_id == employee_id)
            )
        ).scalars().first()
        if existing:
            # upsert: a blank cell keeps the stored value
            new_username = username or existing.username
            new_email = email or existing.email
            label = await _find_taken(
                db, username=new_username, email=new_email, exclude_id=existing.id
            )
            if label:
                _taken(lineno, label, new_username if label == "username" else new_email)
                continue
            new_manager = manager_id if manager_id else existing.manager_id
            if await _has_cycle(db, existing.id, new_manager):
                errors.append({"line": lineno, "error": "manager cycle detected"})
                continue
            existing.username = new_username
            existing.email = new_email
            existing.first_name = _clean(row.get("first_name")) or existing.first_name
            existing.last_name = _clean(row.get("last_name")) or existing.last_name
            existing.department = _clean(row.get("department")) or existing.department
            existing.job_title = _clean(row.get("job_title")) or existing.job_title
            existing.manager_id = new_manager
            # flush so later rows' duplicate / cycle checks see this row too
            # (autoflush is off: without it a two-row file plants A <-> B)
            await _flush_or_409(
                db, "a CSV row clashed with an existing identity (employee_id, username or email) - re-import"
            )
            updated += 1
        else:
            # A brand-new row cannot close a cycle: nothing points at an
            # id that does not exist yet. Only the update branch needs the walk.
            label = await _find_taken(db, username=username, email=email)
            if label:
                _taken(lineno, label, username if label == "username" else email)
                continue
            ident = Identity(
                employee_id=employee_id,
                username=username,
                email=email,
                first_name=_clean(row.get("first_name")),
                last_name=_clean(row.get("last_name")),
                department=_clean(row.get("department")),
                job_title=_clean(row.get("job_title")),
                manager_id=manager_id,
                source="csv",
            )
            db.add(ident)
            # flush so later rows can resolve this identity as manager
            await _flush_or_409(
                db, "a CSV row clashed with an existing identity (employee_id, username or email) - re-import"
            )
            created += 1
    await append_audit(
        db,
        actor_id=user.id,
        actor_username=user.identity.username or "",
        action="identity_import",
        entity_type="identity",
        entity_id=None,
        details={"created": created, "updated": updated, "errors": len(errors)},
    )
    await db.commit()
    return {"created": created, "updated": updated, "errors": errors}
