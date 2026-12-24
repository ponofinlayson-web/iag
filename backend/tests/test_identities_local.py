"""Local identity management (admin guide 4.2: create / edit / deactivate /
delete from the Identities tab): duplicates answer 409 instead of a 500
IntegrityError, blank optional fields are stored as NULL, and a person with
a login or linked accounts cannot be deleted (deactivate instead).
"""
import asyncio
import time

import pytest
from fastapi import HTTPException

from app.models.source import Account
from app.routers.identities import _check_email


def _post(admin_client, **fields):
    return admin_client.post("/api/identities", json=fields)


def test_create_duplicates_and_blank_fields(admin_client):
    r = _post(admin_client, employee_id="E-L1", username="l1", email="l1@t.local")
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "manual"
    assert _post(admin_client, employee_id="E-L1").status_code == 409
    assert _post(admin_client, employee_id="E-L2", username="l1").status_code == 409
    assert _post(admin_client, employee_id="E-L2", email="l1@t.local").status_code == 409
    # whitespace / empty optional values are "not set", never "" in a UNIQUE column
    r = _post(admin_client, employee_id="E-L2", username="   ", email="", manager_employee_id="")
    assert r.status_code == 200, r.text
    assert r.json()["username"] is None and r.json()["email"] is None
    assert _post(admin_client, employee_id="   ").status_code == 400


def test_edit_keeps_own_values_but_rejects_taken_ones(admin_client):
    a = _post(admin_client, employee_id="E-A", username="a", email="a@t.local").json()
    b = _post(admin_client, employee_id="E-B", username="b").json()
    # re-saving the identity with its own username is not a collision
    r = admin_client.put(f"/api/identities/{a['id']}", json={
        "employee_id": "E-A", "username": "a", "email": "a@t.local", "department": "Eng",
    })
    assert r.status_code == 200, r.text
    assert r.json()["department"] == "Eng"
    # taking someone else's username / email is a 409, not a 500
    r = admin_client.put(f"/api/identities/{b['id']}", json={"employee_id": "E-B", "username": "a"})
    assert r.status_code == 409 and "username" in r.json()["detail"]
    r = admin_client.put(f"/api/identities/{b['id']}", json={"employee_id": "E-B", "email": "a@t.local"})
    assert r.status_code == 409 and "email" in r.json()["detail"]
    # deactivation is a PUT with is_active=false
    r = admin_client.put(f"/api/identities/{b['id']}", json={"employee_id": "E-B", "is_active": False})
    assert r.status_code == 200 and admin_client.get(f"/api/identities/{b['id']}").json()["is_active"] is False


def test_delete_plain_identity_ok_with_login_or_accounts_409(admin_client, worker_session):
    a = _post(admin_client, employee_id="E-DEL", username="delme").json()
    assert admin_client.delete(f"/api/identities/{a['id']}").json() == {"ok": True}
    assert admin_client.get(f"/api/identities/{a['id']}").status_code == 404

    b = _post(admin_client, employee_id="E-LOGIN", username="haslogin").json()
    admin_client.post("/api/users", json={
        "identity_id": b["id"], "role": "reviewer", "password": "passw0rd1",
    })
    r = admin_client.delete(f"/api/identities/{b['id']}")
    assert r.status_code == 409 and "deactivate" in r.json()["detail"]
    assert admin_client.get(f"/api/identities/{b['id']}").status_code == 200

    c = _post(admin_client, employee_id="E-ACC", username="hasacc").json()
    sid = admin_client.post("/api/sources", json={"name": "S-ACC", "source_type": "csv"}).json()["id"]

    async def link_account():
        async with worker_session() as maker:
            async with maker() as s:
                s.add(Account(data_source_id=sid, account_value="acc-1", identity_id=c["id"]))
                await s.commit()

    asyncio.run(link_account())
    r = admin_client.delete(f"/api/identities/{c['id']}")
    assert r.status_code == 409 and "linked account" in r.json()["detail"]
    assert admin_client.get("/api/audit/verify").json()["valid"] is True


