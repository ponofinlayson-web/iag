"""The live-proof scripts clean up their sources through the API.

`live_ldap_check.py` and `live_enforce_check.py` used to delete their proof
sources with psql - "API delete has no cascade", the workaround for the bug
that made DELETE /api/sources/{id} answer 500. The API cascades now, so the
scripts use it; a 409 (an active SoD rule on the source's catalog) must be
handled by deactivating the named rules and retrying.

The scripts are host-run proofs with no test harness of their own; here their
`call` is pointed at the real app through the TestClient, so the 409 text and
the PUT body are the real ones, not a mock of them.
"""
import ast
import io
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts"


def _load(name):
    """The scripts run their proof at import (and exit when glauth is not up),
    so only the imports and the two cleanup helpers are exec'd - their real
    source, not a copy of it."""
    tree = ast.parse((SCRIPTS / f"{name}.py").read_text(encoding="utf-8"))
    wanted = {"_deactivate_sod_rules_named", "delete_sources_by_prefix"}
    keep = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)) or (
                isinstance(node, ast.FunctionDef) and node.name in wanted):
            keep.append(node)
    mod = types.ModuleType(f"live_{name}")
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(SCRIPTS / f"{name}.py"), "exec"), mod.__dict__)
    return mod


@pytest.fixture(params=["live_ldap_check", "live_enforce_check"])
def script(request, client, monkeypatch):
    mod = _load(request.param)
    cookie_holder = {}

    def call(method, path, body=None, cookie=None):
        r = client.request(method, path, json=body, headers={"Cookie": cookie_holder["c"]} if cookie_holder else {})
        try:
            parsed = r.json()
        except ValueError:
            parsed = {"detail": r.text[:200]}
        return r.status_code, parsed, r.headers.get("set-cookie", "")

    # the helpers resolve `call` from their module globals at call time
    mod.call = call
    return mod, cookie_holder


def _login(cookie_holder, client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "adminpass123"})
    assert r.status_code == 200, r.text
    cookie_holder["c"] = r.headers["set-cookie"].split(";")[0]


def _make_rule(client, cookie, name, a, b):
    r = client.post("/api/sod/rules", headers={"Cookie": cookie},
                    json={"name": name, "entitlement_a_id": a, "entitlement_b_id": b})
    assert r.status_code == 200, r.text


def _upload(client, cookie, sid, rows):
    r = client.post(f"/api/sources/{sid}/upload", headers={"Cookie": cookie},
                    files={"file": ("access.csv", io.BytesIO(rows.encode()), "text/csv")})
    assert r.status_code == 200, r.text


def _source_with_catalog(client, cookie, name):
    r = client.post("/api/sources", headers={"Cookie": cookie}, json={"name": name, "source_type": "csv"})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    _upload(client, cookie, sid, "account,entitlement\nann,Admin\nbob,Audit\n")
    ents = {e["name"]: e["id"] for e in client.get("/api/entitlements", headers={"Cookie": cookie}).json()["items"]}
    return sid, ents


def _sources(client, cookie):
    return {s["name"]: s["id"] for s in client.get("/api/sources", headers={"Cookie": cookie}).json()["items"]}


def test_active_rule_409_then_deactivate_then_cascade(script, client):
    mod, holder = script
    _login(holder, client)
    c = holder["c"]
    sid, ents = _source_with_catalog(client, c, "__live_probe_a__")
    _make_rule(client, c, "__live_probe_rule__", ents["Admin"], ents["Audit"])
    # a second source with the same prefix but no rule goes in the same pass
    sid2, _ = _source_with_catalog(client, c, "__live_probe_b__")
    keep, _ = _source_with_catalog(client, c, "keep_me")

    mod.delete_sources_by_prefix(c, "__live_probe_")

    names = _sources(client, c)
    assert names == {"keep_me": keep}, names
    # the rule was deactivated (PUT with its own fields, is_active False), then
    # removed by the cascade together with the catalog it pointed at
    rules = client.get("/api/sod/rules", headers={"Cookie": c}).json()["items"]
    assert "__live_probe_rule__" not in {r["name"] for r in rules}
    # the catalog went with its sources; the kept source's catalog is intact
    ents_now = client.get("/api/entitlements", headers={"Cookie": c}).json()["items"]
    assert {e["source_id"] for e in ents_now} == {keep}, {e["source_id"] for e in ents_now}


def test_nothing_to_delete_is_a_noop(script, client):
    mod, holder = script
    _login(holder, client)
    _source_with_catalog(client, holder["c"], "unrelated")
    mod.delete_sources_by_prefix(holder["c"], "__live_probe_")
    assert {s["name"] for s in client.get("/api/sources", headers={"Cookie": holder["c"]}).json()["items"]} >= {"unrelated"}
