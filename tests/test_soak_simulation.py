"""Accelerated soak simulation and a short wall-clock idle check（B2-07）.

Simulated soak advances a fake clock. The wall-clock check only proves an
idle process stays bounded for a few seconds. Neither run is a 24h live soak.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

from agent_meter.providers.cursor_rpc import CURSOR_SOURCE
from agent_meter.service_policy import RETRY_BACKOFF_CAP_SECONDS
from e2e_harness import (
    LOOPBACK,
    default_success_factory,
    failure,
    free_port,
    running_harness,
    wait_until,
)


def _fd_count() -> int:
    fd_dir = Path("/dev/fd") if Path("/dev/fd").is_dir() else Path("/proc/self/fd")
    return len(os.listdir(fd_dir))


def _agent_threads() -> int:
    return sum(1 for thread in threading.enumerate() if thread.name.startswith("agent-meter-"))


def test_simulated_soak_keeps_jobs_threads_and_reads_bounded(tmp_path: Path) -> None:
    factory = default_success_factory()
    with running_harness(tmp_path, factory) as harness:
        assert harness.put_settings(0, ["codex", "cursor"]).status_code == 200
        wait_until(lambda: harness.get("/usage").status_code == 200)
        baseline_threads = _agent_threads()
        baseline_fds = _fd_count()
        reads_ok = 0
        for _ in range(12):
            harness.clocks.advance(300)
            wait_until(lambda: harness.get("/usage").status_code == 200)
            usage = harness.get("/usage")
            assert usage.status_code == 200
            reads_ok += 1
            assert _agent_threads() <= baseline_threads + 2
            assert _fd_count() <= baseline_fds + 8
        assert reads_ok == 12
        # Two providers, first collect plus 12 interval refreshes, never a pile-up.
        assert factory.collect_calls.count("codex") <= 20
        assert factory.collect_calls.count("cursor") <= 20
        factory.set_result("cursor", failure("cursor", CURSOR_SOURCE, category="timeout"))
        for _ in range(6):
            harness.clocks.advance(RETRY_BACKOFF_CAP_SECONDS)
            harness.get("/health")
        wait_until(lambda: harness.get("/usage").status_code == 200)
        usage = harness.get("/usage").json()
        assert usage["providers"]["cursor"]["meters"][0]["remaining_percentage"] == 36.55
        before_restart = factory.collect_calls.count("codex")
        harness.restart()
        wait_until(lambda: harness.get("/usage").status_code == 200)
        restored = harness.get("/usage").json()
        assert restored["providers"]["codex"]["meters"][0]["remaining_percentage"] == 82
        assert factory.collect_calls.count("codex") >= before_restart
        assert _agent_threads() <= baseline_threads + 3


def test_wall_clock_idle_service_reads_stay_up(tmp_path: Path) -> None:
    """Short wall-clock check. This is not the pending 24h live soak."""

    home = tmp_path / "home"
    home.mkdir()
    port = free_port()
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
        "AGENT_METER_PORT": str(port),
        "AGENT_METER_BIND_HOST": "127.0.0.1",
        "AGENT_METER_LIVE_MODE": "0",
        "PYTHONNOUSERSITE": "1",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_meter.service"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                health = httpx.get(
                    f"http://{LOOPBACK}:{port}/health",
                    headers={"Host": f"{LOOPBACK}:{port}"},
                    timeout=0.3,
                )
                if health.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            raise AssertionError("idle service did not start")
        samples: list[int] = []
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            usage = httpx.get(
                f"http://{LOOPBACK}:{port}/usage",
                headers={"Host": f"{LOOPBACK}:{port}"},
                timeout=0.5,
            )
            assert usage.status_code == 503
            assert usage.json()["error"]["code"] == "no_enabled_providers"
            samples.append(1)
            time.sleep(0.1)
        assert len(samples) >= 10
        fd_dir = Path(f"/proc/{proc.pid}/fd")
        if fd_dir.is_dir():
            first = len(os.listdir(fd_dir))
            time.sleep(0.3)
            second = len(os.listdir(fd_dir))
            assert second <= first + 4
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
