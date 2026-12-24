"""must_change_password must be enforced server-side, not just by the SPA.

The flag was only ever reflected in /auth/me and gated in App.tsx, so an
admin-set temporary password kept working indefinitely for any caller that
skipped the UI (curl, scripts, a reused session). The gate belongs on the
API boundary.
"""
import io


def _admin_and_temp_user(admin_client):
    admin_client.post("/api/identities/import", files={
        "file": ("p.csv", io.BytesIO(
            b"employee_id,username,email,first_name,last_name,department\n"
            b"E-T,temp.user,temp@x.io,Temp,User,Engineering\n"), "text/csv")})
    ident = admin_client.get("/api/identities", params={"q": "temp.user"}).json()["items"][0]
    r = admin_client.post("/api/users", json={
        "identity_id": ident["id"], "role": "reviewer", "password": "TempPass!2026"})
    assert r.status_code == 200, r.text
    return "temp.user", "TempPass!2026"


def test_must_change_user_can_reach_only_auth_endpoints(admin_client, client):
    username, password = _admin_and_temp_user(admin_client)

    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text

    # allowed: identity of self, logout, and the change itself
    assert client.get("/api/auth/me").status_code == 200
    assert client.get("/api/auth/me").json()["must_change_password"] is True

    # blocked: everything else, including read-only browsing
    for path in ("/api/identities", "/api/sources", "/api/dashboard",
                 "/api/reviews/queue", "/api/audit", "/api/users"):
        resp = client.get(path)
        assert resp.status_code == 403, f"{path} returned {resp.status_code}"
        assert resp.json()["detail"] == "Password change required"


def test_changing_password_lifts_the_gate(admin_client, client):
    username, password = _admin_and_temp_user(admin_client)
    client.post("/api/auth/login", json={"username": username, "password": password})

    r = client.post("/api/auth/change-password", json={
        "current_password": password, "new_password": "BrandNewPass!2026"})

    assert r.status_code == 200, r.text
    # The change ended this session; the gate must be lifted for the NEXT one.
    assert client.post("/api/auth/login", json={"username": username, "password": "BrandNewPass!2026"}).status_code == 200
    assert client.get("/api/auth/me").json()["must_change_password"] is False
    # now a normal reviewer endpoint is reachable again
    assert client.get("/api/reviews/queue").status_code == 200


def test_admin_session_is_not_gated(admin_client):
    """The bootstrap admin is not a must-change account; sanity guard."""
    assert admin_client.get("/api/dashboard").status_code == 200


def test_same_password_does_not_lift_the_gate(admin_client, client):
    """Re-submitting the temporary password must not count as a change."""
    username, password = _admin_and_temp_user(admin_client)
    client.post("/api/auth/login", json={"username": username, "password": password})

    r = client.post("/api/auth/change-password", json={
        "current_password": password, "new_password": password})

    assert r.status_code == 400, r.text
    assert "differ" in r.json()["detail"]
    assert client.get("/api/auth/me").json()["must_change_password"] is True
    assert client.get("/api/sources").status_code == 403

    ok = client.post("/api/auth/change-password", json={
        "current_password": password, "new_password": "BrandNewPass!2026"})
    assert ok.status_code == 200, ok.text
    # The change ended this session; the gate is lifted for the next one.
    assert client.post("/api/auth/login", json={"username": username, "password": "BrandNewPass!2026"}).status_code == 200
    assert client.get("/api/auth/me").json()["must_change_password"] is False


def test_write_requests_are_gated_too(admin_client, client):
    username, password = _admin_and_temp_user(admin_client)
    client.post("/api/auth/login", json={"username": username, "password": password})

    r = client.post("/api/sources", json={"name": "Nope", "source_type": "csv"})

    assert r.status_code == 403, r.text
    # logout stays reachable so the user is never trapped in the session
    assert client.post("/api/auth/logout").status_code == 200


def test_change_password_failures_count_toward_lockout(admin_client, client):
    """Otherwise the endpoint is an unlimited oracle for the current password."""
    username, password = _admin_and_temp_user(admin_client)
    client.post("/api/auth/login", json={"username": username, "password": password})

    for _ in range(5):
        r = client.post("/api/auth/change-password", json={
            "current_password": "wrong-guess", "new_password": "BrandNewPass!2026"})
        assert r.status_code == 400, r.text

    # The right password no longer helps until the lockout expires.
    r = client.post("/api/auth/change-password", json={
        "current_password": password, "new_password": "BrandNewPass!2026"})
    assert r.status_code == 423, r.text


def test_route_path_strips_root_path():
    """The allow-list must match the path routing sees, not the raw one."""
    from starlette.requests import Request  # noqa: PLC0415

    from app.routers.deps import _route_path  # noqa: PLC0415

    def _req(path, root=""):
        return Request({"type": "http", "path": path, "root_path": root, "method": "GET",
                        "headers": [], "query_string": b""})

    assert _route_path(_req("/api/auth/me")) == "/api/auth/me"
    assert _route_path(_req("/api/auth/me", "/iag")) == "/api/auth/me"       # proxy strips
    assert _route_path(_req("/iag/api/auth/me", "/iag")) == "/api/auth/me"   # proxy keeps
    assert _route_path(_req("/iag/api/sources", "/iag")) == "/api/sources"   # still gated
    # Boundary cases: strip only at a real segment boundary, or "/" and
    # trailing-slash roots would produce "api/auth/me" and lock the user out.
    assert _route_path(_req("/api/auth/me", "/")) == "/api/auth/me"
    assert _route_path(_req("/iag/api/auth/me", "/iag/")) == "/iag/api/auth/me"
    assert _route_path(_req("/iagx/api/auth/me", "/iag")) == "/iagx/api/auth/me"


def test_gate_allow_list_is_wired_through_root_path(admin_client):
    """Proxy keeps the prefix and sets root_path: routing strips it, so the
    allow-list must too -- or the user is 403'd on /api/auth/me itself."""
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from app.main import app  # noqa: PLC0415

    username, password = _admin_and_temp_user(admin_client)
    with TestClient(app, root_path="/iag") as prefixed:
        r = prefixed.post("/api/auth/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text

        me = prefixed.get("/iag/api/auth/me")

        assert me.status_code == 200, me.text
        assert me.json()["must_change_password"] is True
        assert prefixed.get("/iag/api/sources").status_code == 403


def test_change_password_counters_reset_on_success(admin_client, client):
    """A lockout earned before a successful change must not carry over."""
    username, password = _admin_and_temp_user(admin_client)
    client.post("/api/auth/login", json={"username": username, "password": password})

    def _wrong():
        return client.post("/api/auth/change-password", json={
            "current_password": "wrong-guess", "new_password": "BrandNewPass!2026"})

    for _ in range(4):
        assert _wrong().status_code == 400
    ok = client.post("/api/auth/change-password", json={
        "current_password": password, "new_password": "BrandNewPass!2026"})
    assert ok.status_code == 200, ok.text
    # The change ended this session: sign in on the new password, then
    # probe. Without the reset the first of these would reach the
    # threshold and the second would already answer 423.
    assert client.post("/api/auth/login", json={"username": username, "password": "BrandNewPass!2026"}).status_code == 200
    for _ in range(4):
        assert _wrong().status_code == 400
