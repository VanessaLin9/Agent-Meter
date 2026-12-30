"""Host, Origin, CSRF, and browser-header boundary for the loopback API（B2-04）.

Responsibility: reject DNS-rebinding Host values, cross-site Origin, missing
or wrong anti-CSRF tokens, non-JSON writes, and oversized bodies before any
handler side effect. Non-goals: user login, LAN auth, or treating the token
as protection against same-user malware.

Inputs: ASGI HTTP scope headers, configured port, and the in-memory CSRF
token. Outputs: an allowed request, or a sanitized error envelope. Units:
body size is bytes.

Contract: `docs/contracts/http-api.md`. CORS is not used as CSRF defense.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from agent_meter.service_models import ErrorEnvelope, ServiceError, dump_error_envelope

Receive = Callable[[], Awaitable[Any]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[MutableMapping[str, Any], Receive, Send], Awaitable[None]]

CSRF_HEADER = "x-agent-meter-csrf"
# CONTRACT: PUT /settings and POST /refresh bodies are tiny JSON. 16 KiB
# matches the on-disk settings bound and rejects oversized uploads before parse.
MAX_SETTINGS_BODY_BYTES = 16 * 1024
MAX_WRITE_BODY_BYTES = MAX_SETTINGS_BODY_BYTES
PROTECTED_WRITES = frozenset({("PUT", "/settings"), ("POST", "/refresh")})
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; "
    "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)

FORBIDDEN = ServiceError(code="forbidden", message="Request was rejected")
PAYLOAD_TOO_LARGE = ServiceError(code="payload_too_large", message="Request body is too large")
UNSUPPORTED_MEDIA_TYPE = ServiceError(
    code="unsupported_media_type",
    message="PUT /settings requires application/json",
)
UNSUPPORTED_REFRESH_MEDIA_TYPE = ServiceError(
    code="unsupported_media_type",
    message="POST /refresh requires application/json",
)
INVALID_REQUEST = ServiceError(code="invalid_request", message="Request was rejected")
INTERNAL_ERROR = ServiceError(code="internal_error", message="Internal error")


def allowed_origins(port: int) -> frozenset[str]:
    return frozenset(
        {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
            f"http://[::1]:{port}",
        }
    )


def host_allowed(host_header: str | None, port: int) -> bool:
    """Accept only loopback hostnames with the configured port.

    SECURITY: DNS rebinding sends Host: attacker.example even when the TCP
    connection landed on 127.0.0.1. Missing port is treated as 80 and rejected
    unless the service is actually configured on port 80.
    """

    parsed = _parse_host(host_header)
    if parsed is None:
        return False
    hostname, host_port = parsed
    expected_port = port
    actual_port = 80 if host_port is None else host_port
    return hostname in LOOPBACK_HOSTNAMES and actual_port == expected_port


def origin_allowed(origin_header: str | None, port: int, *, required: bool) -> bool:
    if origin_header is None or origin_header == "":
        return not required
    if origin_header == "null":
        return False
    return origin_header in allowed_origins(port)


def csrf_token_matches(provided: str | None, expected: str | None) -> bool:
    if not provided or not expected:
        return False
    if len(provided) != len(expected):
        return False
    return hmac.compare_digest(provided, expected)


def json_content_type(value: str | None) -> bool:
    if value is None:
        return False
    media = value.split(";", 1)[0].strip().lower()
    return media == "application/json"


def error_body(error: ServiceError) -> bytes:
    payload = dump_error_envelope(ErrorEnvelope(error=error))
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")


def security_header_list() -> list[tuple[bytes, bytes]]:
    return [
        (b"content-security-policy", CSP.encode("ascii")),
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
        (b"cache-control", b"no-store"),
        (b"x-permitted-cross-domain-policies", b"none"),
    ]


class LoopbackSecurityMiddleware:
    """ASGI boundary. Checks Host/Origin/CSRF before the FastAPI handler."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        port: int,
        csrf_token_getter: Callable[[], str | None],
    ) -> None:
        self.app = app
        self.port = port
        self._csrf_token_getter = csrf_token_getter

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[Any]],
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = _header_map(scope)
        if not host_allowed(headers.get("host"), self.port):
            await _send_error(send, 403, FORBIDDEN)
            return
        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        origin = headers.get("origin")
        # SECURITY: POST /refresh uses the same Host/Origin/CSRF/JSON checks as
        # PUT /settings. GET never becomes a write.
        write = (method, path) in PROTECTED_WRITES
        if not origin_allowed(origin, self.port, required=write):
            await _send_error(send, 403, FORBIDDEN)
            return
        if method == "GET" and path == "/accounts":
            # SECURITY: account labels are more sensitive than usage. Reject
            # cross-site Fetch Metadata even when Origin is absent, so another
            # website cannot read GET /accounts through a simple browser load.
            site = headers.get("sec-fetch-site")
            if site is not None and site not in {"same-origin", "none"}:
                await _send_error(send, 403, FORBIDDEN)
                return
        if write:
            if not csrf_token_matches(headers.get(CSRF_HEADER), self._csrf_token_getter()):
                await _send_error(send, 403, FORBIDDEN)
                return
            if not json_content_type(headers.get("content-type")):
                media_error = (
                    UNSUPPORTED_REFRESH_MEDIA_TYPE if path == "/refresh" else UNSUPPORTED_MEDIA_TYPE
                )
                await _send_error(send, 415, media_error)
                return
            length_header = headers.get("content-length")
            if length_header is not None:
                try:
                    length = int(length_header, 10)
                except ValueError:
                    await _send_error(send, 422, INVALID_REQUEST)
                    return
                if length < 0 or length > MAX_WRITE_BODY_BYTES:
                    await _send_error(send, 413, PAYLOAD_TOO_LARGE)
                    return
            buffered = await _read_body_limited(receive, MAX_WRITE_BODY_BYTES)
            if buffered is None:
                await _send_error(send, 413, PAYLOAD_TOO_LARGE)
                return
            receive = _replay_receive(buffered)

        async def send_with_headers(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                existing = {key.lower() for key, _value in raw_headers}
                for key, value in security_header_list():
                    if key not in existing:
                        raw_headers.append((key, value))
                # SECURITY: never emit Access-Control-Allow-Origin. Same-origin
                # UI does not need CORS, and wildcard CORS is forbidden.
                raw_headers = [
                    (key, value)
                    for key, value in raw_headers
                    if key.lower() != b"access-control-allow-origin"
                ]
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _parse_host(host_header: str | None) -> tuple[str, int | None] | None:
    if host_header is None:
        return None
    value = host_header.strip().lower()
    if not value or any(char in value for char in ("/", "@", " ", "\\", "\n", "\r")):
        return None
    if value.startswith("["):
        end = value.find("]")
        if end <= 1:
            return None
        hostname = value[1:end]
        rest = value[end + 1 :]
        if rest == "":
            return hostname, None
        if not rest.startswith(":") or not rest[1:].isdigit():
            return None
        return hostname, int(rest[1:], 10)
    if value.count(":") == 1:
        hostname, port_text = value.rsplit(":", 1)
        if not hostname or not port_text.isdigit():
            return None
        return hostname, int(port_text, 10)
    if ":" in value:
        return None
    return value, None


def _header_map(scope: MutableMapping[str, Any]) -> dict[str, str]:
    mapped: dict[str, str] = {}
    for key, value in scope.get("headers", []):
        mapped[key.decode("latin-1").lower()] = value.decode("latin-1")
    return mapped


async def _read_body_limited(
    receive: Callable[[], Awaitable[Any]],
    limit: int,
) -> bytes | None:
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return bytes(body)
        if message["type"] != "http.request":
            continue
        chunk = message.get("body", b"")
        if not isinstance(chunk, (bytes, bytearray)):
            return None
        body.extend(chunk)
        if len(body) > limit:
            return None
        if not message.get("more_body", False):
            return bytes(body)


def _replay_receive(body: bytes) -> Callable[[], Awaitable[Any]]:
    sent = False

    async def wrapped() -> Any:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return wrapped


async def _send_error(
    send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    status: int,
    error: ServiceError,
) -> None:
    body = error_body(error)
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        *security_header_list(),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
