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
    assert client.get("/api/auth/me").json()["must_change_password"] is False
    # now a normal reviewer endpoint is reachable again
    assert client.get("/api/reviews/queue").status_code == 200


def test_admin_session_is_not_gated(admin_client):
    """The bootstrap admin is not a must-change account; sanity guard."""
    assert admin_client.get("/api/dashboard").status_code == 200
