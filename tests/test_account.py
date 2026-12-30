"""Offline account-label tests. Live login state and real emails are never used."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from jsonschema.validators import Draft202012Validator

from agent_meter.account import (
    dump_accounts_document,
    parse_accounts_document,
    parse_plaintext_email,
)
from agent_meter.account_codex import account_from_codex_result, read_codex_account
from agent_meter.account_cursor import read_cursor_account
from agent_meter.account_readers import LazyLiveAccountReaderFactory, NullAccountReaderFactory
from agent_meter.schema_resources import read_schema_text

FAKE_SECRET = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"
REPO_ROOT = Path(__file__).resolve().parents[1]
CODEX_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "providers" / "codex"
ACCOUNT_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "service" / "accounts"
FAKE_SERVER = CODEX_FIXTURES / "fake_app_server.py"


def _schema() -> Draft202012Validator:
    schema = json.loads((REPO_ROOT / "schemas" / "accounts-v1.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def test_packaged_accounts_schema_matches_repo() -> None:
    packaged = json.loads(read_schema_text("accounts-v1.schema.json"))
    repo = json.loads((REPO_ROOT / "schemas" / "accounts-v1.schema.json").read_text())
    assert packaged == repo


def test_account_fixtures_match_schema() -> None:
    validator = _schema()
    for name in ("ok.json", "empty.json"):
        payload = json.loads((ACCOUNT_FIXTURES / name).read_text(encoding="utf-8"))
        validator.validate(payload)
        dumped = dump_accounts_document(parse_accounts_document(payload))
        validator.validate(dumped)
        assert FAKE_SECRET not in json.dumps(dumped)


def test_accounts_schema_rejects_user_id() -> None:
    payload = json.loads(
        (ACCOUNT_FIXTURES / "invalid" / "unknown-user-id.json").read_text(encoding="utf-8")
    )
    try:
        _schema().validate(payload)
    except Exception:
        return
    raise AssertionError("user_id must be rejected")


def test_plaintext_email_accepts_fake_address_and_rejects_unsafe_values() -> None:
    assert parse_plaintext_email("demo-codex@example.test") == "demo-codex@example.test"
    assert parse_plaintext_email('"demo-cursor@example.test"') == "demo-cursor@example.test"
    assert parse_plaintext_email("enc:v10not-an-email") is None
    assert parse_plaintext_email("demo-codex@example.test extra@example.test") is None
    assert parse_plaintext_email(b"\x00\x01binary") is None
    assert parse_plaintext_email("not-an-email") is None
    assert parse_plaintext_email(FAKE_SECRET) is None


def test_codex_result_keeps_email_and_plan_and_drops_ids() -> None:
    payload = json.loads((CODEX_FIXTURES / "account-chatgpt.json").read_text(encoding="utf-8"))
    label = account_from_codex_result(payload)
    assert label is not None
    assert label.label == "demo-codex@example.test"
    assert label.plan == "plus"
    dumped = label.model_dump()
    assert FAKE_SECRET not in json.dumps(dumped)
    assert "chatgptAccountId" not in dumped
    assert "userId" not in dumped


def test_codex_result_maps_short_type_labels_and_omits_failures() -> None:
    assert account_from_codex_result({"account": None}) is None
    assert account_from_codex_result({"account": {"type": "chatgpt"}}) is None
    api_label = account_from_codex_result({"account": {"type": "apiKey"}})
    bedrock = account_from_codex_result({"account": {"type": "amazonBedrock"}})
    assert api_label is not None and api_label.label == "API key"
    assert bedrock is not None and bedrock.label == "Amazon Bedrock"


def test_codex_result_omits_unknown_and_non_string_account_types() -> None:
    assert account_from_codex_result({"account": {"type": "unknownVendor"}}) is None
    assert account_from_codex_result({"account": {"type": 1}}) is None
    assert account_from_codex_result({"account": {"type": None}}) is None
    assert account_from_codex_result({"account": {"type": ["chatgpt"]}}) is None
    assert (
        account_from_codex_result(
            {"account": {"type": "ChatGPT", "email": "demo-codex@example.test"}}
        )
        is None
    )


def test_codex_account_read_uses_fake_server_and_refresh_false() -> None:
    import sys

    label = read_codex_account(
        deadline_seconds=3.0,
        command=[sys.executable, str(FAKE_SERVER), "happy"],
        env={},
    )
    assert label is not None
    assert label.label == "demo-codex@example.test"
    missing = read_codex_account(
        deadline_seconds=3.0,
        command=[sys.executable, str(FAKE_SERVER), "account_null"],
        env={},
    )
    assert missing is None
    failed = read_codex_account(
        deadline_seconds=3.0,
        command=[sys.executable, str(FAKE_SERVER), "jsonrpc_error"],
        env={},
    )
    assert failed is None


def _write_cursor_db(root: Path, value: object) -> None:
    root.mkdir(parents=True, exist_ok=True)
    database = root / "state.vscdb"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
    connection.execute(
        "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
        ("cursorAuth/cachedEmail", value),
    )
    connection.commit()
    connection.close()


def test_cursor_cached_email_reads_plaintext_and_omits_encrypted(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    _write_cursor_db(plain, "demo-cursor@example.test")
    label = read_cursor_account(state_dir=plain)
    assert label is not None
    assert label.label == "demo-cursor@example.test"

    encrypted = tmp_path / "encrypted"
    _write_cursor_db(encrypted, "v10" + FAKE_SECRET)
    assert read_cursor_account(state_dir=encrypted) is None

    missing = tmp_path / "missing"
    missing.mkdir()
    assert read_cursor_account(state_dir=missing) is None


def test_account_reader_factory_returns_none_for_claude_without_live_io() -> None:
    live = LazyLiveAccountReaderFactory()
    null = NullAccountReaderFactory()
    assert live.reader_for("claude")() is None
    assert null.reader_for("codex")() is None
    assert null.reader_for("cursor")() is None
    assert null.reader_for("claude")() is None
