"""Live LDAP connector proof (Feature 2 Phase E2) against glauth
(compose profile `connectors`). Mirrors live_connector_check.py: create
ldap source -> PUT connector (live bind+search validate) -> manual sync
-> worker pass -> verify accounts + entitlement catalog + audit chain.

Prereq: docker compose --profile connectors up -d glauth
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

BASE = os.environ.get("IAG_BASE_URL", "http://localhost:8090")
GLAUTH_C = os.environ.get("IAG_GLAUTH_CONTAINER", "iag-glauth")
PW = os.environ.get("IAG_BOOTSTRAP_ADMIN_PASSWORD", "")
SRC_NAME = "__live_ldap_connector__"
GLAUTH = "ldap://iag-glauth:3893"
BIND_DN = "cn=svc-iag,ou=svcaccts,ou=users,dc=glauth,dc=com"
BIND_PW = "iag-ldap-proof-svc"
BASE_DN = "dc=glauth,dc=com"
FILTER = "(objectClass=posixAccount)"
ACCOUNT_ATTR = "uid"


def call(method, path, body=None, cookie=None):
    req = urllib.request.Request(BASE + path, method=method)
    if cookie:
        req.add_header("Cookie", cookie)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data) as r:
            sc = r.headers.get("Set-Cookie", "")
            return r.status, json.loads(r.read()), sc
    except urllib.error.HTTPError as e:
        raw = e.read() or b"{}"
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"detail": raw.decode("utf-8", "replace")[:200]}
        return e.code, parsed, ""


def _deactivate_sod_rules_named(cookie, names):
    """PUT is a full replace: resend each rule's own fields with is_active False."""
    st, body, _ = call("GET", "/api/sod/rules", cookie=cookie)
    assert st == 200, f"list sod rules {st}: {body}"
    for r in body["items"]:
        if r["name"] in names and r["is_active"]:
            st, body, _ = call("PUT", f"/api/sod/rules/{r['id']}", cookie=cookie, body={
                "name": r["name"], "description": r["description"],
                "entitlement_a_id": r["entitlement_a_id"],
                "entitlement_b_id": r["entitlement_b_id"],
                "severity": r["severity"], "is_active": False})
            assert st == 200, f"deactivate rule {r['name']} {st}: {body}"


def delete_sources_by_prefix(cookie, prefix):
    """Remove a previous run's proof sources through the API (the delete
    cascades to accounts, catalog and sync runs). A 409 names the active SoD
    rules on the source's catalog: deactivate them, retry once; the cascade
    then removes them with the source."""
    st, body, _ = call("GET", "/api/sources", cookie=cookie)
    assert st == 200, f"list sources {st}: {body}"
    for s in body["items"]:
        if not s["name"].startswith(prefix):
            continue
        st, body, _ = call("DELETE", f"/api/sources/{s['id']}", cookie=cookie)
        if st == 409:
            detail = body.get("detail", "")
            named = detail.split("rule(s): ", 1)[-1].split(". Deactivate", 1)[0]
            _deactivate_sod_rules_named(cookie, {n.strip() for n in named.split(",")})
            st, body, _ = call("DELETE", f"/api/sources/{s['id']}", cookie=cookie)
        assert st == 200, f"delete source {s['id']} ({s['name']}) {st}: {body}"


# --- preconditions -------------------------------------------------------
try:
    r = subprocess.run(["docker", "inspect", GLAUTH_C], capture_output=True, text=True)
    assert r.returncode == 0, "glauth container not running: docker compose --profile connectors up -d glauth"
except AssertionError as e:
    sys.exit(str(e))

print("== LDAP live proof: glauth (posixAccount users, ou= groups) ==")

st, body, cookie = call("POST", "/api/auth/login", {"username": "admin", "password": PW})
assert st == 200, f"login {st}: {body}"
cookie = cookie.split(";")[0] if cookie else ""
assert cookie, "no session cookie"

# cleanup of a previous proof source: the API delete cascades (accounts,
# catalog, sync runs); a 409 (active SoD rule on the catalog) deactivates+retries
delete_sources_by_prefix(cookie, SRC_NAME)

st, body, _ = call("POST", "/api/sources", {"name": SRC_NAME, "source_type": "ldap"}, cookie=cookie)
assert st == 200, f"create source {st}: {body}"
sid = body["id"]
print(f"source #{sid} created (type ldap)")

config = {
    "url": GLAUTH,
    "base_dn": BASE_DN,
    "bind_dn": BIND_DN,
    "filter": FILTER,
    "account_attr": ACCOUNT_ATTR,
}
st, body, _ = call("PUT", f"/api/sources/{sid}/connector",
                   {"config": config, "secret": BIND_PW}, cookie=cookie)
assert st == 200, f"connector PUT {st}: {body}"
print("connector configured + validated (bind + base search ran live against glauth)")

st, body, _ = call("POST", f"/api/sources/{sid}/sync", cookie=cookie)
assert st == 200, f"sync trigger {st}: {body}"
rid = body["run_id"]
print(f"manual sync run #{rid} enqueued")

deadline = time.time() + 90
status = None
detail = {}
while time.time() < deadline:
    st, detail, _ = call("GET", f"/api/syncs/{rid}", cookie=cookie)
    assert st == 200, f"sync detail {st}: {detail}"
    status = detail["status"]
    if status in ("done", "failed", "cancelled"):
        break
    time.sleep(2)
assert status == "done", f"run did not finish: {detail}"
print(f"run done: {json.dumps(detail['stats'])}")
# the bind account is a credential, never an identity: the connector skips it
# by design (connectors.py, "The bind account is a credential, never an identity"),
# so it is counted here - and its group must not be in the catalog below
assert detail["stats"]["entries_skipped"] == 1, \
    f"bind account not skipped: entries_skipped={detail['stats']['entries_skipped']}"

st, body, _ = call("GET", f"/api/sources/{sid}/accounts?page_size=50", cookie=cookie)
assert st == 200, f"accounts {st}: {body}"
vals = {a["account_value"]: a for a in body["items"]}
# svc-iag (bind account) is a posixAccount too but is skipped by design - not here
assert "lp-alice" in vals and "lp-bob" in vals, f"accounts missing: {list(vals)}"
assert "svc-iag" not in vals, "bind account synced as an identity"
print(f"accounts verified: {sorted(vals)}")

st, body, _ = call("GET", f"/api/entitlements?source_id={sid}&page_size=100", cookie=cookie)
assert st == 200, f"entitlements {st}: {body}"
names = {e["name"] for e in body["items"]}
# lp-alice: superheros + vpn + LiveProof-Admins (ou= groups -> RDN value).
# svcaccts is the bind account's group - absent because the bind account is skipped.
expected = {"superheros", "vpn", "LiveProof-Admins"}
assert "svcaccts" not in names, "bind account's group in the catalog - bind account was synced"
missing = expected - names
assert not missing, f"entitlements missing: {missing}; got {sorted(names)}"
print(f"entitlement catalog verified: {sorted(names)}")

st, body, _ = call("GET", "/api/audit/verify", cookie=cookie)
assert st == 200 and body["valid"], f"chain broken: {body}"
print(f"audit chain valid, {body['entries']} entries")

print("LIVE LDAP CHECK PASS")
