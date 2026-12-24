"""SCIM writes that lose a uniqueness race answer 409, never 500.

`_assert_unique` runs before the write; a concurrent request can commit the
same username between that check and the flush, and the unique constraint
then fires at flush or commit time. The pre-check cannot see it; the
constraint must surface as the protocol's 409 envelope.
"""
from __future__ import annotations

from app.models.identity import Identity
from app.routers import scim
from tests.test_scim_api import AUTH, ERROR_URN, _audit_feed_stats, _direct_session, _set_scim


async def _commit_identity_now(client, **columns):
    """Commit the rival from inside the running loop (the request's own loop)."""
    async for s in _direct_session(client):
        s.add(Identity(**columns))
        await s.commit()


def _rival_commits_after_the_pre_check(client, monkeypatch, **columns):
    """The race, deterministically: the first uniqueness check runs against a table
    without the rival; the rival commits right after it; the flush then meets it."""
    real_check = scim._assert_unique
    calls = 0

    async def _check_then_lose(db, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            await real_check(db, **kwargs)  # passes: nothing is there yet
            await _commit_identity_now(client, **columns)
            return
        await real_check(db, **kwargs)  # the re-check after the rollback sees the rival

    monkeypatch.setattr(scim, "_assert_unique", _check_then_lose)


def _user(user_name, external_id, **extra):
    return {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
            "userName": user_name, "externalId": external_id, **extra}


def test_a_username_committed_after_the_pre_check_is_a_409(admin_client, monkeypatch):
    _set_scim(admin_client)
    _rival_commits_after_the_pre_check(
        admin_client, monkeypatch, employee_id="E-RACE-1", source="scim", username="race.winner")
    before = _audit_feed_stats(admin_client)

    r = admin_client.post("/api/scim/v2/Users", headers=AUTH, json=_user("race.winner", "E-RACE-2"))

    assert r.status_code == 409, r.text
    body = r.json()
    assert body["schemas"] == [ERROR_URN]
    assert body["status"] == "409"
    assert body["detail"] == "userName already exists"
    # The loser wrote nothing: no identity, no audit row for a user that does not exist.
    assert _audit_feed_stats(admin_client) == before


def test_an_email_committed_after_the_pre_check_names_email(client, monkeypatch):
    _set_scim(client)
    _rival_commits_after_the_pre_check(
        client, monkeypatch, employee_id="E-RACE-3", source="scim", username="other", email="taken@x.io")

    r = client.post("/api/scim/v2/Users", headers=AUTH,
                    json=_user("fresh.user", "E-RACE-4", emails=[{"value": "taken@x.io", "primary": True}]))

    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "email already exists"


def test_an_external_id_committed_after_the_pre_check_names_external_id(client, monkeypatch):
    # Two IdPs pushing the same join key: employee_id is unique and the pre-check
    # names it as externalId - the re-check after the rollback must do the same.
    _set_scim(client)
    _rival_commits_after_the_pre_check(
        client, monkeypatch, employee_id="E-RACE-5", source="scim", username="five")

    r = client.post("/api/scim/v2/Users", headers=AUTH, json=_user("six", "E-RACE-5"))

    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "externalId already exists"


def test_a_replace_that_loses_the_race_at_commit_is_a_409(admin_client, monkeypatch):
    # PUT changes an existing row: the constraint fires at commit, after the audit
    # row was added - the rollback must discard that row too.
    _set_scim(admin_client)
    created = admin_client.post("/api/scim/v2/Users", headers=AUTH, json=_user("original", "E-RACE-6"))
    assert created.status_code == 201, created.text
    scim_id = created.json()["id"]
    _rival_commits_after_the_pre_check(
        admin_client, monkeypatch, employee_id="E-RACE-7", source="scim", username="taken.name")
    before = _audit_feed_stats(admin_client)

    r = admin_client.put(f"/api/scim/v2/Users/{scim_id}", headers=AUTH, json=_user("taken.name", "E-RACE-6"))

    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "userName already exists"
    assert _audit_feed_stats(admin_client) == before
    # The original row is untouched by the lost update.
    assert admin_client.get(f"/api/scim/v2/Users/{scim_id}", headers=AUTH).json()["userName"] == "original"


def test_the_next_request_after_a_lost_race_works(client, monkeypatch):
    # The losing request's session is rolled back; the surface must keep serving.
    _set_scim(client)
    _rival_commits_after_the_pre_check(
        client, monkeypatch, employee_id="E-RACE-8", source="scim", username="seven")
    loser = client.post("/api/scim/v2/Users", headers=AUTH, json=_user("seven", "E-RACE-9"))
    assert loser.status_code == 409, loser.text

    winner = client.post("/api/scim/v2/Users", headers=AUTH, json=_user("eight", "E-RACE-10"))
    assert winner.status_code == 201, winner.text
    assert winner.json()["userName"] == "eight"