def test_inactive_people_stay_listed_when_asked(admin_client):
    """The default list is active-only (typeaheads rely on that); the
    Identities screen asks for everyone so a deactivated person can be
    reactivated from the same place that deactivated them."""
    a = _post(admin_client, employee_id="E-INACT", username="inact").json()
    assert admin_client.put(
        f"/api/identities/{a['id']}",
        json={"employee_id": "E-INACT", "username": "inact", "is_active": False},
    ).status_code == 200
    assert all(i["id"] != a["id"] for i in admin_client.get("/api/identities").json()["items"])
    shown = admin_client.get("/api/identities", params={"include_inactive": "true"}).json()["items"]
    assert [i for i in shown if i["id"] == a["id"]][0]["is_active"] is False
    assert admin_client.get(f"/api/identities/{a['id']}").json()["is_active"] is False


def test_deactivating_a_person_revokes_their_login_and_session(admin_client):
    """Deactivation is one act with one outcome: the login goes with the
    person, a live session dies at the next request and a new login is
    refused. Reactivating the person does not resurrect the login - and a
    cookie issued before the deactivation stays dead for good."""
    from fastapi.testclient import TestClient
    from app.main import app

    my_ident = admin_client.get("/api/identities", params={"q": "admin"}).json()["items"][0]["id"]
    r = admin_client.put(f"/api/identities/{my_ident}", json={"employee_id": "E-ADMIN", "is_active": False})
    assert r.status_code == 400 and "own" in r.json()["detail"]

    r = admin_client.post("/api/users", json={
        "identity": {"employee_id": "E-CASC", "username": "casc", "first_name": "Cas", "last_name": "Cade"},
        "role": "system_admin", "password": "TempPass!2026",
    })
    assert r.status_code == 200, r.text
    uid, ident_id = r.json()["id"], r.json()["identity_id"]

    with TestClient(app) as casc:
        assert casc.post("/api/auth/login", json={"username": "casc", "password": "TempPass!2026"}).status_code == 200
        assert casc.post("/api/auth/change-password", json={
            "current_password": "TempPass!2026", "new_password": "CascPass!2026"}).status_code == 200
        # The change ended that session: sign in on the new password.
        assert casc.post("/api/auth/login", json={"username": "casc", "password": "CascPass!2026"}).status_code == 200
        assert casc.get("/api/identities").status_code == 200  # a normal, working session

        r = admin_client.put(f"/api/identities/{ident_id}", json={
            "employee_id": "E-CASC", "username": "casc", "first_name": "Cas", "last_name": "Cade",
            "is_active": False,
        })
        assert r.status_code == 200, r.text
        assert r.json()["is_active"] is False

        users = {u["id"]: u for u in admin_client.get("/api/users").json()["items"]}
        assert users[uid]["is_active"] is False  # the Users tab shows the login disabled
        assert casc.get("/api/identities").status_code == 401  # the live session is dead
        r = casc.post("/api/auth/login", json={"username": "casc", "password": "CascPass!2026"})
        assert r.status_code == 403 and r.json()["detail"] == "Account disabled"

        # reactivating the person does NOT restore the login
        r = admin_client.put(f"/api/identities/{ident_id}", json={
            "employee_id": "E-CASC", "username": "casc", "is_active": True,
        })
        assert r.status_code == 200, r.text
        users = {u["id"]: u for u in admin_client.get("/api/users").json()["items"]}
        assert users[uid]["is_active"] is False

        # Re-enabling the login explicitly does not revive the OLD cookie
        # either: it was issued before the deactivation, so the person signs
        # in again (session_version; surfaced by the browser-level test).
        assert admin_client.put(f"/api/users/{uid}/status", json={"is_active": True}).status_code == 200
        assert casc.get("/api/identities").status_code == 401
        assert casc.post("/api/auth/login", json={"username": "casc", "password": "CascPass!2026"}).status_code == 200
        assert casc.get("/api/identities").status_code == 200

    assert admin_client.get("/api/audit/verify").json()["valid"] is True


