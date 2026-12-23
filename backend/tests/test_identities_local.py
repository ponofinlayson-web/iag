"""Local identity management (admin guide 4.2: create / edit / deactivate /
delete from the Identities tab): duplicates answer 409 instead of a 500
IntegrityError, blank optional fields are stored as NULL, and a person with
a login or linked accounts cannot be deleted (deactivate instead).
"""
import asyncio

from app.models.source import Account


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
    refused. Reactivating the person does not resurrect the login."""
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

    assert admin_client.get("/api/audit/verify").json()["valid"] is True
