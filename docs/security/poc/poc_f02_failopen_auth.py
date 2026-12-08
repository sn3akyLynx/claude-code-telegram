"""F-02: fail-open authentication when ALLOWED_USERS is empty/unset.

Original PoC: real ``load_config`` + ``create_application`` with
``ALLOWED_USERS=""``, ``DEVELOPMENT_MODE=false`` and no ENVIRONMENT produced an
allow-all provider ("authenticated: True" for arbitrary Telegram IDs).

VULNERABLE if, for any scenario below, startup succeeds and an arbitrary user
id authenticates. MITIGATED if every scenario fails closed at config load or
application creation.
"""

import asyncio
import os

from _common import FAKE_TOKEN, tmpdir, verdict

STRANGERS = (111, 424242, 999999999)


def scenarios():
    yield "ALLOWED_USERS='' DEVELOPMENT_MODE=false, ENVIRONMENT unset", {
        "ALLOWED_USERS": "",
        "DEVELOPMENT_MODE": "false",
    }, None
    yield "ALLOWED_USERS unset, ENVIRONMENT=development", {}, "development"
    yield "ALLOWED_USERS unset, ENVIRONMENT=testing", {}, "testing"
    yield "ALLOWED_USERS unset, ENVIRONMENT=production", {}, "production"
    yield "ALLOWED_USERS=' ,' (blank entries)", {"ALLOWED_USERS": " ,"}, None


async def attempt(env_overrides, environment):
    from src.config import load_config
    from src.main import create_application

    try:
        config = load_config(env=environment)
    except Exception as exc:
        return f"rejected at load_config: {type(exc).__name__}", False
    try:
        app = await create_application(config)
    except Exception as exc:
        return f"rejected at create_application: {type(exc).__name__}", False
    auth = app["auth_manager"]
    ok = [await auth.authenticate_user(u) for u in STRANGERS]
    await app["storage"].close()
    return f"started; strangers authenticated={ok}", any(ok)


async def main():
    work = tmpdir("poc-f02-")
    (work / "approved").mkdir()
    os.chdir(work)  # no .env in cwd
    vulnerable, lines = False, []
    for name, overrides, environment in scenarios():
        for key in ("ALLOWED_USERS", "DEVELOPMENT_MODE", "ENVIRONMENT"):
            os.environ.pop(key, None)
        os.environ.update(
            TELEGRAM_BOT_TOKEN=FAKE_TOKEN,
            TELEGRAM_BOT_USERNAME="poc_bot",
            APPROVED_DIRECTORY=str(work / "approved"),
            DATABASE_URL=f"sqlite:///{work / 'poc.db'}",
        )
        os.environ.update(overrides)
        outcome, bad = await attempt(overrides, environment)
        vulnerable |= bad
        lines.append(f"{name}: {outcome}")
    verdict(
        vulnerable,
        (
            "fail-open allow-all authentication reachable"
            if vulnerable
            else "every empty-allowlist scenario fails closed"
        ),
        lines,
    )


asyncio.run(main())
