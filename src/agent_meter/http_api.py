"""Loopback FastAPI app for normalized snapshots and settings（B2-04）.

Responsibility: wire thin HTTP handlers to CollectorService, validate
outbound DTOs, serve package assets, and own the in-memory anti-CSRF token.
Non-goals: provider I/O inside handlers, LAN bind, login UI, credential
endpoints, or treating localhost as authentication.

Inputs: an injected CollectorService, listen port, and optional CSRF token
for tests. Outputs: usage v0.1, settings v1, health v1, bootstrap v1,
accounts v1, refresh v1, or the shared error envelope. Units: timestamps stay UTC Unix
seconds from the service projection. retry_after_seconds is whole seconds.

Contract: `docs/contracts/http-api.md` and `docs/contracts/desktop-service.md`.
Retry, cache, and fallback stay in CollectorService. GET handlers never
start collection. POST /refresh only asks the service to schedule work.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from agent_meter.account import dump_accounts_document, parse_accounts_document
from agent_meter.collector_service import CollectorService, ServiceNotRunningError
from agent_meter.http_config import DEFAULT_PORT
from agent_meter.http_security import (
    CSRF_HEADER,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    MAX_SETTINGS_BODY_BYTES,
    LoopbackSecurityMiddleware,
)
from agent_meter.models import UsageSnapshot, dump_usage_snapshot, parse_usage_snapshot
from agent_meter.service_models import (
    ErrorEnvelope,
    HealthDocument,
    RefreshDocument,
    ServiceError,
    dump_error_envelope,
    dump_health_document,
    dump_refresh_document,
    parse_health_document,
    parse_refresh_document,
    parse_refresh_write,
)
from agent_meter.service_policy import SNAPSHOT_UNAVAILABLE
from agent_meter.settings import (
    Settings,
    dump_settings,
    parse_settings,
    parse_settings_write,
)
from agent_meter.settings_store import (
    SettingsConfigError,
    SettingsRevisionConflict,
    SettingsSaveError,
)

PUBLIC_BOOTSTRAP_SCHEMA_ID = "https://agent-meter.local/schemas/bootstrap-v1.schema.json"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
INDEX_FILE = ASSETS_DIR / "index.html"

CONFIG_ERROR = ServiceError(code="config_error", message="Settings could not be read")
REVISION_CONFLICT = ServiceError(
    code="revision_conflict",
    message="Settings revision does not match",
)
SAVE_FAILED = ServiceError(code="save_failed", message="Settings could not be saved")

# Re-export for tests and the same-origin UI contract.
__all__ = ["CSRF_HEADER", "create_app"]


def create_app(
    *,
    service: CollectorService,
    port: int = DEFAULT_PORT,
    csrf_token: str | None = None,
    manage_lifecycle: bool = True,
) -> FastAPI:
    """Build a FastAPI app that starts and stops the injected Collector once.

    CLI startup may set manage_lifecycle=False and own start/stop itself so a
    second-instance lock failure never becomes a uvicorn traceback（B2-07）.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # SECURITY: CSRF token lives in process memory only. It is not a URL
        # parameter, log field, or persisted credential.
        app.state.csrf_token = csrf_token if csrf_token is not None else secrets.token_urlsafe(32)
        if manage_lifecycle:
            service.start()
        try:
            yield
        finally:
            if manage_lifecycle:
                service.stop()
            app.state.csrf_token = None

    app = FastAPI(
        title="Agent Meter",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        debug=False,
    )
    app.state.csrf_token = None
    app.add_middleware(
        LoopbackSecurityMiddleware,
        port=port,
        csrf_token_getter=lambda: getattr(app.state, "csrf_token", None),
    )

    @app.exception_handler(Exception)
    async def sanitized_exception_handler(_request: Request, _exc: Exception) -> JSONResponse:
        # SECURITY: never stringify the exception; it may contain secrets or paths.
        return _error_response(500, INTERNAL_ERROR)

    @app.get("/usage")
    def get_usage() -> Response:
        # CONTRACT: GET /usage reads the projection only（B2-04）.
        try:
            result = service.usage()
        except Exception:
            return _error_response(503, SNAPSHOT_UNAVAILABLE)
        if isinstance(result, ErrorEnvelope):
            return _json_response(dump_error_envelope(result), status_code=503)
        return _validated_usage(result)

    @app.get("/health")
    def get_health() -> Response:
        try:
            document = parse_health_document(dump_health_document(service.health()))
        except Exception:
            document = HealthDocument(state="degraded", error=CONFIG_ERROR)
        return _json_response(dump_health_document(document), status_code=200)

    @app.get("/settings")
    def get_settings() -> Response:
        settings = service.current_settings()
        if settings is None:
            # FALLBACK: damaged settings are config_error, not an empty list.
            return _error_response(503, CONFIG_ERROR)
        try:
            validated = parse_settings(dump_settings(settings))
        except Exception:
            return _error_response(503, CONFIG_ERROR)
        return _json_response(dump_settings(validated), status_code=200)

    @app.get("/accounts")
    def get_accounts() -> Response:
        # CONTRACT: GET /accounts never starts collection and never feeds /usage.
        # SECURITY: labels stay in service memory; this handler only dumps them.
        try:
            document = service.accounts()
            payload = dump_accounts_document(document)
            parse_accounts_document(payload)
        except Exception:
            # FALLBACK: a broken projection must not look like a successful
            # empty account list. The dashboard keeps quota cards either way.
            return _error_response(500, INTERNAL_ERROR)
        return _json_response(payload, status_code=200)

    @app.get("/bootstrap")
    def get_bootstrap() -> Response:
        token = getattr(app.state, "csrf_token", None)
        if not isinstance(token, str) or token == "":
            return _error_response(500, INTERNAL_ERROR)
        return _json_response({"csrf_token": token}, status_code=200)

    @app.put("/settings")
    async def put_settings(request: Request) -> Response:
        # SECURITY: Host/Origin/CSRF/content-type/size already ran in middleware.
        try:
            raw = await request.body()
        except Exception:
            return _error_response(422, INVALID_REQUEST)
        if len(raw) > MAX_SETTINGS_BODY_BYTES:
            return _error_response(
                413,
                ServiceError(code="payload_too_large", message="Request body is too large"),
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _error_response(422, INVALID_REQUEST)
        try:
            write = parse_settings_write(payload)
        except Exception:
            return _error_response(422, INVALID_REQUEST)
        try:
            saved = service.apply_settings(write)
        except SettingsRevisionConflict:
            return _error_response(409, REVISION_CONFLICT)
        except SettingsSaveError:
            # FALLBACK: persist failure must not look like success.
            return _error_response(503, SAVE_FAILED)
        except SettingsConfigError:
            return _error_response(503, CONFIG_ERROR)
        except ServiceNotRunningError:
            return _error_response(503, SNAPSHOT_UNAVAILABLE)
        except Exception:
            return _error_response(503, SAVE_FAILED)
        return _validated_settings(saved)

    @app.post("/refresh")
    async def post_refresh(request: Request) -> Response:
        # SECURITY: Host/Origin/CSRF/content-type/size already ran in middleware.
        # CONTRACT: this handler never talks to providers; CollectorService
        # owns single-flight, cooldown, and last-good fallback.
        try:
            raw = await request.body()
        except Exception:
            return _error_response(422, INVALID_REQUEST)
        if len(raw) > MAX_SETTINGS_BODY_BYTES:
            return _error_response(
                413,
                ServiceError(code="payload_too_large", message="Request body is too large"),
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _error_response(422, INVALID_REQUEST)
        try:
            parse_refresh_write(payload)
        except Exception:
            return _error_response(422, INVALID_REQUEST)
        try:
            document = service.request_manual_refresh()
        except SettingsConfigError:
            return _error_response(503, CONFIG_ERROR)
        except ServiceNotRunningError:
            return _error_response(503, SNAPSHOT_UNAVAILABLE)
        except Exception:
            return _error_response(503, SNAPSHOT_UNAVAILABLE)
        return _validated_refresh(document)

    @app.get("/")
    def get_index() -> Response:
        return _asset_response(INDEX_FILE, media_type="text/html; charset=utf-8")

    @app.get("/assets/{asset_path:path}")
    def get_asset(asset_path: str) -> Response:
        resolved = _safe_asset_path(asset_path)
        if resolved is None:
            return _error_response(404, INVALID_REQUEST)
        media = _media_type(resolved)
        return _asset_response(resolved, media_type=media)

    return app


def _validated_usage(snapshot: UsageSnapshot) -> Response:
    try:
        payload = dump_usage_snapshot(snapshot)
        validated = parse_usage_snapshot(payload)
        body = dump_usage_snapshot(validated)
        json.dumps(body)
    except Exception:
        # FALLBACK: never emit a half snapshot. Callers get snapshot_unavailable.
        return _error_response(503, SNAPSHOT_UNAVAILABLE)
    return _json_response(body, status_code=200)


def _validated_refresh(document: RefreshDocument) -> Response:
    try:
        payload = dump_refresh_document(parse_refresh_document(dump_refresh_document(document)))
    except Exception:
        return _error_response(503, SNAPSHOT_UNAVAILABLE)
    return _json_response(payload, status_code=200)


def _validated_settings(settings: Settings) -> Response:
    try:
        payload = dump_settings(parse_settings(dump_settings(settings)))
    except Exception:
        return _error_response(503, SAVE_FAILED)
    return _json_response(payload, status_code=200)


def _json_response(payload: dict[str, Any], *, status_code: int) -> JSONResponse:
    return JSONResponse(payload, status_code=status_code)


def _error_response(status_code: int, error: ServiceError) -> JSONResponse:
    return JSONResponse(dump_error_envelope(ErrorEnvelope(error=error)), status_code=status_code)


def _safe_asset_path(asset_path: str) -> Path | None:
    """Resolve a package asset or return None. Never follow outside assets/."""

    # SECURITY: decode first so %2e%2e cannot bypass the assets root check.
    decoded = unquote(asset_path)
    if decoded == "" or decoded.startswith("/") or "\\" in decoded:
        return None
    parts = Path(decoded).parts
    if any(part in {"..", "."} or part.startswith("/") for part in parts):
        return None
    root = ASSETS_DIR.resolve()
    candidate = (ASSETS_DIR / decoded).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_file() or candidate.name == "__init__.py":
        return None
    return candidate


def _asset_response(path: Path, *, media_type: str) -> Response:
    root = ASSETS_DIR.resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return _error_response(404, INVALID_REQUEST)
    if not resolved.is_file():
        return _error_response(404, INVALID_REQUEST)
    data = resolved.read_bytes()
    if media_type.startswith("text/html"):
        return HTMLResponse(data.decode("utf-8"), media_type=media_type)
    return Response(content=data, media_type=media_type)


def _media_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".css":
        return "text/css; charset=utf-8"
    if suffix == ".js":
        return "text/javascript; charset=utf-8"
    if suffix == ".html":
        return "text/html; charset=utf-8"
    if suffix == ".svg":
        return "image/svg+xml"
    return "application/octet-stream"
