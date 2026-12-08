"""F-08: Telegram webhook mode without secret_token, bound to 0.0.0.0.

Original PoC (127.0.0.1 only): a forged update with ``from.id=111`` POSTed to
PTB's receiver was queued as an authorized user (HTTP 200); with a
``secret_token`` set the same request got 403.

Checks, all offline (receiver bound to 127.0.0.1 on an ephemeral port):
  1. config: webhook mode without WEBHOOK_SECRET_TOKEN must be rejected;
  2. default listener host must be loopback;
  3. forged update with a missing/incorrect secret header must get 403 and
     must not reach update processing (``secret_token`` taken from Settings);
  4. informational: ``ClaudeCodeBot.start()`` webhook path actually starts.
"""

import asyncio
import inspect
import socket
from unittest.mock import AsyncMock

import httpx

from _common import FAKE_TOKEN, tmpdir, verdict

SECRET = "poc" + "aB3_-" * 8  # random-looking, 43 chars, Telegram alphabet
URL = "https://bot.example.test/webhook"


def settings(approved, **kw):
    from src.config.settings import Settings

    return Settings(
        telegram_bot_token=FAKE_TOKEN,
        telegram_bot_username="poc_bot",
        approved_directory=approved,
        allowed_users=[111],
        _env_file=None,
        **kw,
    )


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def main():
    import src.bot.core as core
    from telegram import Update, User
    from telegram.ext import Application, ExtBot, TypeHandler

    approved = tmpdir("poc-f08-")
    findings, notes = [], []

    # 1. config must reject webhook mode without a secret token
    try:
        settings(approved, webhook_url=URL)
        findings.append("WEBHOOK_URL accepted without WEBHOOK_SECRET_TOKEN")
    except Exception as exc:
        notes.append(f"no-secret config rejected ({type(exc).__name__})")

    # 2. default listener
    sample = settings(approved)
    listen = getattr(sample, "webhook_listen", None)
    if listen is None:  # pre-remediation: hard-coded in core.py
        listen = "0.0.0.0" if 'listen="0.0.0.0"' in inspect.getsource(core) else "?"
    if listen not in ("127.0.0.1", "::1", "localhost"):
        findings.append(f"default webhook listener is {listen}")
    notes.append(f"default listener: {listen}")

    # 3. real receiver on loopback
    ExtBot.get_me = AsyncMock(return_value=User(1, "poc", True, username="poc_bot"))
    ExtBot.set_webhook = AsyncMock(return_value=True)
    ExtBot.delete_webhook = AsyncMock(return_value=True)
    try:
        cfg = settings(approved, webhook_url=URL, webhook_secret_token=SECRET)
    except Exception:  # pre-remediation Settings ignores the unknown field
        cfg = settings(approved, webhook_url=URL)
    secret = getattr(cfg, "webhook_secret_token_str", None)  # None on baseline
    port = free_port()
    app = Application.builder().token(FAKE_TOKEN).build()
    app.bot._bot_user = User(1, "poc", True, username="poc_bot")
    seen = []
    app.add_handler(
        TypeHandler(Update, AsyncMock(side_effect=lambda u, c: seen.append(u)))
    )
    await app.initialize()
    await app.start()
    await app.updater.start_webhook(
        listen="127.0.0.1",
        port=port,
        url_path=cfg.webhook_path,
        webhook_url=cfg.webhook_url,
        secret_token=secret,
        drop_pending_updates=True,
    )
    forged = {
        "update_id": 7,
        "message": {
            "message_id": 1,
            "date": 0,
            "chat": {"id": 111, "type": "private"},
            "from": {"id": 111, "is_bot": False, "first_name": "forged"},
            "text": "/start",
        },
    }
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5
    ) as client:
        no_header = await client.post(cfg.webhook_path, json=forged)
        wrong = await client.post(
            cfg.webhook_path,
            json={**forged, "update_id": 8},
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        )
        await asyncio.sleep(0.3)
    notes.append(f"forged update (no header) -> HTTP {no_header.status_code}")
    notes.append(f"forged update (wrong secret) -> HTTP {wrong.status_code}")
    if no_header.status_code == 200 or seen:
        findings.append("forged unauthenticated update accepted by receiver")
    await app.updater.stop()
    await app.stop()
    await app.shutdown()

    # 4. informational: does ClaudeCodeBot.start() reach a listening receiver?
    try:
        boot_cfg = settings(
            approved,
            webhook_url=URL,
            webhook_secret_token=SECRET,
            webhook_port=free_port(),
        )
    except Exception:
        boot_cfg = settings(approved, webhook_url=URL, webhook_port=free_port())
    bot = core.ClaudeCodeBot(boot_cfg, {})
    bot.initialize = AsyncMock()
    bot.app = Application.builder().token(FAKE_TOKEN).build()
    bot.app.bot._bot_user = User(1, "poc", True, username="poc_bot")
    try:
        await asyncio.wait_for(bot.start(), 3)
        notes.append("ClaudeCodeBot.start() webhook path returned")
    except asyncio.TimeoutError:
        notes.append("ClaudeCodeBot.start() webhook path is running (timeout)")
    except Exception as exc:
        notes.append(f"INFO ClaudeCodeBot.start() webhook path failed: {exc}")

    verdict(
        bool(findings),
        "; ".join(findings) or "secret token enforced, loopback default",
        notes + findings,
    )


asyncio.run(main())
