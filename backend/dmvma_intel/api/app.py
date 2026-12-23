"""Application factory. ``create_app`` refuses to build an app for an unsafe environment."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine
from starlette.middleware.trustedhost import TrustedHostMiddleware

from dmvma_intel.api import demo, errors, guard
from dmvma_intel.api.auth import DemoSessions, SupabaseVerifier, TokenVerifier
from dmvma_intel.api.errors import error_response
from dmvma_intel.api.routes import admin, api, public
from dmvma_intel.api.settings import ApiSettings, is_loopback
from dmvma_intel.config import REPO_ROOT, load_benchmark_config
from dmvma_intel.dbsetup import tls_arguments

PREFIX = "/api/v1"
TITLE, VERSION = "Strategic Intelligence API", "1.0.0"
MAX_BODY_BYTES = 64 * 1024
DESCRIPTION = """Read approved evidence, benchmarks and recommendations, and review drafts.

- Send `Authorization: Bearer <access token>`.
- Viewers see published items only. Reviewers and administrators also see drafts and can decide.
- `null` means "not known". It is never a zero.
- No endpoint starts research or calls a language model."""
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
log = logging.getLogger("dmvma_intel.api")
Next = Callable[[Request], Awaitable[Response]]


def create_app(settings: ApiSettings, *, root: Path = REPO_ROOT,
               verifier: TokenVerifier | None = None) -> FastAPI:
    guard.check_process(settings, os.environ, root)
    url = settings.database_url.get_secret_value()
    engine = create_engine(url, connect_args=tls_arguments(url, settings.database_ca),
                           pool_pre_ping=True,
                           pool_size=5, max_overflow=5, pool_timeout=10, hide_parameters=True)
    guard.check_database(settings, engine)
    is_demo = settings.mode == "demo"
    app = FastAPI(title=TITLE, version=VERSION, description=DESCRIPTION,
                  openapi_url=f"{PREFIX}/openapi.json", redoc_url=None,
                  # The docs page loads scripts from a CDN, so internal mode does not serve it.
                  docs_url=f"{PREFIX}/docs" if is_demo else None)
    app.state.settings, app.state.engine = settings, engine
    app.state.config = load_benchmark_config()
    if is_demo:
        app.state.verifier = DemoSessions()  # never replaceable, never configurable
    else:
        app.state.verifier = verifier or SupabaseVerifier(
            settings.auth_jwks_url or "", settings.auth_issuer or "", settings.auth_audience)
    errors.install(app)
    mount(app, demo_routes=is_demo, admin_routes=not is_demo)
    _middleware(app, settings)
    return app


def mount(app: FastAPI, *, demo_routes: bool, admin_routes: bool) -> None:
    app.include_router(public, prefix=PREFIX)
    app.include_router(api, prefix=PREFIX)
    if admin_routes:
        app.include_router(admin, prefix=PREFIX)
    if demo_routes:
        app.include_router(demo.router, prefix=PREFIX)


def schema_json() -> str:
    """OpenAPI description of every route. Needs no database and no settings."""
    app = FastAPI(title=TITLE, version=VERSION, description=DESCRIPTION)
    mount(app, demo_routes=True, admin_routes=True)
    return json.dumps(app.openapi(), indent=1, sort_keys=True) + "\n"


def _middleware(app: FastAPI, settings: ApiSettings) -> None:
    limiter = demo.RateLimiter(settings.demo_requests_per_minute)
    everyone = demo.RateLimiter(settings.demo_requests_per_minute * 20)

    def refusal(request: Request) -> Response | None:
        client = request.client.host if request.client else ""
        if settings.mode == "internal" and not is_loopback(client):
            # Holds even if someone starts the server on a public interface by mistake.
            return error_response(request, 403, "local_only", "Available on this computer only")
        # Behind a host's proxy every visitor has the proxy's address. The forwarded one can be
        # faked, so there is also a ceiling for all visitors together.
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()[:64]
        if settings.mode == "demo" and not (limiter.allow(forwarded or client)
                                            and everyone.allow("*")):
            return error_response(request, 429, "too_many_requests", "Please slow down",
                                  headers={"Retry-After": "60"})
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if "transfer-encoding" in request.headers:
                return error_response(request, 411, "length_required", "Content-Length required")
            length = request.headers.get("content-length", "0")
            if not length.isdigit() or int(length) > MAX_BODY_BYTES:
                return error_response(request, 413, "too_large", "The request is too large")
        return None

    @app.middleware("http")
    async def handle(request: Request, call_next: Next) -> Response:
        request.state.request_id = uuid.uuid4().hex
        started = time.perf_counter()
        response = refusal(request)
        if response is None:
            try:
                response = await call_next(request)
            except Exception as exc:  # noqa: BLE001 - last resort: log the type, reveal nothing
                log.error("unhandled error", extra={"data": {
                    "type": type(exc).__name__, "request_id": request.state.request_id}})
                response = error_response(request, 500, "internal_error", "Something went wrong")
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        response.headers["X-Request-ID"] = request.state.request_id
        route = request.scope.get("route")
        # The route template, never the raw URL: search terms do not belong in logs.
        log.info("request", extra={"data": {
            "method": request.method, "route": getattr(route, "path", "unmatched"),
            "status": response.status_code, "ms": round((time.perf_counter() - started) * 1000),
            "user_id": getattr(request.state, "user_id", None),
            "request_id": request.state.request_id}})
        return response

    # Added last = runs first: unknown Host headers (DNS rebinding) never reach a route.
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins,
                           allow_methods=["GET", "POST", "PUT", "DELETE"],
                           allow_headers=["Authorization", "Content-Type"],
                           expose_headers=["X-Request-ID"], max_age=600)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
