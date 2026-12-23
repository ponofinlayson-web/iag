"""Upload must survive a snapshot that repeats an account value.

Regression: the CSV snapshot importer bulk-queued new Account rows without
flushing, so a second row for the same account_value still SELECTed nothing
and queued a duplicate INSERT. It died at commit with
UniqueViolationError on uq_account_per_source (HTTP 500) -- and a real
directory extract repeats accounts constantly, because one account carries
one entitlement reference (REQUIREMENTS 3.3).
"""
import io

DUP_ROWS = (
    "account,entitlement,privilege\n"
    "alice,Engineering Admin,high\n"
    "alice,Read Only,low\n"
    "alice,Vpn Users,low\n"
    "bob,Finance Approver,moderate\n"
)


def test_upload_repeated_account_does_not_500(admin_client):
    admin_client.post("/api/identities/import", files={
        "file": ("people.csv", io.BytesIO(
            b"employee_id,username,email,first_name,last_name,department\n"
            b"E-1,alice,alice@x.io,Alice,Andrews,Engineering\n"
            b"E-2,bob,bob@x.io,Bob,Brown,Finance\n"), "text/csv")})
    src_id = admin_client.post("/api/sources", json={
        "name": "App Directory", "source_type": "csv",
        "owner_employee_id": "E-ADMIN"}).json()["id"]

    r = admin_client.post(f"/api/sources/{src_id}/upload", files={
        "file": ("access.csv", io.BytesIO(DUP_ROWS.encode()), "text/csv")})

    assert r.status_code == 200, r.text
    body = r.json()
    # alice appears 3x -> 1 account, bob once -> 1 account; 4 distinct
    # entitlements total, and alice's 2 later rows supersede the first.
    assert body["accounts_created"] == 2
    assert body["entitlements_created"] == 4
    assert body["entitlements_superseded"] == 2


def test_upload_repeated_account_keeps_last_entitlement(admin_client):
    """Last row wins, and the account must still be linked/usable."""
    admin_client.post("/api/identities/import", files={
        "file": ("people.csv", io.BytesIO(
            b"employee_id,username,email,first_name,last_name,department\n"
            b"E-1,alice,alice@x.io,Alice,Andrews,Engineering\n"), "text/csv")})
    src_id = admin_client.post("/api/sources", json={
        "name": "App Directory", "source_type": "csv",
        "owner_employee_id": "E-ADMIN"}).json()["id"]

    admin_client.post(f"/api/sources/{src_id}/upload", files={
        "file": ("access.csv", io.BytesIO(
            b"account,entitlement,privilege\nalice,First,high\nalice,Second,low\n"),
            "text/csv")})

    accounts = admin_client.get(f"/api/sources/{src_id}/accounts").json()
    items = accounts["items"] if isinstance(accounts, dict) else accounts
    alice = [a for a in items if a["account_value"] == "alice"]
    assert len(alice) == 1, alice
    assert alice[0]["entitlement_name"] == "Second"
    assert alice[0]["privilege_level"] == "low"


def test_upload_is_idempotent_on_re_run(admin_client):
    """Re-uploading the same snapshot must not duplicate anything."""
    admin_client.post("/api/identities/import", files={
        "file": ("people.csv", io.BytesIO(
            b"employee_id,username,email,first_name,last_name,department\n"
            b"E-1,alice,alice@x.io,Alice,Andrews,Engineering\n"), "text/csv")})
    src_id = admin_client.post("/api/sources", json={
        "name": "App Directory", "source_type": "csv",
        "owner_employee_id": "E-ADMIN"}).json()["id"]
    payload = {"file": ("access.csv", io.BytesIO(
        b"account,entitlement,privilege\nalice,Admin,high\n"), "text/csv")}

    first = admin_client.post(f"/api/sources/{src_id}/upload", files=payload).json()
    second = admin_client.post(f"/api/sources/{src_id}/upload", files=payload).json()

    assert first["accounts_created"] == 1 and first["entitlements_created"] == 1
    assert second["accounts_created"] == 0 and second["entitlements_created"] == 0
    assert second["entitlements_superseded"] == 0


def test_first_assignment_is_not_a_supersede(admin_client):
    """An account that had no entitlement and gains one was never dropped
    from anything. The first counter reported it as superseded anyway."""
    admin_client.post("/api/identities/import", files={
        "file": ("people.csv", io.BytesIO(
            b"employee_id,username,email,first_name,last_name,department\n"
            b"E-1,alice,alice@x.io,Alice,Andrews,Engineering\n"), "text/csv")})
    src_id = admin_client.post("/api/sources", json={
        "name": "App Directory", "source_type": "csv",
        "owner_employee_id": "E-ADMIN"}).json()["id"]

    def _upload(rows: bytes):
        return admin_client.post(f"/api/sources/{src_id}/upload", files={
            "file": ("access.csv", io.BytesIO(rows), "text/csv")}).json()

    first = _upload(b"account,entitlement,privilege\nalice,,high\n")
    second = _upload(b"account,entitlement,privilege\nalice,Admin,high\n")

    assert first["entitlements_superseded"] == 0
    assert second["entitlements_superseded"] == 0
    assert second["entitlements_created"] == 1
