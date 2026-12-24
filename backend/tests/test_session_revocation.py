"""Session revocation on credential change (task #3, design 006 section 1).

Behaviour change, ratified 2026-12-24: a password change and an admin
reset end EVERY session of that login - the current one included. A cookie
is a bearer credential; whoever warranted the change may hold a copy. The
UI already promised it (Layout.tsx: "Changing your password signs you
out"); these tests make the server keep that promise.

Mechanism: the one helper that already existed for deactivation,
`revoke_sessions()` (core/deactivation.py) - a `session_version` bump that
`deps.get_current_user` enforces on the next request. No second writer of
the column, no server-side session store.
"""
from fastapi.testclient import TestClient

from app.main import app
from tests.test_users import _identity, _login_as, _make_user


def test_change_password_kills_the_current_cookie(admin_client, client):
    """The caller's own cookie dies at its next request and the response
    carries no new one: the client must sign in again."""
    ident = _identity(admin_client, employee_id="E-SELF", username="selfout")
    _make_user(admin_client, ident, password="passw0rd1")
    _login_as(client, "selfout", "passw0rd1")
    r = client.post("/api/auth/change-password", json={
        "current_password": "passw0rd1", "new_password": "FreshPass!2026"})
    assert r.status_code == 200, r.text
    # delete_cookie emits the deletion form (empty value, Max-Age=0); what
    # must NOT happen is a fresh token being issued.
    cookie = r.headers.get("set-cookie", "")
    assert "iag_session=" in cookie and 'iag_session=""' in cookie and "Max-Age=0" in cookie
    assert client.get("/api/auth/me").status_code == 401
    # The old password is gone, the new one opens a fresh session.
    assert client.post("/api/auth/login", json={"username": "selfout", "password": "passw0rd1"}).status_code == 401
    _login_as(client, "selfout", "FreshPass!2026")
    assert client.get("/api/auth/me").status_code == 200


def test_change_password_signs_out_other_devices(admin_client, client):
    """Two devices, one login: a change on the first ends the second's
    cookie too - the one case the old code let through."""
    ident = _identity(admin_client, employee_id="E-TWO", username="twodev")
    _make_user(admin_client, ident, password="passw0rd1")
    _login_as(client, "twodev", "passw0rd1")
    other = TestClient(app)
    _login_as(other, "twodev", "passw0rd1")
    r = client.post("/api/auth/change-password", json={
        "current_password": "passw0rd1", "new_password": "FreshPass!2026"})
    assert r.status_code == 200, r.text
    assert other.get("/api/auth/me").status_code == 401


def test_admin_reset_kills_target_sessions(admin_client):
    """An admin reset exists to evict whoever holds the old password - and
    whoever holds a cookie issued under it. Before task #3 a hijacked
    session survived the reset."""
    ident = _identity(admin_client, employee_id="E-RST", username="resetme")
    u = _make_user(admin_client, ident, password="passw0rd1")
    target = TestClient(app)  # its own jar: admin_client IS the `client` fixture
    _login_as(target, "resetme", "passw0rd1")
    assert target.get("/api/auth/me").status_code == 200
    r = admin_client.put(f"/api/users/{u['id']}/reset-password", json={"password": "TempPass!2026"})
    assert r.status_code == 200, r.text
    assert target.get("/api/auth/me").status_code == 401
    # The target signs in with the temporary password and is gated as before.
    _login_as(target, "resetme", "TempPass!2026")
    assert target.get("/api/auth/me").json()["must_change_password"] is True


def test_failed_change_does_not_bump(admin_client, client):
    """Only a successful change revokes: a wrong current password is the
    lockout oracle's counter, not a session event (else any hijacked
    session could sign the real user out at will)."""
    ident = _identity(admin_client, employee_id="E-FAIL", username="failbump")
    _make_user(admin_client, ident, password="passw0rd1")
    _login_as(client, "failbump", "passw0rd1")
    r = client.post("/api/auth/change-password", json={
        "current_password": "wrong-guess", "new_password": "FreshPass!2026"})
    assert r.status_code == 400
    assert client.get("/api/auth/me").status_code == 200  # still signed in


def test_reenable_does_not_revive_across_reset(admin_client):
    """Defence in depth: deactivate -> reset -> re-enable. The bump from
    the reset is on top of the deactivation's, so a cookie from before
    either is dead and stays dead."""
    ident = _identity(admin_client, employee_id="E-DRR", username="doublebump")
    u = _make_user(admin_client, ident, password="passw0rd1")
    mine = TestClient(app)
    _login_as(mine, "doublebump", "passw0rd1")
    assert admin_client.put(f"/api/users/{u['id']}/status", json={"is_active": False}).status_code == 200
    assert admin_client.put(f"/api/users/{u['id']}/reset-password", json={"password": "TempPass!2026"}).status_code == 200
    assert admin_client.put(f"/api/users/{u['id']}/status", json={"is_active": True}).status_code == 200
    assert mine.get("/api/auth/me").status_code == 401