def test_responses_resolve_manager_employee_id(admin_client):
    """GET / list / create / update all carry manager_employee_id, so a
    client round-trips a PUT without joining the manager itself (review
    PASS H S1 - the client-side join was unsatisfiable past one page)."""
    a = _post(admin_client, employee_id="E-MGR", username="mgr").json()
    r = _post(admin_client, employee_id="E-REP", username="rep", manager_employee_id="E-MGR")
    assert r.status_code == 200, r.text
    assert r.json()["manager_employee_id"] == "E-MGR" and r.json()["manager_id"] == a["id"]
    got = admin_client.get(f"/api/identities/{r.json()['id']}").json()
    assert got["manager_employee_id"] == "E-MGR"
    listed = {i["id"]: i for i in admin_client.get("/api/identities").json()["items"]}
    assert listed[r.json()["id"]]["manager_employee_id"] == "E-MGR"
    assert listed[a["id"]]["manager_employee_id"] is None
    # a status-only PUT built from the listed row keeps the manager
    row = listed[r.json()["id"]]
    r = admin_client.put(f"/api/identities/{row['id']}", json={
        "employee_id": row["employee_id"], "username": row["username"],
        "manager_employee_id": row["manager_employee_id"], "is_active": False,
    })
    assert r.status_code == 200, r.text
    assert r.json()["manager_id"] == a["id"] and r.json()["manager_employee_id"] == "E-MGR"


def test_email_shape_is_validated_on_create_and_update(admin_client):
    """The browser's type="email" never runs without a <form>; the API is
    the only gate (review PASS H S4). Imports are not policed."""
    r = _post(admin_client, employee_id="E-MAIL", username="mail", email="not-an-email")
    assert r.status_code == 400 and "valid address" in r.json()["detail"]
    ok = _post(admin_client, employee_id="E-MAIL", username="mail", email="a@b.c").json()
    assert ok["email"] == "a@b.c"
    r = admin_client.put(f"/api/identities/{ok['id']}", json={"employee_id": "E-MAIL", "email": "nope"})
    assert r.status_code == 400
    assert admin_client.get(f"/api/identities/{ok['id']}").json()["email"] == "a@b.c"
    # the Users "New person" path shares the gate
    r = admin_client.post("/api/users", json={
        "identity": {"employee_id": "E-MAIL2", "username": "mail2", "email": "x y"},
        "role": "reviewer", "password": "passw0rd1",
    })
    assert r.status_code == 400 and "valid address" in r.json()["detail"]


# ---- review round 5 / PASS G ------------------------------------------------


def _login_ready(admin_client, username, role="certification_admin"):
    """A second, separate session for a freshly created login, past its
    forced password change. (admin_client IS the fixture client, so a
    second cookie jar needs its own TestClient.)"""
    from fastapi.testclient import TestClient
    from app.main import app

    r = admin_client.post("/api/users", json={
        "identity": {"employee_id": f"E-{username.upper()}", "username": username},
        "role": role, "password": "passw0rd1",
    })
    assert r.status_code == 200, r.text
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": username, "password": "passw0rd1"}).status_code == 200
    assert c.post("/api/auth/change-password", json={
        "current_password": "passw0rd1", "new_password": "passw0rd2"}).status_code == 200
    # The change ended that session; the caller signs in again on the new
    # password (session revocation on credential change).
    assert c.post("/api/auth/login", json={"username": username, "password": "passw0rd2"}).status_code == 200
    return c


def _audit_rows(admin_client, action, entity_id):
    """Newest first. `details` is stored as canonical JSON text, so it is
    decoded here once."""
    import json
    rows = [i for i in admin_client.get("/api/audit", params={"action": action}).json()["items"]
            if i["entity_id"] == entity_id]
    for i in rows:
        i["details"] = json.loads(i["details"]) if isinstance(i["details"], str) else i["details"]
    return rows


def test_put_without_is_active_keeps_a_deactivated_person_inactive(admin_client):
    """A PUT that says nothing about status changes nothing about status:
    "move to another department" must never reactivate a deactivated
    person - reactivation stays a deliberate is_active=true (review PASS
    G B1). On POST, not said means active."""
    a = _post(admin_client, employee_id="E-KEEP", username="keep").json()
    assert admin_client.put(
        f"/api/identities/{a['id']}", json={"employee_id": "E-KEEP", "is_active": False},
    ).status_code == 200
    r = admin_client.put(f"/api/identities/{a['id']}", json={"employee_id": "E-KEEP", "department": "Ops"})
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is False and r.json()["department"] == "Ops"
    assert admin_client.get(f"/api/identities/{a['id']}").json()["is_active"] is False
    assert _post(admin_client, employee_id="E-LIVE").json()["is_active"] is True
    assert _post(admin_client, employee_id="E-LIVE2", is_active=False).json()["is_active"] is False
    # only an explicit true brings the person back
    r = admin_client.put(f"/api/identities/{a['id']}", json={"employee_id": "E-KEEP", "is_active": True})
    assert r.status_code == 200 and r.json()["is_active"] is True
    changes = _audit_rows(admin_client, "identity_updated", a["id"])[0]["details"]["changes"]
    assert changes["is_active"] == {"from": False, "to": True}
    # (replace-all: the fields this body did not carry are cleared, and the
    # audit diff says so - here the department)
    assert changes["department"] == {"from": "Ops", "to": None}


