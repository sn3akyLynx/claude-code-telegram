"""Offline harness: real ClaudeCodeBot middleware + handlers, patched I/O.

No network: ``ExtBot`` methods that would call api.telegram.org are replaced by
recorders. The middleware chain, auth manager, security validator and mode
handlers are the real implementations from the tree under test.
"""

from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

from _common import FAKE_TOKEN

OWNER = 111
ATTACKER = 999


def build_settings(approved, agentic: bool, **extra: Any):
    from src.config.settings import Settings

    return Settings(
        telegram_bot_token=FAKE_TOKEN,
        telegram_bot_username="poc_bot",
        approved_directory=approved,
        allowed_users=[OWNER],
        agentic_mode=agentic,
        _env_file=None,
        **extra,
    )


async def build_bot(settings):
    """Return (bot, app, sent) where ``sent`` records outbound message text."""
    from telegram import User
    from telegram.ext import Application, ExtBot

    from src.bot.core import ClaudeCodeBot
    from src.bot.features.registry import FeatureRegistry
    from src.security.auth import AuthenticationManager, WhitelistAuthProvider
    from src.security.validators import SecurityValidator

    sent: List[str] = []

    async def record(self, *args: Any, **kwargs: Any):
        text = kwargs.get("text") or (args[1] if len(args) > 1 else "")
        sent.append(str(text))
        return MagicMock()

    ExtBot.get_me = AsyncMock(return_value=User(1, "poc", True, username="poc_bot"))
    ExtBot.send_message = record
    ExtBot.edit_message_text = record
    ExtBot.answer_callback_query = AsyncMock(return_value=True)
    ExtBot.reply_text = record

    app = Application.builder().token(FAKE_TOKEN).build()
    await app.initialize()
    # The patched get_me() does not populate the cached bot user that PTB's
    # CommandHandler needs for ``/cmd@botname`` matching.
    app.bot._bot_user = User(1, "poc", True, username="poc_bot")

    validator = SecurityValidator(settings.approved_directory)
    rate_limiter = MagicMock()
    rate_limiter.check_rate_limit = AsyncMock(return_value=(True, ""))
    deps: Dict[str, Any] = {
        "auth_manager": AuthenticationManager([WhitelistAuthProvider([OWNER])]),
        "security_validator": validator,
        "rate_limiter": rate_limiter,
        "audit_logger": AsyncMock(),
        "claude_integration": None,
        "storage": None,
        "security": validator,
    }
    bot = ClaudeCodeBot(settings, deps)
    bot.app = app
    bot.deps["features"] = FeatureRegistry(
        config=settings, storage=None, security=validator
    )
    bot._register_handlers()
    bot._add_middleware()
    return bot, app, sent


def callback_update(app, user_id: int, data: str, update_id: int = 1):
    from telegram import Update

    return Update.de_json(
        {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb-{update_id}",
                "from": {"id": user_id, "is_bot": False, "first_name": "U"},
                "chat_instance": "ci",
                "data": data,
                "message": {
                    "message_id": 10,
                    "date": 0,
                    "chat": {"id": user_id, "type": "private"},
                    "from": {
                        "id": 1,
                        "is_bot": True,
                        "first_name": "poc",
                        "username": "poc_bot",
                    },
                    "text": "buttons",
                },
            },
        },
        app.bot,
    )


def message_update(app, user_id: int, text: str, update_id: int = 1):
    from telegram import Update

    entities = []
    if text.startswith("/"):
        cmd_len = len(text.split()[0])
        entities = [{"type": "bot_command", "offset": 0, "length": cmd_len}]
    return Update.de_json(
        {
            "update_id": update_id,
            "message": {
                "message_id": update_id,
                "date": 0,
                "chat": {"id": user_id, "type": "private"},
                "from": {"id": user_id, "is_bot": False, "first_name": "U"},
                "text": text,
                "entities": entities,
            },
        },
        app.bot,
    )
