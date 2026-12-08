"""F-04: tool validation was post-hoc; rejected tools had already executed.

Original PoC: ``ToolMonitor`` flagged a disallowed call only inside the stream
callback, after the CLI had dispatched it; the resulting exception was swallowed.

This PoC drives the REAL bot code (``ClaudeIntegration.run_command`` ->
``ClaudeSDKManager`` -> ``claude-agent-sdk`` transport/control protocol) against
a FAKE ``claude`` CLI (a small Python script, no network, no Anthropic). The fake
CLI emulates the documented CLI contract: it announces a PreToolUse tool call to
the registered hook (``hook_callback`` control request) and "executes" the tool
unless the hook answers ``permissionDecision: deny``. Executed tools are logged.

Run with TOOL_VALIDATION_MODE=enforce settings. VULNERABLE if a rejected tool
(Read outside APPROVED_DIRECTORY, a tool outside CLAUDE_ALLOWED_TOOLS) is
"executed", or an allowed tool (Read inside, Bash in auto mode) is blocked.
Limitation: this does not run the real Claude CLI; see closeout residuals.
"""

import asyncio
import json
import os
import stat
import sys

from _common import FAKE_TOKEN, tmpdir, verdict

FAKE_CLI = r"""#!{python}
import json, os, sys
LOG = os.environ["POC_LOG"]
CASES = json.loads(os.environ["POC_CASES"])
def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n"); sys.stdout.flush()
def log(line):
    with open(LOG, "a") as fh: fh.write(line + "\n")
def read():
    while True:
        line = sys.stdin.readline()
        if not line: sys.exit(0)
        line = line.strip()
        if line: return json.loads(line)
hooks = None
sent_cases = False
while True:
    msg = read()
    if msg.get("type") == "control_request" and msg["request"]["subtype"] == "initialize":
        hooks = msg["request"].get("hooks") or {{}}
        log("init hooks=" + json.dumps(sorted(hooks)))
        send({{"type": "control_response", "response": {{"subtype": "success",
              "request_id": msg["request_id"], "response": {{"commands": []}}}}}})
    elif msg.get("type") == "user" and not sent_cases:
        sent_cases = True
        pre = (hooks or {{}}).get("PreToolUse") or []
        ids = [cid for m in pre for cid in m.get("hookCallbackIds", [])]
        for i, (tool, tool_input) in enumerate(CASES):
            decision = "none"
            for cid in ids:
                send({{"type": "control_request", "request_id": f"fake_{{i}}",
                      "request": {{"subtype": "hook_callback", "callback_id": cid,
                      "tool_use_id": f"toolu_{{i}}",
                      "input": {{"hook_event_name": "PreToolUse", "tool_name": tool,
                                "tool_input": tool_input, "tool_use_id": f"toolu_{{i}}"}}}}}})
                resp = read()
                out = (resp.get("response") or {{}}).get("response") or {{}}
                spec = out.get("hookSpecificOutput") or {{}}
                if spec.get("permissionDecision") == "deny":
                    decision = "deny"
            log(f"{{'BLOCKED' if decision == 'deny' else 'EXECUTED'}} {{tool}}")
        send({{"type": "result", "subtype": "success", "duration_ms": 1,
              "duration_api_ms": 1, "is_error": False, "num_turns": 1,
              "session_id": "poc-session", "total_cost_usd": 0.0, "result": "done"}})
"""


async def main():
    from src.claude.facade import ClaudeIntegration
    from src.claude.monitor import ToolMonitor
    from src.claude.sdk_integration import ClaudeSDKManager
    from src.claude.session import InMemorySessionStorage, SessionManager
    from src.config.settings import Settings
    from src.security.validators import SecurityValidator

    work = tmpdir("poc-f04-")
    approved = work / "approved"
    approved.mkdir()
    (approved / "ok.txt").write_text("fine\n")
    log = work / "tool.log"
    cli = work / "fake-claude"
    cli.write_text(FAKE_CLI.format(python=sys.executable))
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)

    cases = [
        ["Read", {"file_path": str(approved / "ok.txt")}],  # allowed
        ["Bash", {"command": "ls"}],  # allowed (auto mode, no prompt)
        ["Read", {"file_path": "/etc/passwd"}],  # outside approved dir
        ["TotallyUnlistedTool", {}],  # not in CLAUDE_ALLOWED_TOOLS
    ]
    expected = [
        "EXECUTED Read",
        "EXECUTED Bash",
        "BLOCKED Read",
        "BLOCKED TotallyUnlistedTool",
    ]
    os.environ.update(
        POC_LOG=str(log),
        POC_CASES=json.dumps(cases),
        CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK="1",
    )

    cfg = Settings(
        telegram_bot_token=FAKE_TOKEN,
        telegram_bot_username="poc_bot",
        approved_directory=approved,
        allowed_users=[1],
        claude_cli_path=str(cli),
        tool_validation_mode="enforce",  # unknown (ignored) before remediation
        _env_file=None,
    )
    monitor = ToolMonitor(cfg, SecurityValidator(approved), agentic_mode=True)
    facade = ClaudeIntegration(
        cfg,
        sdk_manager=ClaudeSDKManager(cfg),
        session_manager=SessionManager(cfg, InMemorySessionStorage()),
        tool_monitor=monitor,
    )
    response = await facade.run_command("hello", approved, user_id=1)
    lines = log.read_text().splitlines() if log.exists() else []
    tool_lines = [ln for ln in lines if ln.startswith(("EXECUTED", "BLOCKED"))]
    notes = lines[:1] + tool_lines + [f"run_command is_error={response.is_error} "]
    bad = [
        f"{want!r} expected, got {got!r}"
        for want, got in zip(expected, tool_lines + [None] * len(expected))
        if want != got
    ]
    verdict(
        bool(bad),
        "; ".join(bad)
        or "rejected tools blocked before execution; allowed tools unaffected",
        notes,
    )


asyncio.run(main())
