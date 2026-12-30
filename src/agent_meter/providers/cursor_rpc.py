"""Cursor unofficial Connect RPC transport（PR #6）。

Responsibility: read Cursor's existing local session and POST
`GetCurrentPeriodUsage`. Non-goals: quota mapping, token refresh, cache, and
changing Cursor settings or login state.

Inputs: a state directory, an optional client version, and a monotonic
deadline. The access token, machine ids, and checksum exist only while the
request is built and sent. Outputs: response status plus body bytes, or a
typed collection failure. Failure messages never include those values.

Contract: `docs/providers/cursor.md` and `docs/contracts/provider-adapter.md`.
Retry and last-good fallback belong to the orchestrator.
"""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Protocol, cast
from urllib.parse import quote

from agent_meter.cache import ProviderCollectionFailure
from agent_meter.models import ErrorCategory

CURSOR_PROVIDER_ID = "cursor"
CURSOR_SOURCE = "cursor_dashboard_connect_rpc"
DEFAULT_DEADLINE_SECONDS = 10.0
_MAX_RESPONSE_BYTES = 1_048_576
_READ_CHUNK_BYTES = 8_192
_PERIOD_USAGE_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
_TOKEN_KEY = "cursorAuth/accessToken"
_MACHINE_ID_KEY = "telemetry.machineId"
_MAC_MACHINE_ID_KEY = "telemetry.macMachineId"
# SECURITY: detect encrypted Cursor login by this documented prefix only.
# Do not inspect, log, or measure any other part of the stored value.
_ENCRYPTED_LOGIN_PREFIX = "cursor-safe-storage"

_FAILURE_MESSAGES = {
    "missing_local_state": "Cursor local state is not available",
    "unreadable_local_state": "Cursor local state could not be read",
    "missing_login": "Cursor login state is not available",
    "unusable_login": "Cursor login state cannot be used",
    "missing_client_version": "Cursor client version is not available",
    "deadline_exceeded": "Cursor period-usage request exceeded the deadline",
    "connection_failed": "Cursor period-usage request could not connect",
    "token_rejected": "Cursor rejected the local login state",
    "upstream_http_error": "Cursor period-usage request was not successful",
    "response_too_large": "Cursor period-usage response exceeds the size limit",
    "malformed_json": "Cursor period-usage response is not valid JSON",
    "unsendable_headers": "Cursor request headers cannot be sent",
}

_RETRYABLE = {
    "deadline_exceeded": True,
    "connection_failed": True,
}


class CursorTransport(Protocol):
    """Send one prepared request. Implementations must not log the request."""

    def __call__(
        self, request: PreparedRequest, *, deadline_seconds: float
    ) -> TransportResponse | ProviderCollectionFailure: ...


@dataclass(frozen=True)
class TransportResponse:
    status: int
    body: bytes


@dataclass(frozen=True)
class PreparedRequest:
    """Connect RPC request. Repr stays redacted because headers hold the token."""

    url: str
    body: bytes
    headers: tuple[tuple[str, str], ...]

    def __repr__(self) -> str:
        return "PreparedRequest(redacted)"


@dataclass(frozen=True)
class _SessionMaterial:
    """Values needed to build one request. Repr stays redacted."""

    token: str
    machine_id: str
    mac_machine_id: str
    client_version: str

    def __repr__(self) -> str:
        return "_SessionMaterial(redacted)"


def default_state_dir() -> Path:
    """macOS Cursor globalStorage. Live calls only; tests inject a directory."""

    return Path.home() / "Library/Application Support/Cursor/User/globalStorage"


def default_version_path() -> Path:
    return Path("/Applications/Cursor.app/Contents/Resources/app/package.json")


def load_session(
    *,
    state_dir: Path | None = None,
    version_path: Path | None = None,
    client_version: str | None = None,
) -> _SessionMaterial | ProviderCollectionFailure:
    """Read login material. This function does not write Cursor files."""

    root = default_state_dir() if state_dir is None else state_dir
    token = _read_token(root / "state.vscdb")
    if isinstance(token, ProviderCollectionFailure):
        return token
    machine_ids = _read_machine_ids(root / "storage.json")
    if isinstance(machine_ids, ProviderCollectionFailure):
        return machine_ids
    machine_id, mac_machine_id = machine_ids
    version = client_version
    if version is None:
        resolved_version = _read_client_version(
            default_version_path() if version_path is None else version_path
        )
        if isinstance(resolved_version, ProviderCollectionFailure):
            return resolved_version
        version = resolved_version
    elif not _usable_header_value(version, max_length=40):
        return _failure("missing_client_version", "not_installed")
    return _SessionMaterial(
        token=token,
        machine_id=machine_id,
        mac_machine_id=mac_machine_id,
        client_version=version,
    )