def test_put_strips_employee_id_and_rejects_blank_or_taken(admin_client):
    """employee_id is the join key: never stored padded, never blank, and
    never a rename onto somebody else's key (review PASS G S1/S5)."""
    a = _post(admin_client, employee_id="E-REN", username="ren").json()
    b = _post(admin_client, employee_id="E-OTHER", username="other").json()
    r = admin_client.put(f"/api/identities/{a['id']}", json={"employee_id": "   "})
    assert r.status_code == 400 and "employee_id" in r.json()["detail"]
    assert admin_client.put(f"/api/identities/{a['id']}", json={"employee_id": "E-OTHER"}).status_code == 409
    # a rename onto a free key moves the row; reports keep resolving by name
    rep = _post(admin_client, employee_id="E-REP2", username="rep2", manager_employee_id="E-REN").json()
    r = admin_client.put(f"/api/identities/{a['id']}", json={"employee_id": "  E-RENAMED  ", "username": "ren"})
    assert r.status_code == 200, r.text
    assert r.json()["employee_id"] == "E-RENAMED"
    assert admin_client.get(f"/api/identities/{a['id']}").json()["employee_id"] == "E-RENAMED"
    assert admin_client.get(f"/api/identities/{rep['id']}").json()["manager_employee_id"] == "E-RENAMED"
    assert admin_client.get(f"/api/identities/{b['id']}").json()["employee_id"] == "E-OTHER"
    assert _audit_rows(admin_client, "identity_updated", a["id"])[0]["details"]["changes"]["employee_id"] == {
        "from": "E-REN", "to": "E-RENAMED"}


def test_identity_updated_audit_records_what_changed(admin_client):
    """identity_updated carries before/after per field - a renamed login
    name or a new manager must be reconstructable from the trail (review
    PASS G S3) - plus the cascade evidence: the count on the identity row
    and one row per login with via=identity_deactivated (S5)."""
    a = _post(admin_client, employee_id="E-AUD", username="aud", first_name="Aud").json()
    _post(admin_client, employee_id="E-BOSS", username="boss")
    uid = admin_client.post("/api/users", json={
        "identity_id": a["id"], "role": "reviewer", "password": "passw0rd1"}).json()["id"]

    admin_client.put(f"/api/identities/{a['id']}", json={
        "employee_id": "E-AUD", "username": "aud2", "first_name": "Aud", "manager_employee_id": "E-BOSS"})
    (row,) = _audit_rows(admin_client, "identity_updated", a["id"])
    d = row["details"]
    assert d["changes"] == {
        "username": {"from": "aud", "to": "aud2"},
        "manager_employee_id": {"from": None, "to": "E-BOSS"},
    }
    assert d["is_active"] is True and d["logins_deactivated"] == 0

    # saving the same values again records an empty diff, not noise
    admin_client.put(f"/api/identities/{a['id']}", json={
        "employee_id": "E-AUD", "username": "aud2", "first_name": "Aud", "manager_employee_id": "E-BOSS"})
    assert _audit_rows(admin_client, "identity_updated", a["id"])[0]["details"]["changes"] == {}

    r = admin_client.put(f"/api/identities/{a['id']}", json={"employee_id": "E-AUD", "is_active": False})
    assert r.status_code == 200, r.text
    newest = _audit_rows(admin_client, "identity_updated", a["id"])[0]["details"]  # newest first
    assert newest["is_active"] is False and newest["logins_deactivated"] == 1
    assert newest["changes"]["is_active"] == {"from": True, "to": False}
    (login_row,) = _audit_rows(admin_client, "user_status_changed", uid)
    assert login_row["details"] == {"is_active": False, "via": "identity_deactivated"}
    assert login_row["actor_username"] == "admin"
    assert admin_client.get("/api/audit/verify").json()["valid"] is True


