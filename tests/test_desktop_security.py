"""Desktop security checks for fake secrets, bind, and CSRF（B2-07）."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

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
        "service.lock",
    }
    for path in tracked:
        name = Path(path).name
        assert name not in forbidden_names
        assert not path.startswith("runtime/")
        assert "/Library/" not in path
