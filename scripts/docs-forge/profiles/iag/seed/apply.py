"""Apply the admin-guide seed fixture to a FRESH IAG stack through the public API.

    python apply.py [--base-url http://localhost:8091]
                    [--admin-username admin]
                    [--admin-password-env IAG_BOOTSTRAP_ADMIN_PASSWORD]
                    [--env-file <path to .env>]
                    [fixture.json]

Every write goes through /api as the bootstrap admin (cookie session; API keys are
read-only), in a fixed order, and nothing is written by SQL. The run succeeds only
when every call was 2xx AND a final read-back of every created object matches the
fixture. Exit codes: 0 applied and verified; 1 the first failed call or any
read-back mismatch (the reason is printed); 2 usage error.

Refuses a stack that already carries a fixture identity (employee id prefix
E-DOC-): a re-run must never double the data. Never run it against a stack whose
data matters - it is for the documentation capture and for a disposable review
environment. The admin password is read from the environment (or --env-file),
never from argv; an --env-file line is read verbatim (no inline comments: in
`KEY=value # note` the comment becomes part of the value; surrounding single or
double quotes are removed); nothing secret is printed - the one-time API key value
is discarded.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILURES: list[str] = []
CALLS: list[dict] = []


class CallFailed(Exception):
    pass


def _safe_detail(parsed) -> str:
    """What of a failed response may reach the log: never a submitted value. FastAPI's 422
    echoes the failing field's `input` - a password that fails validation comes back verbatim."""
    if isinstance(parsed, dict) and isinstance(parsed.get("detail"), list):
        return "; ".join(f"{'.'.join(map(str, e.get('loc', [])))}: {e.get('msg', '')} ({e.get('type', '')})"
                         for e in parsed["detail"] if isinstance(e, dict))
    if isinstance(parsed, dict) and isinstance(parsed.get("detail"), str):
        return parsed["detail"]
    if isinstance(parsed, dict):
        return "keys: " + ",".join(sorted(parsed))
    return type(parsed).__name__


class Client:
    """One cookie session against one stack. The session cookie is sent as an
    explicit header so a `Secure` cookie on an http:// dev stack still works."""

    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")
        self.cookie: str | None = None

    def request(self, method: str, path: str, body=None, *, raw: bytes | None = None,
                content_type: str | None = None) -> tuple[int, dict | list | str | None]:
        headers = {"Accept": "application/json"}
        data = None
        if raw is not None:
            data = raw
            headers["Content-Type"] = content_type or "application/octet-stream"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.cookie:
            headers["Cookie"] = self.cookie
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                status, payload, hdrs = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            status, payload, hdrs = e.code, e.read(), e.headers
        setc = hdrs.get("Set-Cookie")
        if setc:
            name, _, rest = setc.partition("=")
            if name == "iag_session":
                self.cookie = name + "=" + rest.split(";")[0]
        text = payload.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(text) if text else None
        except json.JSONDecodeError:
            parsed = text
        CALLS.append({"method": method, "path": path, "status": status})
        return status, parsed

    def call(self, method: str, path: str, body=None, **kw) -> dict | list:
        status, parsed = self.request(method, path, body, **kw)
        if not 200 <= status < 300:
            raise CallFailed(f"{method} {path} -> {status}: {_safe_detail(parsed)}")
        return parsed  # type: ignore[return-value]

    def login(self, username: str, password: str) -> dict:
        return self.call("POST", "/api/auth/login", {"username": username, "password": password})


def multipart(field: str, filename: str, content: bytes, content_type: str) -> tuple[bytes, str]:
    boundary = "----iagfixture" + uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {content_type}\r\n\r\n").encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILURES.append(name + (f": {detail}" if detail else ""))


