"""The version has one source in the code, and the packaging file cannot drift from it.

`app/__version__` is read by the FastAPI app, `/api/health` and the OpenAPI
document. `pyproject.toml` states it again for packaging and release tooling
(there is no `iag` distribution to read it from: no build backend, and the
image syncs with --no-install-project). A release edits both; this file is what
makes a half-done release red.
"""
import tomllib
from pathlib import Path

from app import __version__
from app.main import app

_PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def test_health_and_openapi_read_the_same_version(client):
    body = client.get("/api/health").json()
    assert body["version"] == __version__
    assert app.version == __version__
    assert client.get("/api/openapi.json").json()["info"]["version"] == __version__


def test_pyproject_states_the_same_version():
    stated = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert stated == __version__