def build_request(material: _SessionMaterial) -> PreparedRequest:
    """SECURITY: this is the only builder that may receive the access token."""

    # PROVIDER: feasibility record uses this unofficial checksum shape.
    # Keep it here so a header change does not spread into the parser（PR #6）。
    checksum = f"00000000{material.machine_id}/{material.mac_machine_id}"
    headers = (
        ("Content-Type", "application/json"),
        ("Connect-Protocol-Version", "1"),
        ("Authorization", f"Bearer {material.token}"),
        ("x-cursor-client-type", "ide"),
        ("x-cursor-client-version", material.client_version),
        ("x-cursor-checksum", checksum),
    )
    return PreparedRequest(url=_PERIOD_USAGE_URL, body=b"{}", headers=headers)


def urllib_transport(
    request: PreparedRequest, *, deadline_seconds: float
) -> TransportResponse | ProviderCollectionFailure:
    """POST with a bounded deadline. Redirects are not followed."""

    if deadline_seconds <= 0:
        return _failure("deadline_exceeded", "timeout")
    deadline = time.monotonic() + deadline_seconds
    opener = urllib.request.build_opener(_RejectRedirects())
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _failure("deadline_exceeded", "timeout")
    try:
        outgoing = urllib.request.Request(
            request.url,
            data=request.body,
            headers=dict(request.headers),
            method="POST",
        )
        with opener.open(outgoing, timeout=remaining) as response:
            status = int(response.status)
            body = _read_response_body(response, deadline=deadline)
    except UnicodeEncodeError:
        # SECURITY: http.client 用 latin-1 編碼 header。無法編碼的字元不得
        # 以 traceback 離開 adapter（PR #6）。
        return _failure("unsendable_headers", "internal")
    except TimeoutError:
        return _failure("deadline_exceeded", "timeout")
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        mapped = map_http_status(status)
        if mapped is not None:
            return mapped
        return _failure("upstream_http_error", "upstream")
    except urllib.error.URLError as exc:
        # urllib wraps socket timeouts as URLError. HTTPError is a URLError
        # subclass and is handled above, so this branch is connect/read timeout
        # or a real network failure（PR #6）。
        if isinstance(exc.reason, TimeoutError):
            return _failure("deadline_exceeded", "timeout")
        return _failure("connection_failed", "network")
    except OSError:
        return _failure("connection_failed", "network")
    if isinstance(body, ProviderCollectionFailure):
        return body
    mapped = map_http_status(status)
    if mapped is not None:
        return mapped
    return TransportResponse(status=status, body=body)


def _read_response_body(response: object, *, deadline: float) -> bytes | ProviderCollectionFailure:
    """Read the body in chunks so a slow-drip peer cannot outrun the deadline."""

    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _failure("deadline_exceeded", "timeout")
        _set_response_timeout(response, remaining)
        try:
            readable = cast(_Readable, response)
            # CONTRACT: HTTPResponse.read(size) 會在內部多次 socket read。
            # 必須用 read1，才能在每個 available chunk 之間重算剩餘期限（PR #6）。
            piece = readable.read1(min(_READ_CHUNK_BYTES, _MAX_RESPONSE_BYTES + 1 - total))
        except TimeoutError:
            return _failure("deadline_exceeded", "timeout")
        except OSError:
            return _failure("connection_failed", "network")
        # CONTRACT: socket inactivity timeout 不夠。chunk 回來後仍要用
        # monotonic clock 卡死整體 deadline（PR #6）。
        if time.monotonic() >= deadline:
            return _failure("deadline_exceeded", "timeout")
        if not piece:
            break
        if not isinstance(piece, bytes):
            return _failure("malformed_json", "malformed_response")
        chunks.append(piece)
        total += len(piece)
        if total > _MAX_RESPONSE_BYTES:
            return _failure("response_too_large", "malformed_response")
    return b"".join(chunks)


class _Readable(Protocol):
    def read1(self, size: int = -1) -> bytes: ...


def _set_response_timeout(response: object, timeout: float) -> None:
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    setter = getattr(sock, "settimeout", None)
    if callable(setter):
        setter(timeout)


def map_http_status(status: int) -> ProviderCollectionFailure | None:
    """Map a non-200 HTTP status. 200 returns None so the body can be parsed.

    401 is `auth_expired`. Production urllib and injected transports both use
    this function so a 4xx response cannot be marked retryable by only one path.
    """

    if status == 200:
        return None
    if status == 401:
        return _failure("token_rejected", "auth_expired")
    # PROVIDER: 只有 5xx 值得 retry。403 這類 4xx 重送不會變成功（PR #6）。
    return ProviderCollectionFailure(
        provider_id=CURSOR_PROVIDER_ID,
        source=CURSOR_SOURCE,
        category="upstream",
        message=_FAILURE_MESSAGES["upstream_http_error"],
        retryable=status >= 500,
        code="upstream_http_error",
    )


def decode_period_usage_body(
    body: bytes,
) -> object | ProviderCollectionFailure:
    """Decode a response body without copying it into the failure message."""

    if len(body) > _MAX_RESPONSE_BYTES:
        return _failure("response_too_large", "malformed_response")
    try:
        text = body.decode("utf-8")
    except UnicodeError:
        return _failure("malformed_json", "malformed_response")
    payload = _decode_json_text(text)
    if payload is None:
        return _failure("malformed_json", "malformed_response")
    return payload