def by_name(items: list[dict], key: str = "name") -> dict:
    return {i[key]: i for i in items}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fixture", nargs="?", default=str(HERE / "fixture.json"))
    ap.add_argument("--base-url", default=os.environ.get("IAG_BASE_URL", "http://localhost:8091"))
    ap.add_argument("--admin-username", default=os.environ.get("IAG_BOOTSTRAP_ADMIN_USERNAME", "admin"))
    ap.add_argument("--admin-password-env", default="IAG_BOOTSTRAP_ADMIN_PASSWORD")
    ap.add_argument("--env-file", default=None, help="a .env to read the password variable from (default: repo .env)")
    args = ap.parse_args()

    if not Path(args.fixture).is_file():
        print(f"fixture not found: {args.fixture}")
        return 2
    fixture = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    if fixture.get("version") != 1:
        print(f"unsupported fixture version {fixture.get('version')!r}")
        return 2

    password = os.environ.get(args.admin_password_env, "")
    if not password:
        env_file = Path(args.env_file) if args.env_file else HERE.parents[4] / ".env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.startswith(args.admin_password_env + "="):
                    password = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not password:
        print("no admin password: set the variable named by --admin-password-env "
              "(default IAG_BOOTSTRAP_ADMIN_PASSWORD) or pass --env-file")
        return 2

    prefix = fixture["identity_prefix"]
    admin = Client(args.base_url)

    # 0. Sign in first (the identity search needs a session), then refuse a stack
    #    that already carries the fixture - before anything is written.
    try:
        me = admin.login(args.admin_username, password)
    except CallFailed as e:
        print(f"REFUSED: admin login failed ({e})")
        return 1
    existing = admin.call("GET", f"/api/identities?q={urllib.parse.quote(prefix)}&include_inactive=true&page_size=1")
    total = existing.get("total") if isinstance(existing, dict) else None
    if total is None:
        # fail closed: a response without `total`
        # cannot prove the stack is fresh, so the loader must not proceed
        print(f"REFUSED: cannot tell whether {args.base_url} carries {prefix}* identities "
              f"(no 'total' in the identity search response) - apply.py needs a fresh stack")
        return 1
    if not isinstance(total, int) or isinstance(total, bool):
        # a bool is an int in Python - refuse it too (a non-integer refuses with a message)
        print(f"REFUSED: the identity search response on {args.base_url} reports 'total' as "
              f"{type(total).__name__}, not an integer - apply.py needs a fresh stack")
        return 1
    if total > 0:
        print(f"REFUSED: {total} identit{'y' if total == 1 else 'ies'} with prefix {prefix} "
              f"already exist on {args.base_url} - apply.py needs a fresh stack")
        return 1
    print(f"connected to {args.base_url} as {args.admin_username} (role {me.get('role')}); stack carries no {prefix}* identity")

    expect = fixture.get("expect", {})
    try:
        # 1. Identities - one CSV import (upsert by employee_id; per-row errors are fatal here).
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        cols = ["employee_id", "username", "email", "first_name", "last_name", "department", "job_title", "manager_employee_id"]
        w.writerow(cols)
        for i in fixture["identities"]:
            w.writerow([i.get(c, "") if i.get(c) is not None else "" for c in cols])
        raw, ctype = multipart("file", "identities.csv", buf.getvalue().encode("utf-8"), "text/csv")
        res = admin.call("POST", "/api/identities/import", raw=raw, content_type=ctype)
        check("identities imported", res.get("created") == len(fixture["identities"]) and not res.get("errors"),
              f"created {res.get('created')}, errors {res.get('errors')}")
        identities = admin.call("GET", f"/api/identities?page_size=200&include_inactive=true")["items"]
        ident_by_username = {i["username"]: i for i in identities if i.get("username")}
        ident_by_emp = {i["employee_id"]: i for i in identities}

        # 2. Sources; the CSV source gets its accounts and entitlements.
        source_ids: dict[str, int] = {}
        for s in fixture["sources"]:
            r = admin.call("POST", "/api/sources", {
                "name": s["name"], "source_type": s["source_type"],
                "description": s.get("description"), "owner_employee_id": s.get("owner_employee_id")})
            source_ids[s["name"]] = r["id"]
            print(f"PASS  source '{s['name']}' ({s['source_type']}) -> id {r['id']}")
            if s.get("csv"):
                rows = s["csv"]
                text = io.StringIO()
                cw = csv.writer(text, lineterminator="\n")
                cw.writerows(rows)
                raw, ctype = multipart("file", "accounts.csv", text.getvalue().encode("utf-8"), "text/csv")
                up = admin.call("POST", f"/api/sources/{r['id']}/upload", raw=raw, content_type=ctype)
                accounts = {row[0] for row in rows[1:] if row and row[0]}
                ents = {row[1] for row in rows[1:] if len(row) > 1 and row[1]}
                check(f"accounts uploaded to '{s['name']}'",
                      up.get("accounts_created") == len(accounts) and up.get("entitlements_created") == len(ents),
                      f"{up}")
            if s.get("link_by_username"):
                bl = admin.call("POST", f"/api/sources/{r['id']}/accounts/bulk-link", {"match_on": "username"})
                print(f"PASS  bulk-link on '{s['name']}': {bl}")

        # 3. Explicit links (second accounts that share a person).
        for link in fixture.get("links", []):
            sid = source_ids[link["source"]]
            accs = admin.call("GET", f"/api/sources/{sid}/accounts?linked=unlinked&page_size=200")["items"]
            acc = next((a for a in accs if a["account_value"] == link["account"]), None)
            ident = ident_by_username.get(link["identity_username"])
            if acc is None or ident is None:
                raise CallFailed(f"link {link}: account or identity not found (account={acc}, identity={ident and ident['id']})")
            admin.call("PUT", f"/api/sources/{sid}/accounts/{acc['id']}/link", {"identity_id": ident["id"]})
            print(f"PASS  linked '{link['account']}' -> {link['identity_username']}")

        # 4. Entitlement classification.
        ents = admin.call("GET", "/api/entitlements?page_size=200")["items"]
        ent_by_name = by_name(ents)
        for name, level in fixture["entitlement_privilege"].items():
            admin.call("PUT", f"/api/entitlements/{ent_by_name[name]['id']}/privilege", {"privilege_level": level})
        check("entitlement privilege levels set", len(fixture["entitlement_privilege"]) == len(ent_by_name),
              f"{len(fixture['entitlement_privilege'])} of {len(ent_by_name)}")

        # 5. Logins: created with must_change_password, so each one changes it once and signs in again.
        user_ids: dict[str, int] = {}
        for u in fixture.get("users", []):
            ident = ident_by_username[u["identity_username"]]
            r = admin.call("POST", "/api/users", {"identity_id": ident["id"], "role": u["role"], "password": u["password"]})
            user_ids[u["identity_username"]] = r["id"]
            uc = Client(args.base_url)
            uc.login(u["identity_username"], u["password"])
            new_pw = u["password"] + "-v2"
            uc.call("POST", "/api/auth/change-password", {"current_password": u["password"], "new_password": new_pw})
            uc.login(u["identity_username"], new_pw)
            uc.call("GET", "/api/auth/me")
            uc.call("POST", "/api/auth/logout")
            if u.get("disabled"):
                admin.call("PUT", f"/api/users/{r['id']}/status", {"is_active": False})
            print(f"PASS  login {u['identity_username']} ({u['role']}{' , disabled' if u.get('disabled') else ''})")

        # 6. Remediation rules first: revocations create the actions against them.
        for rule in fixture.get("remediation_rules", []):
            admin.call("POST", "/api/remediation/rules", rule)
            print(f"PASS  remediation rule '{rule['name']}'")

        # 7. SoD rules and one evaluation each.
        for rule in fixture.get("sod_rules", []):
            r = admin.call("POST", "/api/sod/rules", {
                "name": rule["name"], "description": rule.get("description"), "severity": rule.get("severity", "high"),
                "entitlement_a_id": ent_by_name[rule["entitlement_a"]]["id"],
                "entitlement_b_id": ent_by_name[rule["entitlement_b"]]["id"]})
            run = admin.call("POST", f"/api/sod/rules/{r['id']}/run")
            check(f"sod rule '{rule['name']}' evaluated", run.get("violation_count") == rule.get("expect_violations"),
                  f"violations {run.get('violation_count')}")

        # 8. Campaign: preview -> stage -> start -> decisions as the reviewer (the source owner = admin).
        c = fixture["campaign"]
        scope = dict(c.get("scope", {}))
        if "data_sources" in scope:
            scope["data_source_ids"] = [source_ids[n] for n in scope.pop("data_sources")]
        camp = admin.call("POST", "/api/campaigns", {
            "name": c["name"], "description": c.get("description"), "review_mode": c.get("review_mode", "source_owner"),
            "scope": scope, "deadline": c.get("deadline")})
        cid = camp["id"]
        prev = admin.call("POST", f"/api/campaigns/{cid}/preview")
        check("campaign preview matches the fixture", prev.get("will_create") == c.get("expect_in_scope"),
              f"in scope {prev.get('total_in_scope')}, will create {prev.get('will_create')}, skipped {len(prev.get('skipped', []))}")
        admin.call("POST", f"/api/campaigns/{cid}/stage")
        started = admin.call("POST", f"/api/campaigns/{cid}/start")
        check("campaign started", started.get("reviews_created") == c.get("expect_in_scope"), f"{started}")
        queue = admin.call("GET", "/api/reviews/queue?page_size=200")["items"]
        review_by_account = {q["account_value"]: q["id"] for q in queue}
        for account in c.get("approve", []):
            admin.call("POST", f"/api/reviews/{review_by_account[account]}/submit", {"decision": "approve",
                                                                                     "comments": "Access confirmed with the owner."})
        for account, comment in c.get("revoke", {}).items():
            admin.call("POST", f"/api/reviews/{review_by_account[account]}/submit", {"decision": "revoke", "comments": comment})
        left = admin.call("GET", "/api/reviews/queue?page_size=1").get("total")
        check("reviews decided as in the fixture", left == len(c.get("pending", [])), f"{left} pending, expected {len(c.get('pending', []))}")

        # 9. API keys (the one-time value is discarded), risk run.
        for k in fixture.get("api_keys", []):
            admin.call("POST", "/api/api-keys", k)
            print(f"PASS  api key '{k['name']}' ({k['role']})")
        if fixture.get("risk", {}).get("run"):
            rr = admin.call("POST", "/api/risk/runs")
            print(f"PASS  risk run: {rr.get('scored_identities')} identities, average {rr.get('average_score')}")
    except CallFailed as e:
        print(f"FAIL  {e}")
        print(json.dumps({"applied": False, "calls": len(CALLS), "reason": str(e)}))
        return 1

    # 10. Read-back of everything the screenshots depend on.
    identities = admin.call("GET", f"/api/identities?q={urllib.parse.quote(prefix)}&include_inactive=true&page_size=200")["items"]
    check("read-back: identity count", len(identities) == expect.get("identities", len(fixture["identities"])),
          f"{len(identities)}")
    got = {i["employee_id"]: i for i in identities}
    bad = [f["employee_id"] for f in fixture["identities"]
           if not got.get(f["employee_id"]) or any(got[f["employee_id"]].get(k) != f.get(k) for k in
           ("username", "email", "department", "job_title", "manager_employee_id"))]
    check("read-back: identity fields incl. managers", not bad, ", ".join(bad[:5]))
    for s in fixture["sources"]:
        accs = admin.call("GET", f"/api/sources/{source_ids[s['name']]}/accounts?page_size=200")["items"]
        check(f"read-back: accounts on '{s['name']}'", len(accs) == expect.get("accounts", {}).get(s["name"], len(accs)), f"{len(accs)}")
        if s.get("csv"):
            want = {row[0]: (row[1], row[2]) for row in s["csv"][1:] if row and row[0]}
            unlinked = sum(1 for a in accs if a["identity_id"] is None)
            wrong = [a["account_value"] for a in accs if want.get(a["account_value"]) != (a["entitlement_name"], a["privilege_level"])]
            check(f"read-back: entitlement + privilege per account on '{s['name']}'", not wrong, ", ".join(wrong[:5]))
            expected_unlinked = sum(1 for a in want if a not in ident_by_username and a not in
                                    {l["account"] for l in fixture.get("links", []) if l["source"] == s["name"]})
            check(f"read-back: unlinked accounts on '{s['name']}'", unlinked == expected_unlinked, f"{unlinked}, expected {expected_unlinked}")
    ents = admin.call("GET", "/api/entitlements?page_size=200")["items"]
    check("read-back: entitlement count", len(ents) == expect.get("entitlements", len(ents)), f"{len(ents)}")
    wrong = [e["name"] for e in ents if fixture["entitlement_privilege"].get(e["name"]) != e.get("privilege_level")]
    check("read-back: entitlement privilege levels", not wrong, ", ".join(wrong[:5]))
    users = admin.call("GET", "/api/users?page_size=200")["items"]
    users_by_name = {u.get("username"): u for u in users}
    wrong = [u["identity_username"] for u in fixture.get("users", [])
             if not users_by_name.get(u["identity_username"]) or users_by_name[u["identity_username"]].get("role") != u["role"]
             or users_by_name[u["identity_username"]].get("must_change_password")
             or bool(users_by_name[u["identity_username"]].get("is_active")) == bool(u.get("disabled"))]
    check("read-back: logins (role, status)", not wrong, ", ".join(wrong[:5]))
    camp_now = admin.call("GET", f"/api/campaigns/{cid}")
    check("read-back: campaign", camp_now.get("status") == "active"
          and camp_now.get("total_reviews") == c.get("expect_in_scope")
          and camp_now.get("completed_reviews") == len(c.get("approve", [])) + len(c.get("revoke", {})),
          f"status {camp_now.get('status')}, {camp_now.get('completed_reviews')}/{camp_now.get('total_reviews')}")
    actions = admin.call("GET", "/api/remediation/actions?page_size=200")
    n_actions = actions.get("total", len(actions.get("items", []))) if isinstance(actions, dict) else len(actions)
    check("read-back: remediation actions", n_actions == expect.get("remediation_actions", n_actions), f"{n_actions}")
    outbox = admin.call("GET", "/api/reminders/outbox?page_size=200")
    check("read-back: reminder outbox", outbox.get("total") == c.get("expect_in_scope"), f"{outbox.get('total')}")
    keys = admin.call("GET", "/api/api-keys")
    key_names = {k["name"] for k in (keys.get("items", keys) if isinstance(keys, dict) else keys)}
    check("read-back: api keys", all(k["name"] in key_names for k in fixture.get("api_keys", [])), ", ".join(sorted(key_names)))
    if fixture.get("risk", {}).get("run"):
        summary = admin.call("GET", "/api/risk/summary")
        check("read-back: risk summary", summary.get("scored_identities") == expect.get("risk_scored_identities"),
              f"{summary.get('scored_identities')} scored")
    sod = admin.call("GET", "/api/sod/rules")
    check("read-back: sod rules", {r["name"] for r in sod.get("items", sod)} == {r["name"] for r in fixture.get("sod_rules", [])})

    ok = not FAILURES
    print(json.dumps({"applied": ok, "calls": len(CALLS), "failures": FAILURES}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
