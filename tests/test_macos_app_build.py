"""Build the local macOS launcher bundle into a temp directory.

The script writes a double-clickable .app that records this checkout path.
Tests never open the GUI and never touch port 8787 or 8797.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-macos-app.sh"


def test_build_script_writes_launcher_and_checkout_path(tmp_path: Path) -> None:
    app_dir = tmp_path / "Agent Meter.app"
    completed = subprocess.run(
        ["bash", str(BUILD_SCRIPT), str(app_dir)],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path / "home"),
        },
    )
    assert completed.returncode == 0, completed.stderr
    launcher = app_dir / "Contents" / "MacOS" / "Agent Meter"
    plist = app_dir / "Contents" / "Info.plist"
    recorded = app_dir / "Contents" / "Resources" / "checkout-path.txt"
    assert launcher.is_file()
    assert plist.is_file()
    assert recorded.is_file()
    assert recorded.read_text(encoding="utf-8").strip() == str(REPO_ROOT)
    mode = launcher.stat().st_mode
    assert mode & stat.S_IXUSR
    launcher_text = launcher.read_text(encoding="utf-8")
    assert "agent_meter.macos_app" in launcher_text
    assert "js_api" not in launcher_text
    assert "8787" not in launcher_text
    assert "8797" not in launcher_text
    assert "AGENT_METER_PORT" not in launcher_text
    plist_text = plist.read_text(encoding="utf-8")
    assert "Agent Meter" in plist_text
    assert "/Users/" not in completed.stdout
    assert "Traceback" not in completed.stderr
