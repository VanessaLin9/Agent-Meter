"""Fake Claude Code CLI for offline adapter tests. All values are fictional."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

SECRET = "PLANTED_PROVIDER_TOKEN_VALUE_DO_NOT_EMIT"
scenario = os.environ.get("FAKE_CLAUDE_SCENARIO", "happy")
args = sys.argv[1:]
with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as log:
    log.write(
        json.dumps(
            {"args": args, "cwd": os.getcwd(), "env": sorted(os.environ), "pid": os.getpid()}
        )
        + "\n"
    )
sys.stderr.write(SECRET + "\n")

if args[:2] == ["auth", "status"]:
    states = {
        "logged_out": {"loggedIn": False, "authMethod": "none"},
        "lingers_logged_out": {"loggedIn": False, "authMethod": "none"},
        "api_key": {"loggedIn": True, "authMethod": "api_key"},
    }
    state = states.get(scenario, {"loggedIn": True, "authMethod": "claude.ai"})
    print(json.dumps({**state, "email": "demo-claude@example.test"}, indent=2))
    raise SystemExit(0 if state["loggedIn"] else 1)

if scenario == "timeout":
    time.sleep(60)
while scenario == "endless":
    print("x" * 65_536)
if scenario == "old_cli":
    raise SystemExit(1)
if scenario == "helper":
    child = subprocess.Popen(
        ["/bin/sleep", "60"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    Path(os.environ["FAKE_CLAUDE_LOG"] + ".child").write_text(str(child.pid), encoding="utf-8")

message = {
    "type": "assistant",
    "message": {"content": [{"type": "text", "text": "Current session: 1% used " + SECRET}]},
}
if scenario == "null_limits":
    message["usage_report"] = {"session": {}, "rate_limits": None}
elif scenario in {"happy", "helper", "lingers", "no_result"}:
    report = Path(__file__).with_name("usage-happy.json").read_text(encoding="utf-8")
    message["usage_report"] = json.loads(report)
print(json.dumps({"type": "system", "subtype": "init", "session_id": SECRET}))
print("not json " + SECRET)
print(json.dumps(message))
if scenario != "no_result":
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False}))
if scenario in {"lingers", "lingers_logged_out", "no_result"}:
    # The real CLI can stay up long after its last message.
    sys.stdout.flush()
    time.sleep(60)
