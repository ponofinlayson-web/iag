"""A 422 never echoes the submitted value.

FastAPI's default validation error carries `input` - the value that failed, or for a
missing field the whole body. On a credential field that is the credential itself
(`POST /api/users` with a short password). The handler in main.py drops `input` on
every non-SCIM path and keeps everything else byte-identical.
"""
import pytest
from fastapi.testclient import TestClient

from tests.conftest import ADMIN_PASSWORD, ADMIN_USERNAME


@pytest.fixture()
def logged_in(client):
    r = client.post("/api/auth/login", json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return client


def _errors(r):
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, list) and detail
    return detail


def test_a_short_password_is_not_echoed(logged_in):
    # 7 characters: UserCreate.password demands at least 8, so validation - not the
    # route - refuses, and the 422 must carry the diagnosis without the value.
    r = logged_in.post("/api/users", json={"identity_id": 1, "role": "auditor", "password": "Leak-Me"})
    (e,) = _errors(r)
    assert e["loc"] == ["body", "password"]
    assert e["type"] == "string_too_short"
    assert "8 characters" in e["msg"]
    assert "input" not in e
    assert "Leak-Me" not in r.text


def test_a_missing_field_does_not_echo_the_rest_of_the_body(client):
    # login needs no session: a missing password must not return the username that was sent
    r = client.post("/api/auth/login", json={"username": "someone"})
    (e,) = _errors(r)
    assert e["loc"] == ["body", "password"]
    assert e["type"] == "missing"
    assert "input" not in e
    assert "someone" not in r.text


def test_the_diagnosis_survives(logged_in):
    r = logged_in.post("/api/users", json={"identity_id": "not-an-int", "role": "nope", "password": "LongEnough-1"})
    by_loc = {tuple(e["loc"]): e for e in _errors(r)}
    assert by_loc[("body", "identity_id")]["type"] == "int_parsing"
    assert by_loc[("body", "role")]["type"] == "enum"
    assert set(by_loc[("body", "role")]) >= {"type", "loc", "msg"}
    assert "input" not in r.text
    # the constraint metadata is not user data and stays
    assert by_loc[("body", "role")]["ctx"]["expected"]


def test_scim_validation_errors_keep_their_envelope(admin_client):
    # SCIM paths render validation failures as a 400 SCIM envelope (the protocol surface),
    # never as FastAPI's list - the handler's SCIM branch is not touched by this change.
    # The SCIM bodies are raw dicts, so the only validation failure is a non-object body.
    assert admin_client.put("/api/scim/config", json={"enabled": True}).status_code == 200
    token = admin_client.post("/api/scim/token").json()["token"]
    r = admin_client.post("/api/scim/v2/Users", json=["not", "an", "object"],
                          headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 400, r.text
    body = r.json()
    assert body["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:Error"]
    assert "Invalid request body at body" in body["detail"]
    assert isinstance(body["detail"], str) and "input" not in r.text


def test_the_handler_survives_a_shape_it_does_not_know(admin_client, monkeypatch):
    # If a future FastAPI default returns something other than a list of dicts, the
    # request must still get the handler's 422 - not a 500 from inside the handler.
    import app.main as main

    async def odd_default(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=422, content={"detail": {"unexpected": "shape", "input": "x"}})

    monkeypatch.setattr(main, "request_validation_exception_handler", odd_default)
    r = admin_client.post("/api/users", json={"identity_id": 1, "role": "auditor", "password": "short"})
    assert r.status_code == 422, r.text
    assert r.json() == {"detail": {"unexpected": "shape", "input": "x"}}
