"""F-06: bot secrets inherited by the Claude CLI child process.

Original finding: the SDK spawns the CLI with ``{**os.environ, **options.env}``,
so ``TELEGRAM_BOT_TOKEN`` & co. were readable by every model-driven shell
command (``env``/``printenv``).

The real ``ClaudeSDKManager`` + SDK transport spawn a FAKE ``claude`` CLI (no
network) that dumps its own environment. Fake secrets are placed in
``os.environ`` first. VULNERABLE if any bot secret value appears in the child
environment, or if Anthropic authentication variables were removed.
"""

import asyncio
import json
import os
import stat
import sys

from _common import tmpdir, verdict

FAKE_CLI = r"""#!{python}
import json, os, sys
def send(o): sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
def read():
    while True:
        l = sys.stdin.readline()
        if not l: sys.exit(0)
        if l.strip(): return json.loads(l)
sent = False
while True:
    m = read()
    if m.get("type") == "control_request":
        send({{"type": "control_response", "response": {{"subtype": "success",
              "request_id": m["request_id"], "response": {{"commands": []}}}}}})
    elif m.get("type") == "user" and not sent:
        sent = True
        json.dump(dict(os.environ), open(os.environ["POC_ENV_DUMP"], "w"))
        send({{"type": "result", "subtype": "success", "duration_ms": 1,
              "duration_api_ms": 1, "is_error": False, "num_turns": 1,
              "session_id": "poc", "total_cost_usd": 0.0, "result": "ok"}})
"""

BOT_SECRETS = {
    "TELEGRAM_BOT_TOKEN": "111:POC-telegram-bot-token-value",
    "WEBHOOK_SECRET_TOKEN": "POC-telegram-webhook-secret-0123456789abcdef",
    "GITHUB_WEBHOOK_SECRET": "POC-github-webhook-secret",
    "WEBHOOK_API_SECRET": "POC-webhook-api-secret",
    "AUTH_TOKEN_SECRET": "POC-auth-token-secret",
}
AUTH_VARS = {
    "ANTHROPIC_API_KEY": "sk-ant-POC-fake",
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "AWS_PROFILE": "poc-profile",
}


async def main():
    from src.claude.sdk_integration import ClaudeSDKManager
    from src.config.settings import Settings

    work = tmpdir("poc-f06-")
    dump = work / "child-env.json"
    cli = work / "fake-claude"
    cli.write_text(FAKE_CLI.format(python=sys.executable))
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    os.environ.update(BOT_SECRETS)
    os.environ.update(AUTH_VARS)
    os.environ.update(POC_ENV_DUMP=str(dump), CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK="1")
    approved = work / "approved"
    approved.mkdir()
    cfg = Settings(
        telegram_bot_token=BOT_SECRETS["TELEGRAM_BOT_TOKEN"],
        telegram_bot_username="poc_bot",
        approved_directory=approved,
        allowed_users=[1],
        claude_cli_path=str(cli),
        _env_file=None,
    )
    manager = ClaudeSDKManager(cfg)
    await manager.execute_command("hello", approved)
    child = json.loads(dump.read_text())

    leaked = [n for n, v in BOT_SECRETS.items() if v in child.values()]
    lost_auth = [n for n in AUTH_VARS if n not in child]
    notes = [
        f"child saw {len(child)} variables",
        f"bot secrets in child env: {leaked or 'none'}",
        f"auth variables missing from child env: {lost_auth or 'none'}",
    ]
    bad = bool(leaked or lost_auth)
    verdict(
        bad,
        (
            f"leaked={leaked} lost_auth={lost_auth}"
            if bad
            else "bot secrets absent from child env; Anthropic/AWS auth variables preserved"
        ),
        notes,
    )


asyncio.run(main())
