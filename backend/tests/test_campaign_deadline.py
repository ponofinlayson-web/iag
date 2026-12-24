"""Campaign deadline: aware and naive input are both accepted and stored as UTC-naive.

Found by the documentation fixture (TASKS #16): `POST /api/campaigns` with a timezone-aware
deadline answered 500 on PostgreSQL (`can't subtract offset-naive and offset-aware datetimes`),
because the column is TIMESTAMP WITHOUT TIME ZONE and the value was passed through as sent.
"""
import sqlite3
from datetime import datetime, timedelta, timezone

from app.main import app


def _stored_deadline(campaign_id):
    """The raw column value of the test DB (SQLite stores TIMESTAMP as text)."""
    with sqlite3.connect(app.state.test_db_path) as db:
        return db.execute("SELECT deadline FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()[0]


def test_create_accepts_utc_zulu_deadline(admin_client):
    r = admin_client.post("/api/campaigns", json={"name": "Q2", "deadline": "2027-03-31T00:00:00Z"})
    assert r.status_code == 200, r.text
    assert _stored_deadline(r.json()["id"]) == "2027-03-31 00:00:00.000000"


def test_create_converts_an_offset_to_utc(admin_client):
    r = admin_client.post("/api/campaigns", json={"name": "Q3", "deadline": "2027-03-31T02:30:00+02:30"})
    assert r.status_code == 200, r.text
    assert _stored_deadline(r.json()["id"]) == "2027-03-31 00:00:00.000000"


def test_create_keeps_a_naive_deadline_as_sent(admin_client):
    r = admin_client.post("/api/campaigns", json={"name": "Q4", "deadline": "2027-03-31T12:00:00"})
    assert r.status_code == 200, r.text
    assert _stored_deadline(r.json()["id"]) == "2027-03-31 12:00:00.000000"


def test_read_back_is_naive_iso(admin_client):
    cid = admin_client.post("/api/campaigns", json={"name": "RB", "deadline": "2027-03-31T00:00:00Z"}).json()["id"]
    assert admin_client.get(f"/api/campaigns/{cid}").json()["deadline"] == "2027-03-31T00:00:00"


def test_update_converts_an_aware_deadline(admin_client):
    cid = admin_client.post("/api/campaigns", json={"name": "U1"}).json()["id"]
    r = admin_client.put(f"/api/campaigns/{cid}", json={"name": "U1", "deadline": "2027-03-31T05:00:00+05:00"})
    assert r.status_code == 200, r.text
    assert _stored_deadline(cid) == "2027-03-31 00:00:00.000000"


def test_update_accepts_a_naive_deadline(admin_client):
    cid = admin_client.post("/api/campaigns", json={"name": "U2", "deadline": "2027-01-01T00:00:00Z"}).json()["id"]
    r = admin_client.put(f"/api/campaigns/{cid}", json={"name": "U2", "deadline": "2027-02-01T00:00:00"})
    assert r.status_code == 200, r.text
    assert _stored_deadline(cid) == "2027-02-01 00:00:00.000000"


def test_update_can_clear_the_deadline(admin_client):
    cid = admin_client.post("/api/campaigns", json={"name": "U3", "deadline": "2027-01-01T00:00:00Z"}).json()["id"]
    r = admin_client.put(f"/api/campaigns/{cid}", json={"name": "U3", "deadline": None})
    assert r.status_code == 200, r.text
    assert _stored_deadline(cid) is None


def test_garbage_deadline_is_422(admin_client):
    r = admin_client.post("/api/campaigns", json={"name": "G", "deadline": "not a date"})
    assert r.status_code == 422, r.text


def test_utc_naive_helper():
    from app.routers.campaigns import _utc_naive
    aware = datetime(2027, 3, 31, 2, 30, tzinfo=timezone(timedelta(hours=2, minutes=30)))
    assert _utc_naive(aware) == datetime(2027, 3, 31)
    assert _utc_naive(None) is None
    naive = datetime(2027, 3, 31, 12)
    assert _utc_naive(naive) is naive
