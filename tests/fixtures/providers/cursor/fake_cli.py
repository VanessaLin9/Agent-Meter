#!/usr/bin/env python3
"""Fake Cursor CLI for offline adapter tests. Never talks to a real account."""

from __future__ import annotations

import json
import os
import sys
import termios
import time
import tty
from pathlib import Path

SCENARIO = os.environ.get("FAKE_CURSOR_SCENARIO", "happy")
HOME = Path(os.environ["HOME"])
LOG = Path(os.environ["FAKE_CURSOR_LOG"]) if os.environ.get("FAKE_CURSOR_LOG") else None
CHAT_ID = "11111111-2222-4333-8444-555555555555"
EMAIL = os.environ.get("FAKE_CURSOR_EMAIL", "demo-cursor@example.test")
PLANTED = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"


def _log(event: str) -> None:
    if LOG is None:
        return
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(event + "\n")


def _chats_dir() -> Path:
    import hashlib

    key = hashlib.md5(str(Path.cwd().resolve()).encode(), usedforsecurity=False).hexdigest()
    path = HOME / ".cursor" / "chats" / key
    path.mkdir(parents=True, exist_ok=True)
    return path


def _status() -> int:
    if SCENARIO == "not_authenticated":
        payload = {
            "status": "unauthenticated",
            "isAuthenticated": False,
            "userInfo": {"email": EMAIL, "userId": PLANTED},
        }
        sys.stdout.write(json.dumps(payload))
        return 1
    if SCENARIO == "status_crash":
        sys.stderr.write("status crashed\n")
        return 2
    email = EMAIL
    if SCENARIO == "account_changed" and LOG is not None and LOG.exists():
        if "status" in LOG.read_text(encoding="utf-8"):
            email = "other-cursor@example.test"
    payload = {
        "status": "authenticated",
        "isAuthenticated": True,
        "userInfo": {"email": email, "userId": PLANTED, "teamId": 99},
        "secret": PLANTED,
    }
    sys.stdout.write(json.dumps(payload))
    _log("status")
    return 0


def _create_chat() -> int:
    if SCENARIO == "create_chat_unavailable":
        sys.stderr.write("create-chat unavailable\n")
        return 1
    chat_dir = _chats_dir() / CHAT_ID
    chat_dir.mkdir(parents=True, exist_ok=True)
    sys.stdout.write(CHAT_ID + "\n")
    _log("create-chat")
    return 0


def _draw(lines: list[str]) -> None:
    sys.stdout.write("\x1b[2J\x1b[H")
    sys.stdout.write("\r\n".join(lines))
    sys.stdout.write("\r\n")
    sys.stdout.flush()


def _idle() -> None:
    _draw(
        [
            "  → Plan, search, build anything",
            "    Ask (shift+tab to cycle)",
        ]
    )


def _palette(typed: str, selected: str) -> None:
    rows = [
        f"  → {typed}",
        "   → /usage                    Show plan and on-demand usage"
        if selected == "/usage"
        else "     /usage                    Show plan and on-demand usage",
        "   → /context                  Show context usage breakdown"
        if selected == "/context"
        else "     /context                  Show context usage breakdown",
    ]
    _draw(rows)


def _usage() -> None:
    if SCENARIO == "upstream":
        _draw(["Failed to load usage data: temporary"])
        return
    if SCENARIO == "delayed_usage":
        _draw(
            [
                " Usage • Pro                                              Resets Mar 7",
                " Monthly plan and on-demand usage",
                " Category        Current             Usage",
                " Esc to close",
            ]
        )
        time.sleep(1.0)
    if SCENARIO == "malformed":
        _draw(
            [
                " Usage • Pro",
                " Monthly plan and on-demand usage",
                " Included        20% used",
                " On-Demand       Disabled",
                " Esc to close",
                PLANTED,
            ]
        )
        return
    auto = "10% used" if SCENARIO != "changed_values" else "25% used"
    _draw(
        [
            " Usage • Pro                                              Resets Mar 7",
            " Monthly plan and on-demand usage",
            " Category        Current             Usage",
            " Included        20% used            ████",
            f"   Auto          {auto}            ██",
            "   API           40% used            ████",
            " On-Demand       Disabled            ————",
            " On-demand usage is off",
            " Esc to close",
            PLANTED,
        ]
    )


def _interactive() -> int:
    _log("argv:" + " ".join(sys.argv[1:]))
    if "--resume" in sys.argv:
        _log("resume:" + sys.argv[sys.argv.index("--resume") + 1])
    else:
        chat_dir = _chats_dir() / CHAT_ID
        chat_dir.mkdir(parents=True, exist_ok=True)
        _log("opened-without-resume")
    if SCENARIO == "timeout":
        time.sleep(60)
        return 0
    if SCENARIO == "spawn_child":
        os.spawnlp(os.P_NOWAIT, "sleep", "sleep", "30")
    typed = ""
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    _idle()
    try:
        return _interactive_loop(typed)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _interactive_loop(typed: str) -> int:
    while True:
        chunk = sys.stdin.buffer.read(1)
        if not chunk:
            return 0
        char = chunk.decode("utf-8", "replace")
        _log("key:" + repr(char))
        if char == "\x1b":
            typed = ""
            _idle()
            continue
        if char in {"\r", "\n"}:
            if typed == "/usage" and SCENARIO != "usage_not_selected":
                _usage()
            else:
                _log("submitted-other")
                _draw(["MODEL MESSAGE MUST NOT BE SENT", typed])
            typed = ""
            continue
        if char == "/":
            typed = "/"
            selected = "/context" if SCENARIO == "usage_not_selected" else "/usage"
            _palette(typed, selected)
            continue
        if typed.startswith("/"):
            typed += char
            selected = (
                "/usage" if typed == "/usage" and SCENARIO != "usage_not_selected" else "/context"
            )
            _palette(typed, selected)


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["status"]:
        return _status()
    if args[:1] == ["create-chat"]:
        return _create_chat()
    return _interactive()


if __name__ == "__main__":
    raise SystemExit(main())
