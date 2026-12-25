"""Feature 6 phase B: SCIM protocol surface (auth gate, CRUD, filter, paging)."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.core.apikeys import hash_key
from app.db import get_db
from app.models.identity import Identity
from app.models.scim import ScimSettings

ERROR_URN = "urn:ietf:params:scim:api:messages:2.0:Error"
USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
TOKEN = "iag_scim_test_bearer_token_value_0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _direct_session(client):
    override = client.app.dependency_overrides[get_db]

    async def _go():
        gen = override()
        s = await gen.__anext__()
        try:
            yield s
        finally:
            await gen.aclose()

    return _go()


def _set_scim(client, *, enabled=True, token=TOKEN):
    """Seed/replace the single settings row; creates tables on first use."""
    import json

    async def _go():
        async for s in _direct_session(client):
            row = await s.get(ScimSettings, 1)
            if row is None:
                row = ScimSettings(id=1, config="{}")
                s.add(row)
            row.config = json.dumps({"enabled": enabled})
            row.token_hash = hash_key(token) if token else None
            await s.commit()

    asyncio.run(_go())


def _seed_identities(client, count):
    async def _go():
        async for s in _direct_session(client):
            s.add_all([
                Identity(employee_id=f"E-{i:04d}", username=f"u{i:04d}",
                         email=f"u{i:04d}@x.io")
                for i in range(1, count + 1)
            ])
            await s.commit()

    asyncio.run(_go())


def _audit_feed_stats(client):
    r = client.get("/api/audit/feed/stats")
    assert r.status_code == 200, r.text
    return r.json()


def _create(client, **overrides) -> dict:
    body = {
        "schemas": [USER_URN],
        "userName": "jdoe",
        "externalId": "E-SCIM-1",
        "name": {"givenName": "Jane", "familyName": "Doe"},
        "emails": [{"value": "jdoe@x.io", "type": "work", "primary": True}],
        "title": "Dev",
        "department": "Eng",
        "active": True,
    }
    body.update(overrides)
    r = client.post("/api/scim/v2/Users", headers=AUTH, json=body)
    assert r.status_code == 201, r.text
    return r.json()


# --- auth gate ---


def test_503_envelope_when_surface_off(client):
    # No settings row at all: enabled=false by absence.
    r = client.get("/api/scim/v2/Users")
    assert r.status_code == 503
    assert r.json()["schemas"] == [ERROR_URN]
    assert r.json()["status"] == "503"


def test_503_when_enabled_but_no_token(client):
    _set_scim(client, enabled=True, token=None)
    r = client.get("/api/scim/v2/Users", headers=AUTH)
    assert r.status_code == 503
    assert r.json()["schemas"] == [ERROR_URN]


def test_401_missing_and_bad_token(client):
    _set_scim(client)
    r = client.get("/api/scim/v2/Users")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["schemas"] == [ERROR_URN]
    r = client.get("/api/scim/v2/Users", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    assert r.json()["schemas"] == [ERROR_URN]


def test_401_for_api_key_style_token(client):
    # A valid /api api-key must NOT open the SCIM surface: different
    # credential class (spec: SCIM token authority is exactly SCIM).
    _set_scim(client)
    r = client.get("/api/scim/v2/Users", headers={"Authorization": "Bearer iag_1_whatever"})
    assert r.status_code == 401


def test_disabled_flag_gates_even_with_valid_token(client):
    _set_scim(client, enabled=False)
    r = client.get("/api/scim/v2/Users", headers=AUTH)
    assert r.status_code == 503


# --- ServiceProviderConfig ---


def test_spc_served_behind_auth(client):
    _set_scim(client)
    r = client.get("/api/scim/v2/ServiceProviderConfig", headers=AUTH)
    assert r.status_code == 200
    spc = r.json()
    assert spc["patch"]["supported"] is True
    assert spc["bulk"]["supported"] is False


# --- create ---


def test_create_201_echo_and_audit(admin_client):
    _set_scim(admin_client)
    body = _create(admin_client)
    assert body["id"] == "E-SCIM-1"
    assert body["externalId"] == "E-SCIM-1"
    assert body["userName"] == "jdoe"
    assert body["active"] is True
    assert body["meta"]["resourceType"] == "User"
    stats = _audit_feed_stats(admin_client)
    assert stats["chain_valid"] is True
    entries = admin_client.get("/api/audit/feed?limit=50").text.splitlines()
    created = [e for e in entries if '"scim_user_created"' in e]
    assert len(created) == 1
    assert '"actor_username":"scim"' in created[0].replace(", ", ",").replace('", "', '"')
    assert '"actor_id":null' in created[0] or '"actor_id": null' in created[0]


@pytest.mark.parametrize("content_type, expected_status, label", [
    ("application/scim+json", 201, "the RFC 7644 media type every IdP sends"),
    ("application/json", 201, "what our own tests and curl send"),
    (None, 400, "no Content-Type at all: the body is not parsed as JSON"),
    ("text/plain", 400, "a wrong type: refused, not guessed at"),
])
def test_create_media_types_an_idp_may_send(admin_client, content_type, expected_status, label):
    """What a POST /Users does for each media type a client might name. The
    IdP in the field is Entra ID or Okta, which post `application/scim+json`;
    our tests post `application/json`: both are read the same way - 201, the
    echoed resource, one audit row. No Content-Type or a non-JSON one is
    refused with 400 in the SCIM error envelope (schemas, status, detail) -
    never FastAPI's 422 body, never a 500 - and writes nothing. FastAPI's
    body parsing changed between 0.141 and 0.168 (#41); this pins all four
    across that and every later bump."""
    _set_scim(admin_client)
    headers = dict(AUTH)
    if content_type is not None:
        headers["Content-Type"] = content_type
    body = {"schemas": [USER_URN], "userName": "ct-user", "externalId": "E-CT", "active": True}
    r = admin_client.post("/api/scim/v2/Users", headers=headers, content=json.dumps(body).encode())
    assert r.status_code == expected_status, f"{label}: {r.status_code} {r.text[:200]}"

    entries = admin_client.get("/api/audit/feed?limit=50").text.splitlines()
    created = [e for e in entries if '"scim_user_created"' in e]
    if expected_status == 201:
        got = r.json()
        assert got["userName"] == "ct-user" and got["externalId"] == "E-CT" and got["active"] is True
        assert len(created) == 1
    else:
        error = r.json()
        assert error["schemas"] == [ERROR_URN] and error["status"] == "400"
        assert "detail" in error
        assert created == []  # refused means refused: no identity, no audit row
    # Row 27 (TASKS): every /api/scim/v2 response, 2xx and the error envelopes
    # alike, carries RFC 7644's media type - whichever way the client named its body.
    assert r.headers["content-type"].startswith("application/scim+json")


SCIM_MEDIA = "application/scim+json"


def _media_type(r) -> str:
    return r.headers["content-type"].split(";")[0].strip()


def test_every_v2_response_carries_the_scim_media_type(admin_client):
    """RFC 7644 s3.1: the media type of the response body is application/scim+json -
    for the resource responses and for every error envelope the surface renders
    (400 validation, 401 token, 404, 409, 503 surface-off). Each exit of the
    router is exercised once: a dict return (the default response class), the
    ScimError handler, the RequestValidationError handler, the bare 204."""
    _set_scim(admin_client)
    assert _media_type(admin_client.get("/api/scim/v2/ServiceProviderConfig")) == SCIM_MEDIA
    created = admin_client.post("/api/scim/v2/Users", headers=AUTH, json={
        "schemas": [USER_URN], "userName": "mt-user", "externalId": "E-MT", "active": True})
    assert created.status_code == 201, created.text
    assert _media_type(created) == SCIM_MEDIA
    assert _media_type(admin_client.get("/api/scim/v2/Users")) == SCIM_MEDIA
    assert _media_type(admin_client.get("/api/scim/v2/Users/E-MT")) == SCIM_MEDIA
    assert _media_type(admin_client.patch("/api/scim/v2/Users/E-MT", headers=AUTH,
                                          json={"schemas": [USER_URN], "Operations": [
                                              {"op": "replace", "path": "title", "value": "x"}]})) == SCIM_MEDIA

    # the error envelopes - each through the handler that renders it
    assert _media_type(admin_client.get("/api/scim/v2/Users/nope")) == SCIM_MEDIA  # 404 ScimError
    dup = admin_client.post("/api/scim/v2/Users", headers=AUTH, json={
        "schemas": [USER_URN], "userName": "mt-user", "externalId": "E-OTHER"})
    assert dup.status_code == 409 and _media_type(dup) == SCIM_MEDIA
    bad = admin_client.post("/api/scim/v2/Users", headers=AUTH, content=b"[]")
    assert bad.status_code == 400 and _media_type(bad) == SCIM_MEDIA  # RequestValidationError -> 400 envelope
    gone = admin_client.delete("/api/scim/v2/Users/E-MT", headers=AUTH)
    # the bare 204: no body, so no Content-Type at all (RFC 9110 s8.6) - Starlette
    # omits it; there is nothing to label and we do not force one on
    assert gone.status_code == 204 and gone.content == b"" and "content-type" not in gone.headers

    # N3 (review 068): an UNDEFINED v2 path - any method - is the SCIM 404 envelope
    # in the SCIM media type, never FastAPI's {"detail": "Not Found"} / 405 in JSON.
    # HEAD and OPTIONS are in the list too (review 071 R1); HEAD carries headers only.
    for method, path in (("get", "/api/scim/v2/Groups"), ("post", "/api/scim/v2/Groups"),
                         ("patch", "/api/scim/v2/Groups/g1"), ("get", "/api/scim/v2/nope/deeper"),
                         ("head", "/api/scim/v2/Groups"), ("options", "/api/scim/v2/Groups"),
                         ("get", "/api/scim/v2"), ("get", "/api/scim/v2/")):
        kwargs = {} if method in ("get", "head", "options") else {"json": {"userName": "x"}}
        r = getattr(admin_client, method)(path, headers=AUTH, **kwargs)
        assert r.status_code == 404 and _media_type(r) == SCIM_MEDIA, (method, path, r.text)
        assert "allow" not in r.headers  # 405 + Allow: was the JSON answer this replaces
        assert not r.history, (method, path, [h.status_code for h in r.history])  # answered directly, never via a 307
        if method != "head":
            assert r.json()["schemas"] == [ERROR_URN] and r.json()["status"] == "404"

    _set_scim(admin_client, enabled=False)
    off = admin_client.get("/api/scim/v2/Users")
    assert off.status_code == 503 and _media_type(off) == SCIM_MEDIA  # the surface-off gate


def test_401_carries_the_scim_media_type(client):
    r = client.get("/api/scim/v2/Users", headers={"Authorization": "Bearer wrong"})
    assert r.status_code in (401, 503)  # 503 until a token exists; either is the SCIM envelope
    assert r.json()["schemas"] == [ERROR_URN]
    assert _media_type(r) == SCIM_MEDIA
    # the catch-all (N3) sits behind the same gate: a stranger gets the token
    # error, never a hint about which paths exist - HEAD and OPTIONS included (071 R1)
    for method in ("get", "head", "options"):
        r = getattr(client, method)("/api/scim/v2/Groups", headers={"Authorization": "Bearer wrong"})
        assert r.status_code in (401, 503) and _media_type(r) == SCIM_MEDIA, (method, r.status_code)
        assert "allow" not in r.headers


def test_the_console_endpoints_stay_application_json(admin_client):
    """/api/scim/config and /api/scim/token are the admin console's, not the protocol's."""
    r = admin_client.get("/api/scim/config")
    assert r.status_code == 200 and _media_type(r) == "application/json"
    t = admin_client.post("/api/scim/token")
    assert t.status_code == 201 and _media_type(t) == "application/json"
    bad = admin_client.put("/api/scim/config", json={"enabled": "yes"})
    assert bad.status_code == 400 and _media_type(bad) == "application/json"  # validation path, not v2
    # and a non-SCIM endpoint is untouched by the SCIM media type
    assert _media_type(admin_client.get("/api/health")) == "application/json"


def test_a_scim_error_raised_outside_v2_keeps_application_json(admin_client):
    """The media type follows the PATH, not the exception class (goose review
    064/065 N2): no admin endpoint raises ScimError today; if one ever did, its
    envelope must not turn scim+json. A throwaway route proves the rule on the
    real app; it is removed whatever happens."""
    from starlette.routing import Route

    from app.core.scim import ScimError
    from app.main import app

    async def _raise(request):
        raise ScimError(400, "a probe, not a real endpoint")

    # inserted at the FRONT: the SPA's StaticFiles mount on "/" is already in the
    # table and would swallow the path (404) before a route appended after it
    probe_route = Route("/api/scim/probe-raise", endpoint=_raise, methods=["GET"])
    app.router.routes.insert(0, probe_route)
    try:
        r = admin_client.get("/api/scim/probe-raise")
        assert r.status_code == 400 and r.json()["schemas"] == [ERROR_URN]
        assert _media_type(r) == "application/json"
    finally:
        app.router.routes.remove(probe_route)


def test_create_409s_on_each_duplicate(admin_client):
    _set_scim(admin_client)
    _create(admin_client)
    # same userName
    r = admin_client.post("/api/scim/v2/Users", headers=AUTH, json={
        "userName": "jdoe", "externalId": "E-OTHER"})
    assert r.status_code == 409
    assert "userName" in r.json()["detail"]
    # same email
    r = admin_client.post("/api/scim/v2/Users", headers=AUTH, json={
        "userName": "unique1", "externalId": "E-OTHER",
        "emails": [{"value": "jdoe@x.io"}]})
    assert r.status_code == 409
    # same externalId
    r = admin_client.post("/api/scim/v2/Users", headers=AUTH, json={
        "userName": "unique2", "externalId": "E-SCIM-1"})
    assert r.status_code == 409


def test_create_400_missing_username_or_externalid(admin_client):
    _set_scim(admin_client)
    r = admin_client.post("/api/scim/v2/Users", headers=AUTH, json={"externalId": "E-X"})
    assert r.status_code == 400
    assert r.json()["schemas"] == [ERROR_URN]
    r = admin_client.post("/api/scim/v2/Users", headers=AUTH, json={"userName": "x"})
    assert r.status_code == 400
    assert "externalId" in r.json()["detail"]


# --- list + filter + paging ---


def test_list_paging_and_totals(admin_client):
    _set_scim(admin_client)
    _seed_identities(admin_client, 5)
    r = admin_client.get("/api/scim/v2/Users?startIndex=2&count=2", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["totalResults"] == 6  # 5 seeded + E-ADMIN from conftest
    assert body["startIndex"] == 2
    assert body["itemsPerPage"] == 2
    assert [u["id"] for u in body["Resources"]] == ["E-0001", "E-0002"]  # id order, E-ADMIN first


def test_list_count_clamped_to_max(admin_client):
    _set_scim(admin_client)
    _seed_identities(admin_client, 205)
    r = admin_client.get("/api/scim/v2/Users?count=100000", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["totalResults"] == 206
    assert body["itemsPerPage"] == 200  # PAGE_MAX_COUNT clamp


def test_list_filters_each_field(admin_client):
    _set_scim(admin_client)
    _seed_identities(admin_client, 5)
    r = admin_client.get(
        '/api/scim/v2/Users?filter=userName eq "u0002"', headers=AUTH)
    assert [u["userName"] for u in r.json()["Resources"]] == ["u0002"]
    r = admin_client.get(
        '/api/scim/v2/Users?filter=emails.value eq "u0003@x.io"', headers=AUTH)
    assert [u["userName"] for u in r.json()["Resources"]] == ["u0003"]
    r = admin_client.get(
        '/api/scim/v2/Users?filter=externalId eq "E-ADMIN"', headers=AUTH)
    assert [u["userName"] for u in r.json()["Resources"]] == ["admin"]


def test_list_filter_unsupported_400_envelope(admin_client):
    _set_scim(admin_client)
    r = admin_client.get('/api/scim/v2/Users?filter=userName co "u"', headers=AUTH)
    assert r.status_code == 400
    assert r.json()["schemas"] == [ERROR_URN]


def test_get_user_404_envelope(admin_client):
    _set_scim(admin_client)
    r = admin_client.get("/api/scim/v2/Users/E-NOPE", headers=AUTH)
    assert r.status_code == 404
    assert r.json()["schemas"] == [ERROR_URN]


# --- PUT / PATCH ---


def test_put_replaces_mutable_attrs(admin_client):
    _set_scim(admin_client)
    _create(admin_client)
    r = admin_client.put("/api/scim/v2/Users/E-SCIM-1", headers=AUTH, json={
        "userName": "jdoe2", "externalId": "E-SCIM-1",
        "name": {"givenName": "Janet", "familyName": "Doe"},
        "emails": [{"value": "janet@x.io"}], "title": "Sr Dev", "active": False})
    assert r.status_code == 200
    body = r.json()
    assert body["userName"] == "jdoe2"
    assert body["title"] == "Sr Dev"
    assert body["active"] is False


def test_put_externalid_mismatch_400(admin_client):
    _set_scim(admin_client)
    _create(admin_client)
    r = admin_client.put("/api/scim/v2/Users/E-SCIM-1", headers=AUTH, json={
        "userName": "jdoe", "externalId": "E-DIFFERENT"})
    assert r.status_code == 400
    assert "externalId" in r.json()["detail"]


def test_patch_active_flip_okta_shape(admin_client):
    _set_scim(admin_client)
    _create(admin_client)
    r = admin_client.patch("/api/scim/v2/Users/E-SCIM-1", headers=AUTH, json={
        "Operations": [{"op": "replace", "value": {"active": False}}]})
    assert r.status_code == 200
    assert r.json()["active"] is False


def test_patch_name_parts_compose(admin_client):
    # Regression for the phase-A gap: flat dotted name paths must reach
    # the identity, not silently no-op.
    _set_scim(admin_client)
    _create(admin_client)
    r = admin_client.patch("/api/scim/v2/Users/E-SCIM-1", headers=AUTH, json={
        "Operations": [{"op": "replace", "path": "name.familyName", "value": "Smith"}]})
    assert r.status_code == 200
    assert r.json()["name"]["familyName"] == "Smith"


def test_patch_add_remove_400(admin_client):
    _set_scim(admin_client)
    _create(admin_client)
    r = admin_client.patch("/api/scim/v2/Users/E-SCIM-1", headers=AUTH, json={
        "Operations": [{"op": "add", "path": "active", "value": True}]})
    assert r.status_code == 400
    r = admin_client.patch("/api/scim/v2/Users/E-SCIM-1", headers=AUTH, json={
        "Operations": [{"op": "remove", "path": "title"}]})
    assert r.status_code == 400


def test_patch_nothing_writable_no_audit(admin_client):
    # Path-less replace whose value object is empty folds to zero
    # writable fields: 200 echo (normalize_patch contract: empty fold =
    # nothing writable), and no audit entry - nothing changed.
    _set_scim(admin_client)
    _create(admin_client)
    before = _audit_feed_stats(admin_client)["total_entries"]
    r = admin_client.patch("/api/scim/v2/Users/E-SCIM-1", headers=AUTH, json={
        "Operations": [{"op": "replace", "value": {}}]})
    assert r.status_code == 200
    after = _audit_feed_stats(admin_client)["total_entries"]
    assert after == before


def test_put_uniqueness_409(admin_client):
    _set_scim(admin_client)
    _create(admin_client)
    _create(admin_client, userName="smith", externalId="E-SCIM-2",
            emails=[{"value": "smith@x.io"}])
    r = admin_client.put("/api/scim/v2/Users/E-SCIM-2", headers=AUTH, json={
        "userName": "jdoe", "emails": [{"value": "smith@x.io"}]})
    assert r.status_code == 409


# --- DELETE ---


def test_delete_soft_and_idempotent_with_audit(admin_client):
    _set_scim(admin_client)
    _create(admin_client)
    r = admin_client.delete("/api/scim/v2/Users/E-SCIM-1", headers=AUTH)
    assert r.status_code == 204
    # still readable, now inactive
    r = admin_client.get("/api/scim/v2/Users/E-SCIM-1", headers=AUTH)
    assert r.json()["active"] is False
    # second delete: 204 again, second audit entry (IdP retry recorded)
    before = _audit_feed_stats(admin_client)["total_entries"]
    r = admin_client.delete("/api/scim/v2/Users/E-SCIM-1", headers=AUTH)
    assert r.status_code == 204
    after = _audit_feed_stats(admin_client)["total_entries"]
    assert after == before + 1
    depro = admin_client.get("/api/audit/feed?limit=10").text
    assert depro.count('"scim_user_deprovisioned"') >= 2


def test_delete_404_envelope(admin_client):
    _set_scim(admin_client)
    r = admin_client.delete("/api/scim/v2/Users/E-NOPE", headers=AUTH)
    assert r.status_code == 404
    assert r.json()["schemas"] == [ERROR_URN]


# --- chain ---


def test_chain_valid_after_write_flows(admin_client):
    _set_scim(admin_client)
    _create(admin_client)
    admin_client.patch("/api/scim/v2/Users/E-SCIM-1", headers=AUTH, json={
        "Operations": [{"op": "replace", "path": "active", "value": False}]})
    admin_client.delete("/api/scim/v2/Users/E-SCIM-1", headers=AUTH)
    assert _audit_feed_stats(admin_client)["chain_valid"] is True


def test_deactivating_a_person_also_reaches_their_logins_whatever_the_path(admin_client):
    """Whichever path turns a person off, the logins go with them (review
    PASS G S2): SCIM DELETE and PATCH active=false run the same cascade as
    the Identities tab - one audited row per login, actor "scim" - while
    the IdP still gets the plain SCIM answer, and a retry writes nothing
    new."""
    import json

    _set_scim(admin_client)
    _create(admin_client)
    ident_id = admin_client.get("/api/identities", params={"q": "jdoe"}).json()["items"][0]["id"]
    login_id = admin_client.post("/api/users", json={
        "identity_id": ident_id, "role": "reviewer", "password": "passw0rd1"}).json()["id"]

    assert admin_client.delete("/api/scim/v2/Users/E-SCIM-1", headers=AUTH).status_code == 204
    logins = {u["id"]: u for u in admin_client.get("/api/users").json()["items"]}
    assert logins[login_id]["is_active"] is False
    rows = admin_client.get("/api/audit", params={"action": "user_status_changed"}).json()["items"]
    assert [(i["actor_username"], json.loads(i["details"])) for i in rows if i["entity_id"] == login_id] == [
        ("scim", {"is_active": False, "via": "identity_deactivated"})]
    # IdP retry: 204 again, the login is already off - no second login row
    assert admin_client.delete("/api/scim/v2/Users/E-SCIM-1", headers=AUTH).status_code == 204
    rows = admin_client.get("/api/audit", params={"action": "user_status_changed"}).json()["items"]
    assert len([i for i in rows if i["entity_id"] == login_id]) == 1

    _create(admin_client, userName="jroe", externalId="E-SCIM-2",
            emails=[{"value": "jroe@x.io", "type": "work", "primary": True}])
    ident2 = admin_client.get("/api/identities", params={"q": "jroe"}).json()["items"][0]["id"]
    login2 = admin_client.post("/api/users", json={
        "identity_id": ident2, "role": "reviewer", "password": "passw0rd1"}).json()["id"]
    r = admin_client.patch("/api/scim/v2/Users/E-SCIM-2", headers=AUTH, json={
        "Operations": [{"op": "replace", "value": {"active": False}}]})
    assert r.status_code == 200 and r.json()["active"] is False
    logins = {u["id"]: u for u in admin_client.get("/api/users").json()["items"]}
    assert logins[login2]["is_active"] is False
    # turning the person back on through SCIM does not restore the login
    r = admin_client.patch("/api/scim/v2/Users/E-SCIM-2", headers=AUTH, json={
        "Operations": [{"op": "replace", "value": {"active": True}}]})
    assert r.status_code == 200 and r.json()["active"] is True
    logins = {u["id"]: u for u in admin_client.get("/api/users").json()["items"]}
    assert logins[login2]["is_active"] is False
    assert _audit_feed_stats(admin_client)["chain_valid"] is True
