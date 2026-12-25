"""The one place the code's version lives.

Read by `main.py` (the FastAPI `version`, `/api/health`, and so the OpenAPI
document). `importlib.metadata` is not an option here: the project has no build
backend and the image syncs with `--no-install-project`, so there is no `iag`
distribution to ask - in the image, in CI or in a dev venv. `pyproject.toml`
still states the version for packaging and release tooling; a test pins the two
equal, so a release bumps two files and cannot let them drift.
"""

__version__ = "0.4.0"