def test_certification_admin_can_manage_identities(admin_client):
    """REQUIREMENTS 2 gives certification_admin 'Manage identities' (review
    PASS G D7/S7): the same create / edit / delete with the same guards.
    The Users tab stays system_admin only, and a reviewer gets nothing."""
    certa = _login_ready(admin_client, "certa")
    r = certa.post("/api/identities", json={"employee_id": "E-CERT", "username": "certowned"})
    assert r.status_code == 200, r.text
    own = r.json()
    r = certa.put(f"/api/identities/{own['id']}", json={
        "employee_id": "E-CERT", "username": "certowned", "department": "GRC"})
    assert r.status_code == 200 and r.json()["department"] == "GRC"
    assert certa.post(f"/api/identities", json={"employee_id": "E-CERT", "username": "x"}).status_code == 409
    assert certa.delete(f"/api/identities/{own['id']}").json() == {"ok": True}
    assert certa.get("/api/users").status_code == 403

    rev = _login_ready(admin_client, "rev", role="reviewer")
    assert rev.get("/api/identities").status_code == 200  # read is fine
    assert rev.post("/api/identities", json={"employee_id": "E-NO", "username": "no"}).status_code == 403
    admin_id = admin_client.get("/api/identities", params={"q": "admin"}).json()["items"][0]["id"]
    assert rev.put(f"/api/identities/{admin_id}", json={"employee_id": "E-ADMIN", "is_active": False}).status_code == 403
    assert rev.delete(f"/api/identities/{admin_id}").status_code == 403
    assert admin_client.get(f"/api/identities/{admin_id}").json()["is_active"] is True


