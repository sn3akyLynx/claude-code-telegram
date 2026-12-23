"""/voice on|off (spec ent_a1e18dfe434a4ff2b18e6c0797f2958a).

Uses the same seam as test_voice_notes: a Telegram update in, with Claude faked
at the integration boundary and Telegram and OpenRouter at the HTTP boundary.
The voice setting is kept in a real database.

The setting is per user, everywhere, default on and survives a restart, and the
host setting wins (ent_074255843b6946489c6724c4a1a311b3). Off silences audio
only (ent_68572e4db5ca41b9a996b7bf5e094138), and the marker follows it
(ent_afafb20f9f744e7badc00e6762cdc780).
"""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_voice_notes import ANSWER, SPOKEN, USER_ID, Voice

from src.storage.database import DatabaseManager
from src.storage.facade import Storage

OTHER_USER = 222
ON = "Spoken replies are on. /voice off gives you text only."
OFF = "Spoken replies are off. /voice on turns them on again."
NOW_OFF = "Spoken replies are off in every chat and project, until you send /voice on."
NOW_ON = "Spoken replies are on."
USAGE = "Usage: /voice on, /voice off, or /voice to see the setting."
HOST_WINS = (
    "Saved, but spoken replies stay off: the host setting turns them off, and "
    "it wins. Your setting applies if the host allows them again."
)
HOST_OFF_STATE = (
    "Spoken replies are off: the host setting turns them off for everyone. "
    "Your own setting is {}."
)
NOT_SET_UP = "Voice messages are not set up on this bot, so nothing is spoken."
NOT_SET_UP_ON = (
    "Saved, but voice messages are not set up on this bot, so nothing is spoken."
)
NOT_SAVED = "I couldn't save that, so your voice setting is unchanged. Try again."
NOT_READ = (
    "I couldn't read your voice setting, so voice notes are answered in text "
    "only for now. Try again."
)


@asynccontextmanager
async def running(tmp_path: Path, **settings: Any) -> AsyncIterator[Voice]:
    """A bot whose voice setting is stored on disk; leaving it is a shutdown."""
    storage = Storage(f"sqlite:///{tmp_path}/bot.db")
    await storage.initialize()
    try:
        async with Voice(tmp_path, **settings) as bot:
            bot.storage.get_voice_replies.side_effect = storage.get_voice_replies
            bot.storage.set_voice_replies.side_effect = storage.set_voice_replies
            yield bot
    finally:
        await storage.close()


async def command(bot: Voice, text: str, **message: Any) -> str:
    """Send a command and return the bot's one-line answer."""
    before = len(bot.sent)
    entity = {"type": "bot_command", "offset": 0, "length": len(text.split()[0])}
    await bot.send(text=text, entities=[entity], **message)
    [reply] = bot.sent[before:]
    return reply


async def test_voice_off_silences_audio_and_on_restores_it(tmp_path):
    async with running(tmp_path) as bot:
        assert await command(bot, "/voice off") == NOW_OFF
        await bot.send_voice()

        assert bot.sent[-3:] == ["🎤 Heard: " + SPOKEN, "Working...", ANSWER]
        assert bot.prompt == f"[Voice note in Norwegian]\n{SPOKEN}"
        assert bot.tts_requests == []
        assert bot.voices == []

        assert await command(bot, "/voice on") == NOW_ON
        await bot.send_voice()

        assert bot.prompt == f"[Voice note in Norwegian, reply read aloud]\n{SPOKEN}"
        assert len(bot.voices) == 1


async def test_off_survives_a_restart(tmp_path):
    async with running(tmp_path) as bot:
        await command(bot, "/voice off")

    async with running(tmp_path) as bot:
        await bot.send_voice()

        assert bot.tts_requests == []
        assert await command(bot, "/voice") == OFF


async def test_off_applies_in_project_topics(tmp_path):
    topic = {
        "message_thread_id": 5,
        "is_topic_message": True,
        "chat": {"id": -100, "type": "supergroup", "is_forum": True},
    }
    async with running(tmp_path) as bot:
        assert await command(bot, "/voice off", **topic) == NOW_OFF
        await bot.send_voice()

        assert bot.voices == []
        [confirmation] = [c for c in bot.telegram if c.get("text") == NOW_OFF]
        assert confirmation["message_thread_id"] == "5"


async def test_new_users_start_with_it_on_and_choices_are_separate(tmp_path):
    other = {"from": {"id": OTHER_USER, "is_bot": False, "first_name": "Kari"}}
    async with running(tmp_path) as bot:
        bot.deps["auth_manager"].providers[0].allowed_users.add(OTHER_USER)
        await bot.deps["auth_manager"].authenticate_user(OTHER_USER)

        assert await command(bot, "/voice") == ON
        await command(bot, "/voice off")

        assert await command(bot, "/voice", **other) == ON
        await bot.send_voice(**other)
        assert len(bot.voices) == 1
        assert await command(bot, "/voice") == OFF


async def test_argument_is_not_case_sensitive(tmp_path):
    async with running(tmp_path) as bot:
        assert await command(bot, "/voice OFF") == NOW_OFF
        assert await command(bot, "/voice On") == NOW_ON


@pytest.mark.parametrize("text", ["/voice maybe", "/voice off now", "/voice of"])
async def test_unknown_arguments_get_usage_and_change_nothing(tmp_path, text):
    async with running(tmp_path) as bot:
        await command(bot, "/voice off")

        assert await command(bot, text) == USAGE
        assert bot.audit.log_command.await_args.kwargs["success"] is False
        assert await command(bot, "/voice") == OFF


