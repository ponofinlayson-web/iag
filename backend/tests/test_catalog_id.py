"""`Entitlement.catalog_id` is a sequence: a number is never reused.

Regression: both sites that create an entitlement derived the number from
`COUNT(*) + 1`. Delete the highest row and the next insert reused its id
with certainty - the UNIQUE index cannot see a collision with a row that is
gone, so the catalog silently handed one access right the identity of
another. The counter row in `id_counters` is bumped in the insert's own
transaction; the first id after migration 0012 is one past the highest that
exists.
"""
import asyncio
import io
import sqlite3

from app.core.sync_worker import run_pass
from tests.test_sync_worker import SETTINGS, _configure, _make_source, _snapshot


def _upload(admin_client, src_id: int, rows: str) -> None:
    r = admin_client.post(f"/api/sources/{src_id}/upload", files={
        "file": ("access.csv", io.BytesIO(rows.encode()), "text/csv")})
    assert r.status_code == 200, r.text


def _source(admin_client) -> int:
    admin_client.post("/api/identities/import", files={
        "file": ("people.csv", io.BytesIO(
            b"employee_id,username,email,first_name,last_name,department\n"
            b"E-1,alice,alice@x.io,Alice,Andrews,Engineering\n"), "text/csv")})
    r = admin_client.post("/api/sources", json={
        "name": "App Directory", "source_type": "csv", "owner_employee_id": "E-ADMIN"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _catalog_ids(admin_client) -> list[str]:
    return sorted(e["catalog_id"] for e in admin_client.get("/api/entitlements").json()["items"])


def _delete_entitlements(admin_client, catalog_id: str) -> None:
    con = sqlite3.connect(admin_client.app.state.test_db_path)
    try:
        con.execute("DELETE FROM entitlements WHERE catalog_id = ?", (catalog_id,))
        con.commit()
    finally:
        con.close()


def test_upload_numbers_from_one_and_increments(admin_client):
    src_id = _source(admin_client)
    _upload(admin_client, src_id, "account,entitlement,privilege\nalice,First,high\n")
    _upload(admin_client, src_id, "account,entitlement,privilege\nbob,Second,low\n")
    assert _catalog_ids(admin_client) == ["ENT-00001", "ENT-00002"]


def test_deleted_highest_id_is_not_reused(admin_client):
    """The regression: COUNT(*)+1 handed out ENT-00002 twice."""
    src_id = _source(admin_client)
    _upload(admin_client, src_id, "account,entitlement,privilege\nalice,First,high\n")
    _upload(admin_client, src_id, "account,entitlement,privilege\nbob,Second,low\n")
    assert _catalog_ids(admin_client) == ["ENT-00001", "ENT-00002"]

    _delete_entitlements(admin_client, "ENT-00002")
    _upload(admin_client, src_id, "account,entitlement,privilege\ncarol,Third,low\n")

    ids = _catalog_ids(admin_client)
    assert ids == ["ENT-00001", "ENT-00003"], ids


def test_worker_and_upload_share_one_counter(admin_client, worker_session):
    """A sync and an upload must not number past each other."""
    src_id = _make_source(admin_client)
    asyncio.run(_configure(worker_session, src_id))

    async def fetch_ok(config, secret):
        return _snapshot("alice:high:Eng Admin")

    async def go():
        async with worker_session() as maker:
            return await run_pass(maker, fetch=fetch_ok, settings=SETTINGS)

    asyncio.run(go())
    assert _catalog_ids(admin_client) == ["ENT-00001"]

    other = _source(admin_client)
    _upload(admin_client, other, "account,entitlement,privilege\nbob,Read Only,low\n")
    assert _catalog_ids(admin_client) == ["ENT-00001", "ENT-00002"]

    # The worker's next pass brings a new right and must skip the deleted 2.
    _delete_entitlements(admin_client, "ENT-00002")
    asyncio.run(_configure(worker_session, src_id))

    async def fetch_new(config, secret):
        return _snapshot("alice:high:Eng Admin|Vpn Users")

    async def go_new():
        async with worker_session() as maker:
            return await run_pass(maker, fetch=fetch_new, settings=SETTINGS)

    asyncio.run(go_new())
    assert _catalog_ids(admin_client) == ["ENT-00001", "ENT-00003"]



def test_stale_counter_answers_409_and_writes_nothing(admin_client):
    """The UNIQUE(catalog_id) backstop: with the counter behind the data, the
    upload answers 409 naming the id - never a 500 - and nothing is written."""
    src_id = _source(admin_client)
    _upload(admin_client, src_id, "account,entitlement,privilege\nalice,First,high\n")
    assert _catalog_ids(admin_client) == ["ENT-00001"]

    con = sqlite3.connect(admin_client.app.state.test_db_path)
    try:
        con.execute("UPDATE id_counters SET value = 0 WHERE name = 'entitlements'")
        con.commit()
    finally:
        con.close()

    r = admin_client.post(f"/api/sources/{src_id}/upload", files={
        "file": ("access.csv", io.BytesIO(
            b"account,entitlement,privilege\nbob,Second,low\n"), "text/csv")})
    assert r.status_code == 409, r.text
    assert "ENT-00001" in r.json()["detail"] and "counter is behind" in r.json()["detail"]

    assert _catalog_ids(admin_client) == ["ENT-00001"]          # no new entitlement
    accounts = admin_client.get(f"/api/sources/{src_id}/accounts").json()
    items = accounts["items"] if isinstance(accounts, dict) else accounts
    assert [a["account_value"] for a in items] == ["alice"]      # no new account
    con = sqlite3.connect(admin_client.app.state.test_db_path)
    try:
        audits = con.execute(
            "SELECT COUNT(*) FROM audit_entries WHERE action = 'source_upload'").fetchone()[0]
        assert audits == 1                                        # only the first upload's audit row
    finally:
        con.close()
