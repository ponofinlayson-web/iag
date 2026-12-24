"""Source CRUD: the U was missing (REQUIREMENTS 4 promises CRUD).

Before this, a source's owner could only be chosen at creation and never
corrected -- which silently broke source_owner reviewer resolution for every
source created without one (preview just reports "source has no owner with a
login" for all of its accounts).
"""
import io
import json

PEOPLE = (
    b"employee_id,username,email,first_name,last_name,department\n"
    b"E-1,alice,alice@x.io,Alice,Andrews,Engineering\n"
    b"E-2,bob,bob@x.io,Bob,Brown,Finance\n"
)


def _make_source(client, **overrides):
    body = {"name": "App Directory", "source_type": "csv"}
    body.update(overrides)
    return client.post("/api/sources", json=body).json()["id"]


def test_update_source_sets_owner_after_creation(admin_client):
    admin_client.post("/api/identities/import",
                      files={"file": ("p.csv", io.BytesIO(PEOPLE), "text/csv")})
    src_id = _make_source(admin_client)
    assert admin_client.get(f"/api/sources/{src_id}").json()["owner_identity_id"] is None

    r = admin_client.put(f"/api/sources/{src_id}", json={"owner_employee_id": "E-1"})

    assert r.status_code == 200, r.text
    # `changed` keys mirror the request field names (and the audit `changes`
    # dict); the nested `owner` block below is a different, response-only shape.
    assert r.json()["changed"] == ["owner_employee_id"]
    assert r.json()["owner_identity_id"] is not None
    # The owner must be readable back, or nobody can tell why reviewer
    # resolution skipped every account in this source.
    detail = admin_client.get(f"/api/sources/{src_id}").json()
    assert detail["owner_identity_id"] == r.json()["owner_identity_id"]
    assert detail["owner"]["employee_id"] == "E-1"
    listed = admin_client.get("/api/sources").json()["items"]
    assert [s for s in listed if s["id"] == src_id][0]["owner"]["username"] == "alice"


def test_update_source_partial_put_keeps_other_fields(admin_client):
    src_id = _make_source(admin_client, name="Partial Source", description="keep me")

    r = admin_client.put(f"/api/sources/{src_id}", json={"description": "changed"})

    assert r.status_code == 200, r.text
    body = admin_client.get(f"/api/sources/{src_id}").json()
    assert body["description"] == "changed"
    assert body["name"] == "Partial Source"          # untouched
    assert body["source_type"] == "csv"              # untouched


def test_update_source_blank_description_clears(admin_client):
    src_id = _make_source(admin_client, name="Blank Desc", description="original")

    admin_client.put(f"/api/sources/{src_id}", json={"description": ""})

    assert admin_client.get(f"/api/sources/{src_id}").json()["description"] is None


def test_update_source_rejects_duplicate_name(admin_client):
    _make_source(admin_client, name="Unique A")
    b_id = _make_source(admin_client, name="Unique B")

    r = admin_client.put(f"/api/sources/{b_id}", json={"name": "Unique A"})

    assert r.status_code == 409, r.text


def test_update_source_rejects_unknown_owner_and_type(admin_client):
    src_id = _make_source(admin_client, name="Validate Me")

    assert admin_client.put(f"/api/sources/{src_id}",
                            json={"owner_employee_id": "E-NOPE"}).status_code == 400
    assert admin_client.put(f"/api/sources/{src_id}",
                            json={"source_type": "not-a-type"}).status_code == 400


def test_update_source_unknown_id_is_404(admin_client):
    assert admin_client.put("/api/sources/999999", json={"name": "Nope"}).status_code == 404


def test_update_source_is_audited(admin_client):
    src_id = _make_source(admin_client, name="Audited Source")

    admin_client.put(f"/api/sources/{src_id}", json={"description": "now audited"})

    audit = admin_client.get("/api/audit", params={"page_size": 200}).json()
    actions = [e["action"] for e in audit["items"]]
    assert "source_updated" in actions
    entry = [e for e in audit["items"] if e["action"] == "source_updated"][-1]
    # `details` is a JSON string column by design (typed as string in the
    # frontend client), so parse it rather than indexing it.
    changes = json.loads(entry["details"])["changes"]
    assert changes["description"]["to"] == "now audited"


def test_update_source_explicit_null_clears(admin_client):
    """`null` and an omitted key are different requests; only null clears."""
    admin_client.post("/api/identities/import",
                      files={"file": ("p.csv", io.BytesIO(PEOPLE), "text/csv")})
    src_id = _make_source(admin_client, name="Null Semantics", description="original",
                          owner_employee_id="E-1")

    r = admin_client.put(f"/api/sources/{src_id}",
                         json={"description": None, "owner_employee_id": None})

    assert r.status_code == 200, r.text
    assert r.json()["changed"] == ["description", "owner_employee_id"]
    body = admin_client.get(f"/api/sources/{src_id}").json()
    assert body["description"] is None
    assert body["owner_identity_id"] is None


def test_update_source_is_active_null_is_a_noop(admin_client):
    """A boolean has no "cleared" state; null must not deactivate anything."""
    src_id = _make_source(admin_client, name="Still Active")

    r = admin_client.put(f"/api/sources/{src_id}", json={"is_active": None})

    assert r.status_code == 200, r.text
    assert r.json()["changed"] == []
    assert r.json()["is_active"] is True


def test_owner_change_audits_employee_ids_on_both_sides(admin_client):
    admin_client.post("/api/identities/import",
                      files={"file": ("p.csv", io.BytesIO(PEOPLE), "text/csv")})
    src_id = _make_source(admin_client, owner_employee_id="E-1")

    admin_client.put(f"/api/sources/{src_id}", json={"owner_employee_id": "E-2"})

    audit = admin_client.get("/api/audit", params={"page_size": 200}).json()
    entry = [e for e in audit["items"] if e["action"] == "source_updated"][-1]
    changes = json.loads(entry["details"])["changes"]
    # Same identifier on both sides; an identity PK on one side and an
    # employee id on the other reads as a change even when it is not one.
    assert changes["owner_employee_id"] == {"from": "E-1", "to": "E-2"}


def test_update_source_response_echoes_changed_fields(admin_client):
    src_id = _make_source(admin_client, name="Echo Me")

    r = admin_client.put(f"/api/sources/{src_id}",
                         json={"description": "echoed", "source_type": "ldap"})

    assert r.status_code == 200, r.text
    assert r.json()["description"] == "echoed"
    assert r.json()["source_type"] == "ldap"