async def test_host_setting_wins_and_the_choice_is_still_stored(tmp_path):
    async with running(tmp_path, enable_voice_replies=False) as bot:
        assert await command(bot, "/voice") == HOST_OFF_STATE.format("on")
        assert await command(bot, "/voice on") == HOST_WINS
        await bot.send_voice()
        assert bot.tts_requests == []
        assert await command(bot, "/voice off") == NOW_OFF
        assert await command(bot, "/voice") == HOST_OFF_STATE.format("off")

    async with running(tmp_path) as bot:
        assert await command(bot, "/voice") == OFF


async def test_without_a_key_it_says_voice_is_not_set_up(tmp_path):
    async with running(tmp_path, openrouter_api_key=None) as bot:
        assert await command(bot, "/voice") == NOT_SET_UP
        assert await command(bot, "/voice on") == NOT_SET_UP_ON
        assert await command(bot, "/voice off") == NOW_OFF


@pytest.mark.parametrize("argument", ["off", "on"])
async def test_a_failed_write_is_not_confirmed(tmp_path, argument):
    async with running(tmp_path) as bot:
        bot.storage.set_voice_replies.side_effect = OSError("disk full")

        assert await command(bot, f"/voice {argument}") == NOT_SAVED

        [audit] = bot.audit.log_command.await_args_list
        assert audit.kwargs["success"] is False


async def test_nothing_is_spoken_when_the_setting_cannot_be_read(tmp_path):
    async with running(tmp_path) as bot:
        bot.storage.get_voice_replies.side_effect = OSError("database is locked")

        await bot.send_voice()

        assert bot.sent == ["🎤 Heard: " + SPOKEN, "Working...", ANSWER]
        assert bot.prompt == f"[Voice note in Norwegian]\n{SPOKEN}"
        assert bot.tts_requests == []
        assert await command(bot, "/voice") == NOT_READ
        assert bot.audit.log_command.await_args.kwargs["success"] is False


async def test_unreadable_setting_is_a_failure_also_with_the_host_off(tmp_path):
    async with running(tmp_path, enable_voice_replies=False) as bot:
        bot.storage.get_voice_replies.side_effect = OSError("database is locked")

        assert await command(bot, "/voice") == HOST_OFF_STATE.format("unreadable")
        assert bot.audit.log_command.await_args.kwargs["success"] is False


async def test_a_change_is_audited_even_if_the_answer_cannot_be_sent(tmp_path):
    async with running(tmp_path) as bot:
        bot.send_text_error = NOW_OFF

        entity = {"type": "bot_command", "offset": 0, "length": 6}
        await bot.send(text="/voice off", entities=[entity])

        bot.audit.log_command.assert_awaited_once_with(
            user_id=USER_ID, command="voice", args=["off"], success=True
        )
        assert len(bot.errors) == 1  # the refused send
        bot.errors.clear()


async def test_command_is_audited(tmp_path):
    async with running(tmp_path) as bot:
        await command(bot, "/voice off")

        bot.audit.log_command.assert_awaited_once_with(
            user_id=USER_ID, command="voice", args=["off"], success=True
        )


async def test_editing_a_command_does_not_run_it(tmp_path):
    async with running(tmp_path) as bot:
        entity = {"type": "bot_command", "offset": 0, "length": 6}
        await bot.send("edited_message", text="/voice off", entities=[entity])

        assert bot.sent == []


async def test_an_existing_database_is_migrated_without_losing_data(
    tmp_path, monkeypatch
):
    url = f"sqlite:///{tmp_path}/bot.db"
    every_migration = DatabaseManager._get_migrations
    monkeypatch.setattr(
        DatabaseManager,
        "_get_migrations",
        lambda self: [m for m in every_migration(self) if m[0] <= 4],
    )
    old = Storage(url)
    await old.initialize()
    await old.get_or_create_user(USER_ID, "arne")
    await old.create_session(USER_ID, "/projects/a", "session-1")
    await old.close()
    monkeypatch.undo()

    storage = Storage(url)
    await storage.initialize()
    try:
        assert await storage.get_voice_replies(USER_ID) is True
        await storage.set_voice_replies(USER_ID, False)

        assert await storage.get_voice_replies(USER_ID) is False
        user = await storage.users.get_user(USER_ID)
        assert user is not None and user.telegram_username == "arne"
        assert user.session_count == 1
        assert await storage.sessions.get_session("session-1") is not None
    finally:
        await storage.close()


async def test_writes_to_the_user_leave_the_choice_alone(tmp_path):
    storage = Storage(f"sqlite:///{tmp_path}/bot.db")
    await storage.initialize()
    try:
        # Chosen before the user has a row of their own.
        await storage.set_voice_replies(USER_ID, False)
        user = await storage.get_or_create_user(USER_ID, "arne")
        response = MagicMock(
            content="ok",
            cost=0.0,
            duration_ms=1,
            num_turns=1,
            is_error=False,
            tools_used=[],
        )
        await storage.create_session(USER_ID, "/projects/a", "session-1")
        await storage.save_claude_interaction(USER_ID, "session-1", "hi", response)
        await storage.users.update_user(user)

        assert await storage.get_voice_replies(USER_ID) is False
    finally:
        await storage.close()


async def test_a_failed_write_is_not_applied_later(tmp_path):
    storage = Storage(f"sqlite:///{tmp_path}/bot.db")
    await storage.initialize()
    try:
        await storage.set_voice_replies(USER_ID, False)
        async with storage.db_manager.get_connection() as conn:
            commit = conn.commit
        conn.commit = AsyncMock(side_effect=OSError("disk full"))  # type: ignore
        with pytest.raises(OSError):
            await storage.set_voice_replies(USER_ID, True)
        conn.commit = commit  # type: ignore[method-assign]

        assert await storage.get_voice_replies(USER_ID) is False
    finally:
        await storage.close()
