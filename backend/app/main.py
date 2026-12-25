"""IAG application assembly."""
from __future__ import annotations
import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from app import __version__
from app.core.settings import Settings
from app.core.scim import ScimError
from app.routers import apikeys, audit, auth, campaigns, dashboard, entitlements, identities, remediation, reminders, reviews, risk, scim, sod, sources, syncs, users
from app.routers.scim import ScimJsonResponse
settings = Settings()
settings.validate_secrets()
settings.validate_smtp()
logging.basicConfig(
    stream=sys.stdout,
    level=logging.INFO,
    format=json.dumps({"ts": "%(asctime)s", "level": "%(levelname)s", "logger": "%(name)s", "msg": "%(message)s"}),
)
logger = logging.getLogger("iag")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the in-replica workers (resilience contract 4: the app is the
    only writer; no cron, no sidecar schedulers). Skipped under test:
    SessionLocal targets the production URL and tests drive run_pass with
    their own factory."""
    if settings.env == "test":
        yield
        return
    from app.core.email_worker import worker_loop
    from app.core.sync_worker import connector_worker_loop
    from app.core.remediation_worker import remediation_worker_loop
    task = asyncio.create_task(worker_loop())
    sync_task = asyncio.create_task(connector_worker_loop())
    remediation_task = asyncio.create_task(remediation_worker_loop())
    yield
    task.cancel()
    sync_task.cancel()
    remediation_task.cancel()
    for t in (task, sync_task, remediation_task):
        try:
            await t
        except asyncio.CancelledError:
            pass


app = FastAPI(title="IAG", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)


def _openapi_with_bearer() -> dict:
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi
    app.openapi_schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    schemes = app.openapi_schema.setdefault("components", {}).setdefault("securitySchemes", {})
    schemes["bearerAuth"] = {"type": "http", "scheme": "bearer",
                             "description": "API key in the form iag_{id}_{token} (read-only machine access)"}
    return app.openapi_schema


app.openapi = _openapi_with_bearer
if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
app.include_router(auth.router)
app.include_router(identities.router)
app.include_router(sources.router)
app.include_router(syncs.router)
app.include_router(entitlements.router)
app.include_router(campaigns.router)
app.include_router(reviews.router)
app.include_router(sod.router)
app.include_router(audit.router)
app.include_router(dashboard.router)
app.include_router(reminders.router)
app.include_router(remediation.router)
app.include_router(apikeys.router)
app.include_router(users.router)
app.include_router(risk.router)
app.include_router(scim.router)
app.include_router(scim.admin_router)


def _is_scim_v2(path: str) -> bool:
    """The protocol surface: the bare prefix and everything under it. The admin
    console's /api/scim/config and /api/scim/token are not under it."""
    return path == "/api/scim/v2" or path.startswith("/api/scim/v2/")


@app.exception_handler(ScimError)
async def scim_error_handler(request: Request, exc: ScimError) -> JSONResponse:
    """RFC 7644 error envelope for every SCIM-surface failure, in the SCIM media
    type. Only ScimError raised under /api/scim/v2/ is rendered as scim+json - an
    admin path that ever raised one would keep the console's application/json,
    the same rule the validation handler applies (so the media type follows the
    path, not the exception class)."""
    response_class = ScimJsonResponse if _is_scim_v2(request.url.path) else JSONResponse
    return response_class(status_code=exc.status, content=exc.envelope(), headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """SCIM paths render 422s as 400 SCIM envelopes (protocol surface);
    every other path keeps FastAPI's default response minus `input`.
    `input` is the submitted value (for a missing field, the whole body): a
    password that fails validation would come back verbatim to any client
    that logs the body. `loc`/`msg`/`type`/`ctx` keep the diagnosis.
    Returns (never raises - a raise inside a handler escapes to the 500
    middleware, it does not re-enter this app's handlers)."""
    if request.url.path.startswith("/api/scim/"):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []))
        envelope = ScimError(400, f"Invalid request body at {where}: {first.get('msg', 'validation error')}")
        response_class = ScimJsonResponse if _is_scim_v2(request.url.path) else JSONResponse
        return response_class(status_code=envelope.status, content=envelope.envelope())
    response = await request_validation_exception_handler(request, exc)
    detail = json.loads(response.body)["detail"]
    if isinstance(detail, list):
        for error in detail:
            if isinstance(error, dict):
                error.pop("input", None)
    return JSONResponse(status_code=response.status_code, content={"detail": detail},
                        background=response.background)


@app.get("/api/health", tags=["system"])
async def health():
    return {"status": "ok", "service": "iag-api", "version": __version__}
_static = Path(__file__).resolve().parent.parent / "static"
if _static.is_dir():
    app.mount("/", StaticFiles(directory=str(_static), html=True), name="spa")
