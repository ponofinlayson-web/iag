"""Feature 7 D1: users router — CRUD surface, guards, audit, auth effects."""
from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import ADMIN_PASSWORD, ADMIN_USERNAME

NEW_PW = "newpass12345"


def _identity(admin_client, employee_id="E-U1", username="u1"):
    r = admin_client.post("/api/identities", json={
        "employee_id": employee_id, "username": username,
        "email": f"{username}@test.local", "first_name": "User",
        "last_name": "One", "department": "Ops",
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _make_user(admin_client, identity_id, role="reviewer", password="passw0rd1"):
    r = admin_client.post("/api/users", json={
        "identity_id": identity_id, "role": role, "password": password,
    })
    assert r.status_code == 200, r.text
    return r.json()


def _login_as(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r


def _login_admin(client):
    _login_as(client, ADMIN_USERNAME, ADMIN_PASSWORD)


def test_create_and_list(admin_client):
    ident = _identity(admin_client)
    u = _make_user(admin_client, ident)
    assert u["username"] == "u1"
    assert u["role"] == "reviewer"
    assert u["must_change_password"] is True
    assert u["is_active"] is True
    items = admin_client.get("/api/users").json()["items"]
    assert [i["username"] for i in items] == [ADMIN_USERNAME, "u1"]
    # list carries last_login from the admin own login audit row
    assert items[0]["last_login"] is not None
    assert items[1]["last_login"] is None


def test_create_missing_identity_404(admin_client):
    r = admin_client.post("/api/users", json={
        "identity_id": 99999, "role": "reviewer", "password": "passw0rd1",
    })
    assert r.status_code == 404


def test_create_second_user_same_identity_409(admin_client):
    ident = _identity(admin_client)
    _make_user(admin_client, ident)
    r = admin_client.post("/api/users", json={
        "identity_id": ident, "role": "auditor", "password": "passw0rd1",
    })
    assert r.status_code == 409


def test_short_password_422(admin_client):
    ident = _identity(admin_client)
    r = admin_client.post("/api/users", json={
        "identity_id": ident, "role": "reviewer", "password": "short",
    })
    assert r.status_code == 422


def test_detail(admin_client):
    ident = _identity(admin_client)
    u = _make_user(admin_client, ident)
    d = admin_client.get(f"/api/users/{u['id']}").json()
    assert d["username"] == "u1"
    assert d["recent_activity_count"] >= 0


def test_role_change_and_self_guard(admin_client):
    ident = _identity(admin_client)
    u = _make_user(admin_client, ident)
    r = admin_client.put(f"/api/users/{u['id']}/role", json={"role": "auditor"})
    assert r.status_code == 200
    assert r.json()["role"] == "auditor"
    me = admin_client.get("/api/auth/me").json()
    r = admin_client.put(f"/api/users/{me['id']}/role", json={"role": "auditor"})
    assert r.status_code == 400
    assert "own role" in r.json()["detail"]


def test_deactivate_and_self_guard(client, admin_client):
    ident = _identity(admin_client)
    u = _make_user(admin_client, ident)
    r = admin_client.put(f"/api/users/{u['id']}/status", json={"is_active": False})
    assert r.status_code == 200
    assert r.json()["is_active"] is False
    # login blocked once deactivated
    r = client.post("/api/auth/login", json={"username": "u1", "password": "passw0rd1"})
    assert r.status_code == 403
    # reactivate restores login
    admin_client.put(f"/api/users/{u['id']}/status", json={"is_active": True})
    assert client.post("/api/auth/login", json={
        "username": "u1", "password": "passw0rd1"}).status_code == 200
    # self-deactivate is refused (client now holds the u1 cookie: restore admin)
    _login_admin(client)
    me = admin_client.get("/api/auth/me").json()
    assert me["username"] == ADMIN_USERNAME
    r = admin_client.put(f"/api/users/{me['id']}/status", json={"is_active": False})
    assert r.status_code == 400
    assert "own account" in r.json()["detail"]


def test_unlock(client, admin_client):
    ident = _identity(admin_client)
    u = _make_user(admin_client, ident)
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "u1", "password": "nope"})
    r = client.post("/api/auth/login", json={"username": "u1", "password": "passw0rd1"})
    assert r.status_code == 423
    row = [i for i in admin_client.get("/api/users").json()["items"]
           if i["id"] == u["id"]][0]
    assert row["failed_attempts"] >= 5
    assert row["locked_until"] is not None
    r = admin_client.put(f"/api/users/{u['id']}/unlock")
    assert r.status_code == 200
    assert r.json()["failed_attempts"] == 0
    assert r.json()["locked_until"] is None
    assert client.post("/api/auth/login", json={
        "username": "u1", "password": "passw0rd1"}).status_code == 200


def test_reset_password_flow(client, admin_client):
    ident = _identity(admin_client)
    u = _make_user(admin_client, ident)
    _login_as(client, "u1", "passw0rd1")
    client.post("/api/auth/change-password", json={
        "current_password": "passw0rd1", "new_password": NEW_PW})
    _login_admin(client)
    r = admin_client.put(f"/api/users/{u['id']}/reset-password", json={"password": "adminset1"})
    assert r.status_code == 200
    assert r.json()["must_change_password"] is True
    r = client.post("/api/auth/login", json={"username": "u1", "password": NEW_PW})
    assert r.status_code == 401  # old password dead
    r = client.post("/api/auth/login", json={"username": "u1", "password": "adminset1"})
    assert r.status_code == 200
    me = client.get("/api/auth/me").json()
    assert me["must_change_password"] is True


def test_must_change_password_reflected_in_me(client, admin_client):
    ident = _identity(admin_client)
    _make_user(admin_client, ident)
    _login_as(client, "u1", "passw0rd1")
    me = client.get("/api/auth/me").json()
    assert me["must_change_password"] is True


def test_login_as_created_user(client, admin_client):
    ident = _identity(admin_client)
    _make_user(admin_client, ident, role="auditor")
    r = client.post("/api/auth/login", json={"username": "u1", "password": "passw0rd1"})
    assert r.status_code == 200
    assert r.json()["role"] == "auditor"


def test_cert_admin_403(client, admin_client):
    ident = _identity(admin_client)
    _make_user(admin_client, ident, role="certification_admin")
    ident2 = _identity(admin_client, "E-U2", "u2")
    _login_as(client, "u1", "passw0rd1")
    # u1 is a fresh admin-created account, so the must-change-password gate is
    # live and would return 403 for the wrong reason. Clear it first, then the
    # 403s below genuinely measure the ROLE gate.
    assert client.get("/api/auth/me").json()["must_change_password"] is True
    assert client.post("/api/auth/change-password", json={
        "current_password": "passw0rd1", "new_password": NEW_PW}).status_code == 200
    # A password change ends every session of that login, the caller's
    # included (Layout.tsx: "Changing your password signs you out").
    assert _login_as(client, "u1", NEW_PW).status_code == 200
    assert client.get("/api/users").status_code == 403
    assert client.post("/api/users", json={
        "identity_id": ident2, "role": "reviewer", "password": "passw0rd1",
    }).status_code == 403


def test_audit_rows_written(admin_client):
    ident = _identity(admin_client)
    u = _make_user(admin_client, ident)
    admin_client.put(f"/api/users/{u['id']}/role", json={"role": "auditor"})
    admin_client.put(f"/api/users/{u['id']}/unlock")
    for action in ("user_created", "user_role_changed", "user_unlocked"):
        r = admin_client.get("/api/audit", params={"action": action})
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        assert any(i["entity_id"] == u["id"] for i in items), action
    # the hash chain still verifies with the new entries
    assert admin_client.get("/api/audit/verify").json()["valid"] is True


def test_404s(admin_client):
    assert admin_client.get("/api/users/99999").status_code == 404
    assert admin_client.put("/api/users/99999/role", json={"role": "auditor"}).status_code == 404


# ---- local creation: person + login in one transaction ---------------------


def test_create_user_with_new_identity_in_one_transaction(admin_client):
    """Admin adds a person who is in no feed yet: the identity (source
    "manual") and the login are created atomically and both are audited."""
    r = admin_client.post("/api/users", json={
        "identity": {
            "employee_id": "E-NEW", "username": "newbie", "email": "newbie@test.local",
            "first_name": "New", "last_name": "Bie", "department": "Ops",
        },
        "role": "reviewer", "password": NEW_PW,
    })
    assert r.status_code == 200, r.text
    u = r.json()
    assert u["username"] == "newbie" and u["must_change_password"] is True
    ident = admin_client.get(f"/api/identities/{u['identity_id']}").json()
    assert ident["employee_id"] == "E-NEW" and ident["source"] == "manual"
    # each action's entity is its own row: the person for identity_created,
    # the login (not its person) for user_created (review PASS G S5)
    for action, entity_id in (("identity_created", u["identity_id"]), ("user_created", u["id"])):
        items = admin_client.get("/api/audit", params={"action": action}).json()["items"]
        assert any(i["entity_id"] == entity_id for i in items), action
    assert admin_client.get("/api/audit/verify").json()["valid"] is True
    # the new person can sign in with the admin-set password
    assert _login_as(admin_client, "newbie", NEW_PW).status_code == 200


def test_create_user_new_identity_conflict_writes_nothing(admin_client):
    _identity(admin_client, employee_id="E-DUP", username="dup")
    r = admin_client.post("/api/users", json={
        "identity": {"employee_id": "E-DUP", "username": "fresh"},
        "role": "reviewer", "password": NEW_PW,
    })
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "employee_id E-DUP already exists"
    assert [i["username"] for i in admin_client.get("/api/users").json()["items"]] == [ADMIN_USERNAME]
    # the rollback left the would-be username free
    assert admin_client.post("/api/identities", json={
        "employee_id": "E-FRESH", "username": "fresh",
    }).status_code == 200


def test_create_user_requires_exactly_one_identity(admin_client):
    base = {"role": "reviewer", "password": NEW_PW}
    assert admin_client.post("/api/users", json=base).status_code == 422
    both = {**base, "identity_id": 1, "identity": {"employee_id": "E-X", "username": "x"}}
    assert admin_client.post("/api/users", json=both).status_code == 422


def test_create_user_new_identity_needs_username_and_known_manager(admin_client):
    before = admin_client.get("/api/identities").json()["total"]  # the bootstrap admin's own identity
    r = admin_client.post("/api/users", json={
        "identity": {"employee_id": "E-NOUSER"}, "role": "reviewer", "password": NEW_PW,
    })
    assert r.status_code == 400 and "login name" in r.json()["detail"]
    r = admin_client.post("/api/users", json={
        "identity": {"employee_id": "E-M", "username": "m", "manager_employee_id": "NOPE"},
        "role": "reviewer", "password": NEW_PW,
    })
    assert r.status_code == 400, r.text
    # neither failed attempt left a half-created person behind
    assert admin_client.get("/api/identities").json()["total"] == before


def test_create_user_refuses_an_inactive_person(admin_client):
    """Access is never provisioned for a deactivated person, however the
    request is shaped - and a refused request writes nothing."""
    before = len(admin_client.get("/api/users").json()["items"])
    off = admin_client.post("/api/identities", json={"employee_id": "E-OFF", "username": "off"}).json()
    assert admin_client.put(
        f"/api/identities/{off['id']}",
        json={"employee_id": "E-OFF", "username": "off", "is_active": False},
    ).status_code == 200
    r = admin_client.post("/api/users", json={"identity_id": off["id"], "role": "reviewer", "password": "passw0rd1"})
    assert r.status_code == 409 and "inactive" in r.json()["detail"]
    r = admin_client.post("/api/users", json={
        "identity": {"employee_id": "E-OFF2", "username": "off2", "is_active": False},
        "role": "reviewer", "password": "passw0rd1",
    })
    assert r.status_code == 400 and "active" in r.json()["detail"]
    assert len(admin_client.get("/api/users").json()["items"]) == before
    gone = admin_client.get("/api/identities", params={"q": "E-OFF2", "include_inactive": "true"}).json()
    assert gone["total"] == 0


def test_reenabled_login_does_not_revive_old_sessions(admin_client):
    """The Users-tab path, same rule as the Identities tab: deactivation
    kills sessions for good, so when the login is later re-enabled a
    cookie issued before the deactivation stays dead and the person signs
    in again (session_version, core/deactivation.py). The change-password
    step here only lifts the must-change gate; it ends this session too
    (tests/test_session_revocation.py), so the sign-in under test is a
    plain login on the new password."""
    ident = _identity(admin_client, employee_id="E-REV", username="revive")
    u = _make_user(admin_client, ident, password=NEW_PW)
    with TestClient(app) as mine:
        _login_as(mine, "revive", NEW_PW)
        assert mine.post("/api/auth/change-password", json={
            "current_password": NEW_PW, "new_password": "freshpass123"}).status_code == 200
        assert _login_as(mine, "revive", "freshpass123").status_code == 200
        assert mine.get("/api/auth/me").status_code == 200
        assert admin_client.put(f"/api/users/{u['id']}/status", json={"is_active": False}).status_code == 200
        assert mine.get("/api/auth/me").status_code == 401  # dead at once
        assert admin_client.put(f"/api/users/{u['id']}/status", json={"is_active": True}).status_code == 200
        assert mine.get("/api/auth/me").status_code == 401  # and it stays dead
        assert _login_as(mine, "revive", "freshpass123").status_code == 200  # a fresh sign-in works
        assert mine.get("/api/auth/me").status_code == 200
    assert admin_client.get("/api/audit/verify").json()["valid"] is True
