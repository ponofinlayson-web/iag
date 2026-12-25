"""The API sequence the Sources page's delete dialog drives, end to end.

Mirrors the ui-walkthrough act (scripts/e2e/ui_walkthrough.py, Act 16) request
for request, so the backend contract behind the dialog is proven in the suite
on every run - the walkthrough itself needs a browser and a stack.
"""
import io


def _upload(client, cookie, sid, rows):
    r = client.post(f"/api/sources/{sid}/upload", headers={"Cookie": cookie},
                    files={"file": ("access.csv", io.BytesIO(rows.encode()), "text/csv")})
    assert r.status_code == 200, r.text


def test_dialog_sequence_counts_409_rule_page_deactivate_delete(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "adminpass123"})
    assert r.status_code == 200, r.text
    cookie = f"iag_session={client.cookies.get('iag_session')}" if client.cookies.get("iag_session") else ""

    # the dialog reads account_count from the list and the catalog size from
    # GET /api/entitlements?source_id= (total, so a catalog over a page is not
    # under-counted)
    r = client.post("/api/sources", json={"name": "E-UI-SRC-1", "source_type": "csv"})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    _upload(client, cookie, sid, "account,entitlement\nann,Admin\nbob,Audit\n")
    items = client.get("/api/sources").json()["items"]
    me = next(s for s in items if s["id"] == sid)
    assert me["account_count"] == 2, me
    total = client.get(f"/api/entitlements?source_id={sid}&page_size=1").json()["total"]
    assert total == 2, total

    # an active rule on the catalog -> the delete answers 409 naming it
    ents = client.get(f"/api/entitlements?source_id={sid}&page_size=10").json()["items"]
    r = client.post("/api/sod/rules", json={"name": "E-UI-SRC-1 rule",
                                            "entitlement_a_id": ents[0]["id"], "entitlement_b_id": ents[1]["id"]})
    assert r.status_code == 200, r.text
    rule_id = r.json()["id"]
    r = client.delete(f"/api/sources/{sid}")
    assert r.status_code == 409, r.text
    assert "active SoD rule" in r.json()["detail"]
    assert "E-UI-SRC-1 rule" in r.json()["detail"]  # the dialog shows this verbatim

    # "Go to SoD Rules" lands on /sod; the fix is done there: deactivate (PUT
    # is a full replace) ...
    rule = client.get(f"/api/sod/rules/{rule_id}").json()
    r = client.put(f"/api/sod/rules/{rule_id}", json={
        "name": rule["name"], "description": rule.get("description"),
        "entitlement_a_id": rule["entitlement_a_id"], "entitlement_b_id": rule["entitlement_b_id"],
        "severity": rule["severity"], "is_active": False})
    assert r.status_code == 200, r.text

    # ... then the delete goes through, the notice can name the source, and
    # the row is gone from the list
    r = client.delete(f"/api/sources/{sid}")
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert sid not in {s["id"] for s in client.get("/api/sources").json()["items"]}