def _decode_json_text(text: str) -> object | None:
    """Parse one JSON value. Invalid, nonstandard, or unsafe input returns None."""

    stripped = text.strip()
    if not stripped:
        return None
    decoder = json.JSONDecoder(parse_constant=_reject_nonstandard_constant)
    try:
        parsed, end = decoder.raw_decode(stripped)
    except (json.JSONDecodeError, ValueError, RecursionError):
        # CONTRACT: 超大整數是 ValueError，過深巢狀是 RecursionError。
        # NaN／Infinity 不是 RFC 8259，不能進 success（PR #6）。
        return None
    if stripped[end:].strip():
        return None
    value: object = parsed
    return value


def _reject_nonstandard_constant(_literal: str) -> NoReturn:
    raise ValueError("non-standard JSON constant")


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Drop redirects so the Authorization header is not sent to another host."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> None:
        return None


def _read_token(db_path: Path) -> str | ProviderCollectionFailure:
    if not db_path.is_file():
        return _failure("missing_local_state", "not_installed")
    row = _fetch_login_row(db_path)
    if isinstance(row, ProviderCollectionFailure):
        return row
    return _decode_token(row)


def _fetch_login_row(db_path: Path) -> object | ProviderCollectionFailure:
    quoted = quote(db_path.resolve().as_posix(), safe="/:")
    uri = f"file:{quoted}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return _failure("unreadable_local_state", "not_installed")
    try:
        fetched = connection.execute(
            "SELECT value FROM ItemTable WHERE key = ?",
            (_TOKEN_KEY,),
        ).fetchone()
    except sqlite3.Error:
        return _failure("unreadable_local_state", "not_installed")
    finally:
        connection.close()
    if fetched is None:
        return _failure("missing_login", "not_authenticated")
    value: object = fetched[0]
    return value


def _read_machine_ids(storage_path: Path) -> tuple[str, str] | ProviderCollectionFailure:
    if not storage_path.is_file():
        return _failure("missing_local_state", "not_installed")
    try:
        text = storage_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return _failure("unreadable_local_state", "not_installed")
    payload = _decode_json_text(text)
    if not isinstance(payload, dict):
        return _failure("unreadable_local_state", "not_installed")
    machine_id = _header_value(payload, _MACHINE_ID_KEY)
    mac_machine_id = _header_value(payload, _MAC_MACHINE_ID_KEY)
    if machine_id is None or mac_machine_id is None:
        return _failure("missing_local_state", "not_installed")
    return machine_id, mac_machine_id


def _read_client_version(path: Path) -> str | ProviderCollectionFailure:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return _failure("missing_client_version", "not_installed")
    payload = _decode_json_text(text)
    if not isinstance(payload, dict):
        return _failure("missing_client_version", "not_installed")
    version = payload.get("version")
    if not isinstance(version, str) or not _usable_header_value(version, max_length=40):
        return _failure("missing_client_version", "not_installed")
    return version


def _header_value(payload: Mapping[str, object], key: str) -> str | None:
    value = payload.get(key)
    if not isinstance(value, str) or not _usable_header_value(value, max_length=256):
        return None
    return value


def _decode_token(value: object) -> str | ProviderCollectionFailure:
    """Turn stored Cursor login into a sendable header token.

    Blank login is `not_authenticated`. Encrypted, undecodable, or non-header
    values are `login_unusable`. The token itself is never logged.
    """

    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        try:
            text = value.decode("utf-8")
        except UnicodeError:
            # FALLBACK: stored login exists but cannot be decoded. Do not
            # treat this as a missing login or as an expired session.
            return _failure("unusable_login", "login_unusable")
    elif isinstance(value, str):
        text = value
    else:
        return _failure("unusable_login", "login_unusable")

    text = text.strip()
    if text.startswith('"'):
        decoded = _decode_json_text(text)
        if not isinstance(decoded, str):
            return _failure("unusable_login", "login_unusable")
        text = decoded.strip()
    if not text:
        return _failure("missing_login", "not_authenticated")
    # SECURITY: prefix check only. Encrypted blobs must never be placed in
    # Authorization or sent upstream（desktop improvement 1）.
    if text.startswith(_ENCRYPTED_LOGIN_PREFIX):
        return _failure("unusable_login", "login_unusable")
    if not _usable_header_value(text, max_length=8192):
        return _failure("unusable_login", "login_unusable")
    return text


def _usable_header_value(value: str, *, max_length: int) -> bool:
    if not 1 <= len(value) <= max_length:
        return False
    if "\r" in value or "\n" in value:
        return False
    try:
        # PROVIDER: http.client putheader 用 latin-1。CJK 等無法編碼的字元
        # 必須在送 request 前拒絕，不能讓 UnicodeEncodeError 逃出（PR #6）。
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def _failure(code: str, category: ErrorCategory) -> ProviderCollectionFailure:
    return ProviderCollectionFailure(
        provider_id=CURSOR_PROVIDER_ID,
        source=CURSOR_SOURCE,
        category=category,
        message=_FAILURE_MESSAGES[code],
        retryable=_RETRYABLE.get(code, False),
        code=code,
    )
