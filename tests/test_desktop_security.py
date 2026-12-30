"""Desktop security checks for fake secrets, bind, CSRF, and mailbox（B2-07）."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from agent_meter.claude_mailbox import ClaudeMailboxStore
from agent_meter.http_api import CSRF_HEADER
from e2e_harness import FAKE_SECRET, default_success_factory, running_harness, wait_until

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_fake_secret_never_appears_in_http_log_cache_or_assets(tmp_path: Path) -> None:
    factory = default_success_factory()
    factory.set_result("cursor", RuntimeError(FAKE_SECRET))
    with running_harness(tmp_path, factory) as harness:
        assert harness.put_settings(0, ["codex", "cursor"]).status_code == 200
        wait_until(lambda: harness.get("/usage").status_code == 200)
        blobs = [
            harness.get("/usage").text,
            harness.get("/health").text,
            harness.get("/settings").text,
            harness.get("/bootstrap").text,
            harness.get("/accounts").text,
            harness.get("/").text,
            harness.get("/assets/app.js").text,
            harness.get("/assets/dashboard/api.js").text,
            harness.stderr_text(),
        ]
        if harness.paths.snapshot_cache_file.exists():
            blobs.append(harness.paths.snapshot_cache_file.read_text(encoding="utf-8"))
        if harness.paths.settings_file.exists():
            blobs.append(harness.paths.settings_file.read_text(encoding="utf-8"))
        for blob in blobs:
            assert FAKE_SECRET not in blob
            assert "Traceback" not in blob


def test_cross_site_put_is_rejected(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        token = harness.bootstrap_token()
        response = harness.client.put(
            "/settings",
            headers={
                "Host": harness.host,
                "Origin": "https://evil.example",
                "Content-Type": "application/json",
                CSRF_HEADER: token,
            },
            content=json.dumps({"expected_revision": 0, "enabled_providers": ["codex"]}),
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
        settings = harness.get("/settings")
        assert settings.json()["enabled_providers"] == []
        assert factory.collect_calls == []


def test_mailbox_rejects_raw_or_secret_fields(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        assert harness.put_settings(0, ["claude"]).status_code == 200
        store = ClaudeMailboxStore(harness.paths)
        descriptor = store.load_descriptor()
        assert descriptor is not None
        event_path = harness.paths.mailbox_event_file
        event_path.parent.mkdir(mode=0o700, exist_ok=True)
        payload = {
            "event_version": 1,
            "event_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "event_order": 1,
            "service_generation": descriptor.service_generation,
            "provider_generation": descriptor.provider_generation,
            "observed_at": 2_000_000_000,
            "result": "success",
            "provider_id": "claude",
            "source": "claude_statusline",
            "meters": [
                {
                    "id": "five_hour",
                    "label": "5 hour",
                    "kind": "quota",
                    "unit": "percent",
                    "remaining_percentage": 40,
                }
            ],
            "access_token": FAKE_SECRET,
            "raw_response": {"secret": FAKE_SECRET},
        }
        event_path.write_text(json.dumps(payload), encoding="utf-8")
        event_path.chmod(0o600)
        harness.clocks.advance(1)
        wait_until(lambda: harness.get("/usage").status_code == 200)
        usage = harness.get("/usage")
        assert FAKE_SECRET not in usage.text
        claude = usage.json()["providers"]["claude"]
        # FALLBACK: extra secret fields make the mailbox event unreadable, so
        # Claude stays unavailable rather than ingesting raw input.
        assert claude["status"] in {"unavailable", "error"}
        cache_text = (
            harness.paths.snapshot_cache_file.read_text(encoding="utf-8")
            if harness.paths.snapshot_cache_file.exists()
            else ""
        )
        assert FAKE_SECRET not in cache_text


def test_runtime_files_are_untracked() -> None:
    listed = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    tracked = listed.stdout.splitlines()
    forbidden_names = {
        "usage.json",
        "settings.json",
        "snapshot.json",
        "latest-event.json",
        "descriptor.json",
        "service.lock",
    }
    for path in tracked:
        name = Path(path).name
        assert name not in forbidden_names
        assert not path.startswith("runtime/")
        assert "/Library/" not in path