def test_csv_import_reports_clashes_and_cycles_per_row(admin_client):
    """An import never dies on a duplicate or plants a manager loop: each
    offending row is reported on its own line and skipped, and the rest of
    the file lands (review PASS G S4)."""
    _post(admin_client, employee_id="E-IMP-A", username="impa", email="impa@x.io")
    _post(admin_client, employee_id="E-IMP-B", username="impb")
    csv_text = (
        "employee_id,username,email,manager_employee_id\n"
        "E-IMP-C,impa,,\n"                 # line 2: new row, username taken
        "E-IMP-D,,impa@x.io,\n"            # line 3: new row, e-mail taken
        "E-IMP-A,impb,,\n"                 # line 4: update, onto a taken username
        "E-IMP-C,impc,,E-IMP-A\n"          # line 5: created, reports to A
        "E-IMP-A,impa,impa@x.io,E-IMP-C\n" # line 6: update, A -> C -> A cycle
        "E-IMP-D,impd,,\n"                 # line 7: created
    )
    r = admin_client.post("/api/identities/import", files={"file": ("people.csv", csv_text.encode(), "text/csv")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["created"], body["updated"]) == (2, 0)
    assert [e["line"] for e in body["errors"]] == [2, 3, 4, 6]
    assert body["errors"][0]["error"] == "username 'impa' is already in use"
    assert body["errors"][1]["error"] == "email 'impa@x.io' is already in use"
    assert body["errors"][3]["error"] == "manager cycle detected"
    by_key = {i["employee_id"]: i for i in admin_client.get("/api/identities").json()["items"]}
    assert by_key["E-IMP-A"]["username"] == "impa" and by_key["E-IMP-A"]["manager_employee_id"] is None
    assert by_key["E-IMP-C"]["manager_employee_id"] == "E-IMP-A" and by_key["E-IMP-C"]["source"] == "csv"
    assert by_key["E-IMP-D"]["source"] == "csv"
    assert admin_client.get("/api/audit/verify").json()["valid"] is True


def test_duplicate_race_answers_409_not_500(admin_client, monkeypatch):
    """The pre-checks are the friendly face; the UNIQUE constraints are the
    last word. When two requests race past the pre-check, the loser gets a
    409 and writes nothing - never an IntegrityError 500 (review PASS G
    S6). Simulated by blinding the pre-check, as a racing request would
    experience it; SQLite cannot produce the contention itself."""
    from app.routers import identities as router_module

    _post(admin_client, employee_id="E-RACE", username="race")

    async def _blind(*args, **kwargs):
        return None

    monkeypatch.setattr(router_module, "_reject_taken", _blind)
    r = _post(admin_client, employee_id="E-RACE2", username="race")
    assert r.status_code == 409, r.text
    assert admin_client.get("/api/identities", params={"q": "E-RACE2"}).json()["total"] == 0
    assert admin_client.get("/api/identities", params={"q": "E-RACE"}).json()["total"] == 1
    assert admin_client.get("/api/audit/verify").json()["valid"] is True


# ---- verification pass (PASS I) ----------------------------------------------


def test_csv_import_update_rows_are_visible_to_later_rows(admin_client):
    """The update branch must flush (autoflush is off): a later row's
    duplicate / cycle check has to see the pending write, or a two-row file
    plants a manager loop and a rename lets a duplicate through to the
    constraint - a 409 for the whole import (review PASS I B1)."""
    _post(admin_client, employee_id="E-A", username="a")
    _post(admin_client, employee_id="E-B", username="b")
    csv_text = (
        "employee_id,username,manager_employee_id\n"
        "E-A,,E-B\n"      # line 2: update, A -> B
        "E-B,,E-A\n"      # line 3: update, B -> A would close the loop
    )
    r = admin_client.post("/api/identities/import", files={"file": ("org.csv", csv_text.encode(), "text/csv")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["updated"], body["created"]) == (1, 0)
    assert [(e["line"], e["error"]) for e in body["errors"]] == [(3, "manager cycle detected")]
    by_key = {i["employee_id"]: i for i in admin_client.get("/api/identities").json()["items"]}
    assert by_key["E-A"]["manager_employee_id"] == "E-B" and by_key["E-B"]["manager_employee_id"] is None

    # a rename on one row is visible to the next row's duplicate check:
    # the row is reported and skipped, the import does not die on the constraint
    csv_text = (
        "employee_id,username\n"
        "E-A,a2\n"        # line 2: update, rename A -> a2
        "E-C,a2\n"        # line 3: new row wants the name A just took
        "E-C,a3\n"        # line 4: new row, free name
    )
    r = admin_client.post("/api/identities/import", files={"file": ("names.csv", csv_text.encode(), "text/csv")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["updated"], body["created"]) == (1, 1)
    assert [(e["line"], e["error"]) for e in body["errors"]] == [(3, "username 'a2' is already in use")]
    by_key = {i["employee_id"]: i for i in admin_client.get("/api/identities").json()["items"]}
    assert by_key["E-A"]["username"] == "a2" and by_key["E-C"]["username"] == "a3"
    # a new row naming itself as manager is reported as the cycle it is
    csv_text = "employee_id,manager_employee_id\nE-SELF,E-SELF\n"
    r = admin_client.post("/api/identities/import", files={"file": ("self.csv", csv_text.encode(), "text/csv")})
    assert r.json()["errors"] == [{"line": 2, "error": "manager cycle detected"}]
    assert admin_client.get("/api/audit/verify").json()["valid"] is True


def test_put_accepts_a_stored_email_that_import_wrote(admin_client):
    """Imports are not policed for e-mail shape, so a person provisioned
    with e.g. root@localhost must stay editable - and deactivatable, since
    the screen PUTs the whole row. Only a changed e-mail is checked
    (review PASS I S3)."""
    csv_text = "employee_id,username,email\nE-OLD,olduser,root@localhost\n"
    r = admin_client.post("/api/identities/import", files={"file": ("p.csv", csv_text.encode(), "text/csv")})
    assert r.status_code == 200 and r.json()["created"] == 1
    row = admin_client.get("/api/identities", params={"q": "E-OLD"}).json()["items"][0]
    assert row["email"] == "root@localhost"
    r = admin_client.put(f"/api/identities/{row['id']}", json={
        "employee_id": "E-OLD", "username": "olduser", "email": "root@localhost", "department": "Ops"})
    assert r.status_code == 200, r.text
    assert r.json()["email"] == "root@localhost" and r.json()["department"] == "Ops"
    r = admin_client.put(f"/api/identities/{row['id']}", json={
        "employee_id": "E-OLD", "email": "root@localhost", "is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    # a *changed* e-mail is still held to the rule
    r = admin_client.put(f"/api/identities/{row['id']}", json={"employee_id": "E-OLD", "email": "still bad"})
    assert r.status_code == 400 and "valid address" in r.json()["detail"]


def test_reenable_bumps_the_version_even_if_deactivation_predates_it(admin_client, worker_session):
    """Defence in depth (review PASS I S2): the version is bumped on ANY
    status change, so a login deactivated before session_version existed
    (version 0) does not accept its pre-deactivation cookie once it is
    re-enabled. The old state is simulated by resetting the version to the
    cookie's own (as it was before the deactivation) while the login is
    inactive."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models.user import User

    ident = _post(admin_client, employee_id="E-OLDVER", username="oldver").json()
    uid = admin_client.post("/api/users", json={
        "identity_id": ident["id"], "role": "reviewer", "password": "passw0rd1"}).json()["id"]
    mine = TestClient(app)
    assert mine.post("/api/auth/login", json={"username": "oldver", "password": "passw0rd1"}).status_code == 200
    assert mine.post("/api/auth/change-password", json={
        "current_password": "passw0rd1", "new_password": "passw0rd2"}).status_code == 200
    # The change ended that session: this is the cookie under test below.
    assert mine.post("/api/auth/login", json={"username": "oldver", "password": "passw0rd2"}).status_code == 200
    assert mine.get("/api/auth/me").status_code == 200
    assert admin_client.put(f"/api/users/{uid}/status", json={"is_active": False}).status_code == 200
    assert mine.get("/api/auth/me").status_code == 401

    async def as_before_0010():
        """Simulate 'deactivated before session_version existed': the row
        is put back to the version the held cookie was issued under (the
        original test used 0 because its cookie was a version-0 cookie;
        the sign-in above is issued after the password change's bump)."""
        async with worker_session() as maker:
            async with maker() as s:
                row = await s.get(User, uid)
                row.session_version = row.session_version - 1
                await s.commit()

    asyncio.run(as_before_0010())

    assert admin_client.put(f"/api/users/{uid}/status", json={"is_active": True}).status_code == 200
    assert mine.get("/api/auth/me").status_code == 401  # the pre-deactivation cookie stays dead
    assert mine.post("/api/auth/login", json={"username": "oldver", "password": "passw0rd2"}).status_code == 200
    assert mine.get("/api/auth/me").status_code == 200


def test_put_race_answers_409_not_500(admin_client, monkeypatch):
    """PUT checks username / e-mail with a SELECT and then writes; a race
    past that check must surface as 409 from the constraint at commit,
    with the row untouched (review PASS I S5)."""
    from app.routers import identities as router_module

    a = _post(admin_client, employee_id="E-PR1", username="pr1").json()
    _post(admin_client, employee_id="E-PR2", username="pr2")

    async def _blind(*args, **kwargs):
        return None

    monkeypatch.setattr(router_module, "_reject_taken", _blind)
    r = admin_client.put(f"/api/identities/{a['id']}", json={"employee_id": "E-PR1", "username": "pr2"})
    assert r.status_code == 409, r.text
    assert admin_client.get(f"/api/identities/{a['id']}").json()["username"] == "pr1"
    assert admin_client.get("/api/audit/verify").json()["valid"] is True


def test_email_shape_check_is_linear_time_and_bounded(admin_client):
    """CodeQL (round 7): the e-mail pattern let both quantified runs eat the
    same '.', so a value like "a@!.!.!...! " backtracked quadratically and
    could pin a replica's event loop. The pattern is now unambiguous and the
    field is capped, so the hostile value is refused twice over - fast."""
    hostile = "a@" + "!." * 50000 + " "
    started = time.perf_counter()
    with pytest.raises(HTTPException) as refused:
        _check_email(hostile)
    assert refused.value.status_code == 400
    assert time.perf_counter() - started < 2.0

    # the length cap answers 422 before the handler runs, and nothing is written
    r = _post(admin_client, employee_id="E-REDOS", email=hostile)
    assert r.status_code == 422
    assert "254" in r.json()["detail"][0]["msg"]
    assert admin_client.get("/api/identities", params={"q": "E-REDOS"}).json()["items"] == []
    assert _post(admin_client, employee_id="E-LONG", first_name="x" * 101).status_code == 422
    # a value at the cap is fine
    assert _post(admin_client, employee_id="E-FIT", first_name="x" * 100).status_code == 200


def test_email_shape_rule_keeps_its_decisions():
    for good in ("a@b.c", "first.last@sub.example.co", "x@y.z.w", "a@b..c"):
        _check_email(good)
    for bad in ("ab", "a@b", "a@.bc", "a@bc.", "a b@c.d", "a@b c.d", "a@b.c\n", "a@@b.c", "a@..c"):
        with pytest.raises(HTTPException):
            _check_email(bad)
    _check_email(None)
    _check_email("")
