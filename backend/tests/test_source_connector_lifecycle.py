"""Connector lifecycle: clearing config, and retyping a connected source.

Regression for a blocker introduced with PUT /api/sources/{id}: the retype
guard tested `if s.connector_config:`, but put_connector stores
`json.dumps(config)` -- so blanking every key leaves the string "{}", which is
TRUTHY. The guard could therefore never be satisfied, and its 409 message
("clear the connector config before changing source_type") instructed an
action that did not exist: nothing else cleared the config.
"""
import json


class _StubAdapter:
    """Bypass live probing: PUT normally runs adapter.validate() for real."""

    # validate() is a plain def on the real adapters (run via asyncio.to_thread
    # with a timeout); an async stub here would hand to_thread a coroutine that
    # is never awaited, and validation would pass vacuously.
    def validate(self, config, secret):
        return None

    async def fetch(self, config, secret):
        return [], []


def _patch_adapter(monkeypatch):
    monkeypatch.setattr("app.routers.sources.get_adapter", lambda _t: _StubAdapter())


def _csv_source(client, name="Retype Me"):
    return client.post("/api/sources", json={"name": name, "source_type": "csv"}).json()["id"]


def _connect(client, monkeypatch, source_id):
    _patch_adapter(monkeypatch)
    r = client.put(f"/api/sources/{source_id}/connector", json={
        "config": {"url": "ldap://example.invalid", "base_dn": "dc=example,dc=com"},
        "secret": "pw", "sync_interval_minutes": 60,
    })
    assert r.status_code == 200, r.text
    return r.json()


def test_retype_blocked_while_connector_configured(admin_client, monkeypatch):
    sid = _csv_source(admin_client)
    admin_client.put(f"/api/sources/{sid}", json={"source_type": "ldap"})
    _connect(admin_client, monkeypatch, sid)

    r = admin_client.put(f"/api/sources/{sid}", json={"source_type": "csv"})

    assert r.status_code == 409, r.text
    assert "Clear the connector config" in r.json()["detail"]


def test_delete_connector_makes_retype_possible(admin_client, monkeypatch):
    """The 409's instruction must be actionable, not a dead end."""
    sid = _csv_source(admin_client)
    admin_client.put(f"/api/sources/{sid}", json={"source_type": "ldap"})
    _connect(admin_client, monkeypatch, sid)
    assert admin_client.put(f"/api/sources/{sid}", json={"source_type": "csv"}).status_code == 409

    d = admin_client.delete(f"/api/sources/{sid}/connector")

    assert d.status_code == 200, d.text
    assert d.json()["cleared"] is True
    r = admin_client.put(f"/api/sources/{sid}", json={"source_type": "csv"})
    assert r.status_code == 200, r.text


def test_cleared_connector_reports_not_configured(admin_client, monkeypatch):
    """`configured` must reflect parsed emptiness, not string truthiness."""
    sid = _csv_source(admin_client)
    admin_client.put(f"/api/sources/{sid}", json={"source_type": "ldap"})
    _connect(admin_client, monkeypatch, sid)
    assert admin_client.get(f"/api/sources/{sid}").json()["connector"]["configured"] is True

    admin_client.delete(f"/api/sources/{sid}/connector")

    block = admin_client.get(f"/api/sources/{sid}").json()["connector"]
    assert block["configured"] is False
    assert block["config"] == {}
    assert block["interval_minutes"] is None
    assert block["next_sync_at"] is None


def test_empty_config_blob_is_not_configured(admin_client, worker_session):
    """Defence in depth: a stored '{}' must read as cleared even if some path
    writes it directly (put_connector's blank-filtering can produce it)."""
    sid = _csv_source(admin_client)
    admin_client.put(f"/api/sources/{sid}", json={"source_type": "ldap"})

    import asyncio  # noqa: PLC0415

    from app.models.source import DataSource  # noqa: PLC0415

    async def _poke():
        # worker_session targets THIS test's SQLite file (SessionLocal would
        # point at the app's configured DB, which has no tables here).
        async with worker_session() as maker:
            async with maker() as s:
                row = await s.get(DataSource, sid)
                row.connector_config = json.dumps({})
                await s.commit()

    asyncio.run(_poke())

    assert admin_client.get(f"/api/sources/{sid}").json()["connector"]["configured"] is False


def test_delete_connector_on_plain_csv_source_is_400(admin_client):
    sid = _csv_source(admin_client, "No Connector")

    r = admin_client.delete(f"/api/sources/{sid}/connector")

    assert r.status_code == 400, r.text


def test_delete_connector_is_audited(admin_client, monkeypatch):
    sid = _csv_source(admin_client)
    admin_client.put(f"/api/sources/{sid}", json={"source_type": "ldap"})
    _connect(admin_client, monkeypatch, sid)

    admin_client.delete(f"/api/sources/{sid}/connector")

    audit = admin_client.get("/api/audit", params={"page_size": 200}).json()
    assert any(e["action"] == "source_connector_cleared" for e in audit["items"])
