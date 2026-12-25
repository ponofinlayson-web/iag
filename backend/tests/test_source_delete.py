"""DELETE /api/sources/{id} for a source that has a catalog.

Found through the API while cleaning up a proof: the route does `db.delete(s)`,
`DataSource.accounts` cascades (all, delete-orphan) but `DataSource.entitlements`
does not, so SQLAlchemy nulls `entitlements.data_source_id` on the way out and
the NOT NULL column refuses -- 500 for every source that ever synced or
uploaded. A source with only accounts deletes fine; that is the half that hid it.

The fix has a trap: `sod_rules.entitlement_a_id/b_id` are ON DELETE CASCADE,
so "add delete-orphan" alone would silently delete every rule that points at
the catalog. Decided: the catalog goes with its source (the column is NOT NULL
and keyed to it); an ACTIVE rule blocks with 409 naming the rules; the audit
entry says what went.
"""
import io
import json


def _source_with_catalog(admin_client, name="Doomed", rows="account,entitlement,privilege\nann,Admin,high\n"):
    r = admin_client.post("/api/sources", json={"name": name, "source_type": "csv"})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    r = admin_client.post(f"/api/sources/{sid}/upload", files={
        "file": ("a.csv", io.BytesIO(rows.encode()), "text/csv")})
    assert r.status_code == 200, r.text
    return sid


def _catalog_ids(admin_client):
    return {e["name"]: e["id"] for e in admin_client.get("/api/entitlements").json()["items"]}


def _audit(admin_client, action):
    r = admin_client.get("/api/audit", params={"page_size": 200})
    assert r.status_code == 200, r.text
    out = []
    for a in r.json()["items"]:
        if a["action"] != action:
            continue
        d = a["details"]
        out.append({"details": json.loads(d) if isinstance(d, str) else d})
    return out


def test_delete_source_with_catalog_is_200_and_takes_the_catalog(admin_client):
    sid = _source_with_catalog(admin_client)
    assert "Admin" in _catalog_ids(admin_client)

    r = admin_client.delete(f"/api/sources/{sid}")
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True}

    assert "Admin" not in _catalog_ids(admin_client)          # catalog went with its source
    r = admin_client.get("/api/sources")
    assert all(s["id"] != sid for s in r.json()["items"])

    entries = _audit(admin_client, "source_deleted")
    assert len(entries) == 1
    d = entries[0]["details"]
    assert d["name"] == "Doomed"
    assert d["accounts_deleted"] == 1 and d["entitlements_deleted"] == 1


def test_delete_source_with_only_accounts_still_200(admin_client):
    # The half that always worked must keep working: a linked account with no
    # catalog row of its own (a connector-shaped source, or a re-uploaded file).
    r = admin_client.post("/api/identities/import", files={
        "file": ("p.csv", io.BytesIO(
            b"employee_id,username,email,first_name,last_name,department,manager_employee_id\n"
            b"E-1,ann,ann@x.io,Ann,A,Finance,\n"), "text/csv")})
    assert r.status_code == 200, r.text
    sid = _source_with_catalog(admin_client, name="OnlyAccounts")
    admin_client.post(f"/api/sources/{sid}/accounts/bulk-link", json={"match_on": "username"})

    r = admin_client.delete(f"/api/sources/{sid}")
    assert r.status_code == 200, r.text
    d = _audit(admin_client, "source_deleted")[0]["details"]
    assert d["name"] == "OnlyAccounts" and d["accounts_deleted"] == 1


def test_delete_source_with_active_sod_rule_is_409_naming_the_rules(admin_client):
    sid = _source_with_catalog(admin_client, rows=(
        "account,entitlement,privilege\nann,Admin,high\nann,Deploy,high\n"))
    ents = _catalog_ids(admin_client)
    r = admin_client.post("/api/sod/rules", json={
        "name": "Admin vs Deploy", "entitlement_a_id": ents["Admin"],
        "entitlement_b_id": ents["Deploy"], "severity": "high"})
    assert r.status_code == 200, r.text
    r = admin_client.post("/api/sod/rules", json={
        "name": "Deploy vs Admin (other way)", "entitlement_a_id": ents["Deploy"],
        "entitlement_b_id": ents["Admin"], "severity": "low"})
    assert r.status_code == 200, r.text

    r = admin_client.delete(f"/api/sources/{sid}")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert "Admin vs Deploy" in detail and "Deploy vs Admin (other way)" in detail
    assert "deactivate" in detail.lower()

    # Nothing moved: source, catalog and both rules are all still there.
    assert admin_client.get(f"/api/sources/{sid}").status_code == 200
    assert set(_catalog_ids(admin_client)) == {"Admin", "Deploy"}
    rules = admin_client.get("/api/sod/rules").json()
    rules = rules.get("items", rules) if isinstance(rules, dict) else rules
    assert {x["name"] for x in rules} == {"Admin vs Deploy", "Deploy vs Admin (other way)"}
    assert _audit(admin_client, "source_deleted") == []


def test_delete_source_with_only_inactive_rules_goes_and_the_audit_names_them(admin_client):
    sid = _source_with_catalog(admin_client, rows=(
        "account,entitlement,privilege\nann,Admin,high\nann,Deploy,high\n"))
    ents = _catalog_ids(admin_client)
    r = admin_client.post("/api/sod/rules", json={
        "name": "Old rule", "entitlement_a_id": ents["Admin"],
        "entitlement_b_id": ents["Deploy"], "is_active": False})
    assert r.status_code == 200, r.text

    r = admin_client.delete(f"/api/sources/{sid}")
    assert r.status_code == 200, r.text

    rules = admin_client.get("/api/sod/rules").json()
    rules = rules.get("items", rules) if isinstance(rules, dict) else rules
    assert rules == [], "the inactive rule was removed by the cascade, and must be named in the audit"
    d = _audit(admin_client, "source_deleted")[0]["details"]
    assert d["rules_removed"] == ["Old rule"]


def test_delete_missing_source_is_404(admin_client):
    assert admin_client.delete("/api/sources/999999").status_code == 404


def test_delete_cascades_even_when_the_catalog_is_loaded_in_the_session(
        admin_client, worker_session):
    # passive_deletes alone nulls the FK of LOADED children (-> the NOT NULL 500
    # is back the day any route loads s.entitlements before deleting). The
    # relationship therefore also cascades the delete; this is the test that
    # fails if someone "simplifies" it back to passive_deletes=True.
    import asyncio
    from sqlalchemy import select, text
    from sqlalchemy.orm import selectinload
    from app.models.source import DataSource

    sid = _source_with_catalog(admin_client, name="LoadedThenDeleted")

    async def run():
        async with worker_session() as maker, maker() as db:
            ds = (await db.execute(
                select(DataSource).where(DataSource.id == sid)
                .options(selectinload(DataSource.entitlements)))).scalar_one()
            assert len(ds.entitlements) == 1
            await db.delete(ds)
            await db.commit()
            n = (await db.execute(text(
                "select count(*) from entitlements where data_source_id = :s"),
                {"s": sid})).scalar_one()
            return n
    assert asyncio.run(run()) == 0
