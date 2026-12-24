"""Message orchestrator — single entry point for all Telegram updates.

Routes messages based on agentic vs classic mode. In agentic mode, provides
a minimal conversational interface (3 commands, no inline keyboards). In
classic mode, delegates to existing full-featured handlers.
"""

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

import structlog
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from telegram.constants import ChatAction, FileSizeLimit
from telegram.error import BadRequest, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from ..claude.exceptions import ClaudeToolValidationError
from ..claude.sdk_integration import StreamUpdate
from ..config.settings import Settings
from ..projects import PrivateTopicsUnavailableError
from ..utils.constants import MAX_FILE_SIZE_MB, SAFE_MESSAGE_LENGTH
from ..utils.redaction import error_text
from ..utils.redaction import redact_secrets as _redact_secrets
from ..utils.redaction import remove_secrets
from ..voice import (
    SpeechError,
    Synthesizer,
    Transcriber,
    Transcript,
    TranscriptionError,
    mp3_duration,
    voice_marker,
)
from .features.image_handler import ImageTooLargeError
from .utils.html_format import escape_html

logger = structlog.get_logger()

VOICE_NOT_SET_UP_TEXT = (
    "Voice messages are not set up on this bot. Please type your message instead."
)
VOICE_FAILED_TEXT = (
    "I couldn't transcribe that voice message. Please try again or type it."
)
VOICE_REPLY_FAILED_TEXT = "I couldn't send the voice reply."
VOICE_REPLY_BLOCKED_TEXT = (
    "I couldn't send the voice reply: your Telegram privacy settings block "
    "voice messages from this bot."
)
# The upload may have arrived, so it is not sent again.
VOICE_REPLY_TIMED_OUT_TEXT = "Sending the voice reply timed out. It may still arrive."
VOICE_ON_TEXT = "Spoken replies are on. /voice off gives you text only."
VOICE_OFF_TEXT = "Spoken replies are off. /voice on turns them on again."
VOICE_SWITCHED_ON_TEXT = "Spoken replies are on."
VOICE_SWITCHED_OFF_TEXT = (
    "Spoken replies are off in every chat and project, until you send /voice on."
)
VOICE_USAGE_TEXT = "Usage: /voice on, /voice off, or /voice to see the setting."
VOICE_HOST_WINS_TEXT = (
    "Saved, but spoken replies stay off: the host setting turns them off, and "
    "it wins. Your setting applies if the host allows them again."
)
VOICE_HOST_OFF_TEXT = (
    "Spoken replies are off: the host setting turns them off for everyone. "
    "Your own setting is {}."
)
# The blank names what is missing: voice notes altogether, or only speech.
VOICE_NO_SPEECH_TEXT = "{} are not set up on this bot, so nothing is spoken."
VOICE_NO_SPEECH_SAVED_TEXT = (
    "Saved, but {} are not set up on this bot, so nothing is spoken."
)
VOICE_NOT_SAVED_TEXT = (
    "I couldn't save that, so your voice setting is unchanged. Try again."
)
VOICE_NOT_READ_TEXT = (
    "I couldn't read your voice setting, so voice notes are answered in text "
    "only for now. Try again."
)
# The two forms Telegram's refusal takes.
_VOICE_BLOCKED_ERRORS = (
    "voice_messages_forbidden",
    "restricted receiving of voice",
)
# A reply's audio is large: far more than PTB's 20 s media write timeout.
VOICE_UPLOAD_TIMEOUT_SECONDS = 180.0
TYPING_INTERVAL_SECONDS = 2.0

# Tool name -> friendly emoji mapping for verbose output
_TOOL_ICONS: Dict[str, str] = {
    "Read": "\U0001f4d6",
    "Write": "\u270f\ufe0f",
    "Edit": "\u270f\ufe0f",
    "MultiEdit": "\u270f\ufe0f",
    "Bash": "\U0001f4bb",
    "Glob": "\U0001f50d",
    "Grep": "\U0001f50d",
    "LS": "\U0001f4c2",
    "Task": "\U0001f9e0",
    "TaskOutput": "\U0001f9e0",
    "WebFetch": "\U0001f310",
    "WebSearch": "\U0001f310",
    "NotebookRead": "\U0001f4d3",
    "NotebookEdit": "\U0001f4d3",
    "TodoRead": "\u2611\ufe0f",
    "TodoWrite": "\u2611\ufe0f",
}


def _tool_icon(name: str) -> str:
    """Return emoji for a tool, with a default wrench."""
    return _TOOL_ICONS.get(name, "\U0001f527")


class MessageOrchestrator:
    """Routes messages based on mode. Single entry point for all Telegram updates."""

    def __init__(self, settings: Settings, deps: Dict[str, Any]):
        self.settings = settings
        self.deps = deps

    def _inject_deps(self, handler: Callable) -> Callable:  # type: ignore[type-arg]
        """Wrap handler to inject dependencies into context.bot_data."""

        async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            for key, value in self.deps.items():
                context.bot_data[key] = value
            context.bot_data["settings"] = self.settings
            context.user_data.pop("_thread_context", None)

            is_sync_bypass = handler.__name__ == "sync_threads"
            is_start_bypass = handler.__name__ in {"start_command", "agentic_start"}
            message_thread_id = self._extract_message_thread_id(update)
            should_enforce = self.settings.enable_project_threads

            if should_enforce:
                if self.settings.project_threads_mode == "private":
                    should_enforce = not is_sync_bypass and not (
                        is_start_bypass and message_thread_id is None
                    )
                else:
                    should_enforce = not is_sync_bypass

            if should_enforce:
                allowed = await self._apply_thread_routing_context(update, context)
                if not allowed:
                    return

            try:
                await handler(update, context)
            finally:
                if should_enforce:
                    self._persist_thread_state(context)

        return wrapped

    async def _apply_thread_routing_context(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> bool:
        """Enforce strict project-thread routing and load thread-local state."""
        manager = context.bot_data.get("project_threads_manager")
        if manager is None:
            await self._reject_for_thread_mode(
                update,
                "❌ <b>Project Thread Mode Misconfigured</b>\n\n"
                "Thread manager is not initialized.",
            )
            return False

        chat = update.effective_chat
        message = update.effective_message
        if not chat or not message:
            return False

        if self.settings.project_threads_mode == "group":
            if chat.id != self.settings.project_threads_chat_id:
                await self._reject_for_thread_mode(
                    update,
                    manager.guidance_message(mode=self.settings.project_threads_mode),
                )
                return False
        else:
            if getattr(chat, "type", "") != "private":
                await self._reject_for_thread_mode(
                    update,
                    manager.guidance_message(mode=self.settings.project_threads_mode),
                )
                return False

        message_thread_id = self._extract_message_thread_id(update)
        if not message_thread_id:
            await self._reject_for_thread_mode(
                update,
                manager.guidance_message(mode=self.settings.project_threads_mode),
            )
            return False

        project = await manager.resolve_project(chat.id, message_thread_id)
        if not project:
            await self._reject_for_thread_mode(
                update,
                manager.guidance_message(mode=self.settings.project_threads_mode),
            )
            return False

        state_key = f"{chat.id}:{message_thread_id}"
        thread_states = context.user_data.setdefault("thread_state", {})
        state = thread_states.get(state_key, {})

        project_root = project.absolute_path
        current_dir_raw = state.get("current_directory")
        current_dir = (
            Path(current_dir_raw).resolve() if current_dir_raw else project_root
        )
        if not self._is_within(current_dir, project_root) or not current_dir.is_dir():
            current_dir = project_root

        context.user_data["current_directory"] = current_dir
        context.user_data["claude_session_id"] = state.get("claude_session_id")
        context.user_data["_thread_context"] = {
            "chat_id": chat.id,
            "message_thread_id": message_thread_id,
            "state_key": state_key,
            "project_slug": project.slug,
            "project_root": str(project_root),
            "project_name": project.name,
        }
        return True

    def _persist_thread_state(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Persist compatibility keys back into per-thread state."""
        thread_context = context.user_data.get("_thread_context")
        if not thread_context:
            return

        project_root = Path(thread_context["project_root"])
        current_dir = context.user_data.get("current_directory", project_root)
        if not isinstance(current_dir, Path):
            current_dir = Path(str(current_dir))
        current_dir = current_dir.resolve()
        if not self._is_within(current_dir, project_root) or not current_dir.is_dir():
            current_dir = project_root

        thread_states = context.user_data.setdefault("thread_state", {})
        thread_states[thread_context["state_key"]] = {
            "current_directory": str(current_dir),
            "claude_session_id": context.user_data.get("claude_session_id"),
            "project_slug": thread_context["project_slug"],
        }

    @staticmethod
    def _is_within(path: Path, root: Path) -> bool:
        """Return True if path is within root."""
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False

    @staticmethod
    def _extract_message_thread_id(update: Update) -> Optional[int]:
        """Extract topic/thread id from update message for forum/direct topics."""
        message = update.effective_message
        if not message:
            return None
        message_thread_id = getattr(message, "message_thread_id", None)
        if isinstance(message_thread_id, int) and message_thread_id > 0:
            return message_thread_id
        dm_topic = getattr(message, "direct_messages_topic", None)
        topic_id = getattr(dm_topic, "topic_id", None) if dm_topic else None
        if isinstance(topic_id, int) and topic_id > 0:
            return topic_id
        return None

    async def _reject_for_thread_mode(self, update: Update, message: str) -> None:
        """Send a guidance response when strict thread routing rejects an update."""
        query = update.callback_query
        if query:
            try:
                await query.answer()
            except Exception:
                pass
            if query.message:
                await query.message.reply_text(message, parse_mode="HTML")
            return

        if update.effective_message:
            await update.effective_message.reply_text(message, parse_mode="HTML")

    def register_handlers(self, app: Application) -> None:
        """Register handlers based on mode."""
        if self.settings.agentic_mode:
            self._register_agentic_handlers(app)
        else:
            self._register_classic_handlers(app)

    def _register_agentic_handlers(self, app: Application) -> None:
        """Register agentic handlers: commands + text/file/photo/voice."""
        from .handlers import command

        # Commands
        handlers = [
            ("start", self.agentic_start),
            ("new", self.agentic_new),
            ("status", self.agentic_status),
            ("verbose", self.agentic_verbose),
            ("repo", self.agentic_repo),
        ]
        if self.settings.enable_project_threads:
            handlers.append(("sync_threads", command.sync_threads))

        for cmd, handler in handlers:
            app.add_handler(CommandHandler(cmd, self._inject_deps(handler)))

        # New messages only: an edited command must not change the setting.
        app.add_handler(
            CommandHandler(
                "voice",
                self._inject_deps(self.agentic_voice_setting),
                filters=filters.UpdateType.MESSAGE,
            )
        )

        # Text messages -> Claude
        app.add_handler(
            MessageHandler(
                filters.TEXT & ~filters.COMMAND,
                self._inject_deps(self.agentic_text),
            ),
            group=10,
        )

        # File uploads -> Claude
        app.add_handler(
            MessageHandler(
                filters.Document.ALL, self._inject_deps(self.agentic_document)
            ),
            group=10,
        )

        # Photo uploads -> Claude
        app.add_handler(
            MessageHandler(filters.PHOTO, self._inject_deps(self.agentic_photo)),
            group=10,
        )

        # Voice notes -> transcript -> Claude. New messages only: an edit
        # must not run again.
        app.add_handler(
            MessageHandler(
                filters.VOICE & filters.UpdateType.MESSAGE,
                self._inject_deps(self.agentic_voice),
            ),
            group=10,
        )

        # Only cd: callbacks (for project selection), scoped by pattern
        app.add_handler(
            CallbackQueryHandler(
                self._inject_deps(self._agentic_callback),
                pattern=r"^cd:",
            )
        )

        logger.info("Agentic handlers registered")

    def _register_classic_handlers(self, app: Application) -> None:
        """Register full classic handler set (moved from core.py)."""
        from .handlers import callback, command, message

        handlers = [
            ("start", command.start_command),
            ("help", command.help_command),
            ("new", command.new_session),
            ("continue", command.continue_session),
            ("end", command.end_session),
            ("ls", command.list_files),
            ("cd", command.change_directory),
            ("pwd", command.print_working_directory),
            ("projects", command.show_projects),
            ("status", command.session_status),
            ("export", command.export_session),
            ("actions", command.quick_actions),
            ("git", command.git_command),
        ]
        if self.settings.enable_project_threads:
            handlers.append(("sync_threads", command.sync_threads))

        for cmd, handler in handlers:
            app.add_handler(CommandHandler(cmd, self._inject_deps(handler)))

        app.add_handler(
            MessageHandler(
                filters.TEXT & ~filters.COMMAND,
                self._inject_deps(message.handle_text_message),
            ),
            group=10,
        )
        app.add_handler(
            MessageHandler(
                filters.Document.ALL, self._inject_deps(message.handle_document)
            ),
            group=10,
        )
        app.add_handler(
            MessageHandler(filters.PHOTO, self._inject_deps(message.handle_photo)),
            group=10,
        )
        app.add_handler(
            CallbackQueryHandler(self._inject_deps(callback.handle_callback_query))
        )

        logger.info("Classic handlers registered (13 commands + full handler set)")

    async def get_bot_commands(self) -> list:  # type: ignore[type-arg]
        """Return bot commands appropriate for current mode."""
        if self.settings.agentic_mode:
            commands = [
                BotCommand("start", "Start the bot"),
                BotCommand("new", "Start a fresh session"),
                BotCommand("status", "Show session status"),
                BotCommand("verbose", "Set output verbosity (0/1/2)"),
                BotCommand("repo", "List repos / switch workspace"),
                BotCommand("voice", "Spoken replies on/off"),
            ]
            if self.settings.enable_project_threads:
                commands.append(BotCommand("sync_threads", "Sync project topics"))
            return commands
        else:
            commands = [
                BotCommand("start", "Start bot and show help"),
                BotCommand("help", "Show available commands"),
                BotCommand("new", "Clear context and start fresh session"),
                BotCommand("continue", "Explicitly continue last session"),
                BotCommand("end", "End current session and clear context"),
                BotCommand("ls", "List files in current directory"),
                BotCommand("cd", "Change directory (resumes project session)"),
                BotCommand("pwd", "Show current directory"),
                BotCommand("projects", "Show all projects"),
                BotCommand("status", "Show session status"),
                BotCommand("export", "Export current session"),
                BotCommand("actions", "Show quick actions"),
                BotCommand("git", "Git repository commands"),
            ]
            if self.settings.enable_project_threads:
                commands.append(BotCommand("sync_threads", "Sync project topics"))
            return commands

    # --- Agentic handlers ---

    async def agentic_start(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Brief welcome, no buttons."""
        user = update.effective_user
        sync_line = ""
        if (
            self.settings.enable_project_threads
            and self.settings.project_threads_mode == "private"
        ):
            if (
                not update.effective_chat
                or getattr(update.effective_chat, "type", "") != "private"
            ):
                await update.message.reply_text(
                    "🚫 <b>Private Topics Mode</b>\n\n"
                    "Use this bot in a private chat and run <code>/start</code> there.",
                    parse_mode="HTML",
                )
                return
            manager = context.bot_data.get("project_threads_manager")
            if manager:
                try:
                    result = await manager.sync_topics(
                        context.bot,
                        chat_id=update.effective_chat.id,
                    )
                    sync_line = (
                        "\n\n🧵 Topics synced"
                        f" (created {result.created}, reused {result.reused})."
                    )
                except PrivateTopicsUnavailableError:
                    await update.message.reply_text(
                        manager.private_topics_unavailable_message(),
                        parse_mode="HTML",
                    )
                    return
                except Exception:
                    sync_line = "\n\n🧵 Topic sync failed. Run /sync_threads to retry."
        current_dir = context.user_data.get(
            "current_directory", self.settings.approved_directory
        )
        dir_display = f"<code>{current_dir}/</code>"

        safe_name = escape_html(user.first_name)
        await update.message.reply_text(
            f"Hi {safe_name}! I'm your AI coding assistant.\n"
            f"Just tell me what you need — I can read, write, and run code.\n\n"
            f"Working in: {dir_display}\n"
            f"Commands: /new (reset) · /status"
            f"{sync_line}",
            parse_mode="HTML",
        )

    async def agentic_new(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Reset session, one-line confirmation."""
        context.user_data["claude_session_id"] = None
        context.user_data["session_started"] = True
        context.user_data["force_new_session"] = True

        await update.message.reply_text("Session reset. What's next?")

    async def agentic_status(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Compact one-line status, no buttons."""
        current_dir = context.user_data.get(
            "current_directory", self.settings.approved_directory
        )
        dir_display = str(current_dir)

        session_id = context.user_data.get("claude_session_id")
        session_status = "active" if session_id else "none"

        # Cost info
        cost_str = ""
        rate_limiter = context.bot_data.get("rate_limiter")
        if rate_limiter:
            try:
                user_status = rate_limiter.get_user_status(update.effective_user.id)
                cost_usage = user_status.get("cost_usage", {})
                current_cost = cost_usage.get("current", 0.0)
                cost_str = f" · Cost: ${current_cost:.2f}"
            except Exception:
                pass

        await update.message.reply_text(
            f"📂 {dir_display} · Session: {session_status}{cost_str}"
        )

    def _get_verbose_level(self, context: ContextTypes.DEFAULT_TYPE) -> int:
        """Return effective verbose level: per-user override or global default."""
        user_override = context.user_data.get("verbose_level")
        if user_override is not None:
            return int(user_override)
        return self.settings.verbose_level

    async def agentic_verbose(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Set output verbosity: /verbose [0|1|2]."""
        args = update.message.text.split()[1:] if update.message.text else []
        if not args:
            current = self._get_verbose_level(context)
            labels = {0: "quiet", 1: "normal", 2: "detailed"}
            await update.message.reply_text(
                f"Verbosity: <b>{current}</b> ({labels.get(current, '?')})\n\n"
                "Usage: <code>/verbose 0|1|2</code>\n"
                "  0 = quiet (final response only)\n"
                "  1 = normal (tools + reasoning)\n"
                "  2 = detailed (tools with inputs + reasoning)",
                parse_mode="HTML",
            )
            return

        try:
            level = int(args[0])
            if level not in (0, 1, 2):
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "Please use: /verbose 0, /verbose 1, or /verbose 2"
            )
            return

        context.user_data["verbose_level"] = level
        labels = {0: "quiet", 1: "normal", 2: "detailed"}
        await update.message.reply_text(
            f"Verbosity set to <b>{level}</b> ({labels[level]})",
            parse_mode="HTML",
        )

    def _format_verbose_progress(
        self,
        activity_log: List[Dict[str, Any]],
        verbose_level: int,
        start_time: float,
    ) -> str:
        """Build the progress message text based on activity so far."""
        if not activity_log:
            return "Working..."

        elapsed = time.time() - start_time
        lines: List[str] = [f"Working... ({elapsed:.0f}s)\n"]

        for entry in activity_log[-15:]:  # Show last 15 entries max
            kind = entry.get("kind", "tool")
            if kind == "text":
                # Claude's intermediate reasoning/commentary
                snippet = entry.get("detail", "")
                if verbose_level >= 2:
                    lines.append(f"\U0001f4ac {snippet}")
                else:
                    # Level 1: one short line
                    lines.append(f"\U0001f4ac {snippet[:80]}")
            else:
                # Tool call
                icon = _tool_icon(entry["name"])
                if verbose_level >= 2 and entry.get("detail"):
                    lines.append(f"{icon} {entry['name']}: {entry['detail']}")
                else:
                    lines.append(f"{icon} {entry['name']}")

        if len(activity_log) > 15:
            lines.insert(1, f"... ({len(activity_log) - 15} earlier entries)\n")

        return "\n".join(lines)

    @staticmethod
    def _summarize_tool_input(tool_name: str, tool_input: Dict[str, Any]) -> str:
        """Return a short summary of tool input for verbose level 2."""
        if not tool_input:
            return ""
        if tool_name in ("Read", "Write", "Edit", "MultiEdit"):
            path = tool_input.get("file_path") or tool_input.get("path", "")
            if path:
                # Show just the filename, not the full path
                return path.rsplit("/", 1)[-1]
        if tool_name in ("Glob", "Grep"):
            pattern = tool_input.get("pattern", "")
            if pattern:
                return pattern[:60]
        if tool_name == "Bash":
            cmd = tool_input.get("command", "")
            if cmd:
                return _redact_secrets(cmd[:100])[:80]
        if tool_name in ("WebFetch", "WebSearch"):
            return (tool_input.get("url", "") or tool_input.get("query", ""))[:60]
        if tool_name == "Task":
            desc = tool_input.get("description", "")
            if desc:
                return desc[:60]
        # Generic: show first key's value
        for v in tool_input.values():
            if isinstance(v, str) and v:
                return v[:60]
        return ""

    @staticmethod
    def _topic_kwargs(message: Any) -> Dict[str, Any]:
        """Arguments that aim a chat action at the message's topic."""
        if message.is_topic_message is True:
            return {"message_thread_id": message.message_thread_id}
        return {}

    @staticmethod
    def _start_typing_heartbeat(
        chat: Any,
        interval: float = 2.0,
        **topic: Any,
    ) -> "asyncio.Task[None]":
        """Start a background typing indicator task.

        Sends typing every *interval* seconds, independently of
        stream events. Cancel the returned task in a ``finally``
        block.
        """

        async def _heartbeat() -> None:
            try:
                while True:
                    await asyncio.sleep(interval)
                    try:
                        await chat.send_action("typing", **topic)
                    except Exception:
                        pass
            except asyncio.CancelledError:
                pass

        return asyncio.create_task(_heartbeat())

    def _make_stream_callback(
        self,
        verbose_level: int,
        progress_msg: Any,
        tool_log: List[Dict[str, Any]],
        start_time: float,
    ) -> Optional[Callable[[StreamUpdate], Any]]:
        """Create a stream callback for verbose progress updates.

        Returns None when verbose_level is 0 (nothing to display).
        Typing indicators are handled by a separate heartbeat task.
        """
        if verbose_level == 0:
            return None

        last_edit_time = [0.0]  # mutable container for closure

        async def _on_stream(update_obj: StreamUpdate) -> None:
            # Capture tool calls
            if update_obj.tool_calls:
                for tc in update_obj.tool_calls:
                    name = tc.get("name", "unknown")
                    detail = self._summarize_tool_input(name, tc.get("input", {}))
                    tool_log.append({"kind": "tool", "name": name, "detail": detail})

            # Capture assistant text (reasoning / commentary)
            if update_obj.type == "assistant" and update_obj.content:
                text = update_obj.content.strip()
                if text and verbose_level >= 1:
                    # Collapse to first meaningful line, cap length
                    first_line = text.split("\n", 1)[0].strip()
                    if first_line:
                        tool_log.append({"kind": "text", "detail": first_line[:120]})

            # Throttle progress message edits to avoid Telegram rate limits
            now = time.time()
            if (now - last_edit_time[0]) >= 2.0 and tool_log:
                last_edit_time[0] = now
                new_text = self._format_verbose_progress(
                    tool_log, verbose_level, start_time
                )
                try:
                    await progress_msg.edit_text(new_text)
                except Exception:
                    pass

        return _on_stream

    async def agentic_text(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Direct Claude passthrough. Simple progress. No suggestions."""
        user_id = update.effective_user.id
        message_text = update.message.text or ""  # filters.TEXT

        logger.info(
            "Agentic text message",
            user_id=user_id,
            message_length=len(message_text),
        )

        await self.run_agentic_turn(update, context, message_text)

    async def agentic_voice_setting(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Show or change the user's spoken replies: /voice [on|off]."""
        assert update.effective_user is not None  # command handlers have one
        assert update.message is not None and update.message.text is not None
        user_id = update.effective_user.id
        args = update.message.text.split()[1:]
        choice = " ".join(args).lower()

        if not args:
            reply, success = await self._voice_state(context, user_id)
        elif choice not in ("on", "off"):
            reply, success = VOICE_USAGE_TEXT, False
        else:
            reply, success = await self._set_voice(context, user_id, choice == "on")

        # Audited first: a change is stored even if the answer cannot be sent.
        audit_logger = context.bot_data.get("audit_logger")
        if audit_logger:
            await audit_logger.log_command(
                user_id=user_id, command="voice", args=args, success=success
            )

        await update.message.reply_text(reply)

    async def _voice_state(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int
    ) -> Tuple[str, bool]:
        """Say whether voice notes get spoken replies, and why not.

        The flag is False if the user's setting could not be read.
        """
        missing = self._voice_missing(context)
        if missing:
            return VOICE_NO_SPEECH_TEXT.format(missing.capitalize()), True
        wanted = await self._voice_wanted(context, user_id)
        read = wanted is not None
        if not self.settings.enable_voice_replies:
            own = {True: "on", False: "off", None: "unreadable"}[wanted]
            return VOICE_HOST_OFF_TEXT.format(own), read
        if not read:
            return VOICE_NOT_READ_TEXT, False
        return VOICE_ON_TEXT if wanted else VOICE_OFF_TEXT, True

    @staticmethod
    def _voice_missing(context: ContextTypes.DEFAULT_TYPE) -> Optional[str]:
        """What is not set up and keeps the bot from speaking, if anything."""
        if context.bot_data.get("transcriber") is None:
            return "voice messages"
        if context.bot_data.get("synthesizer") is None:
            return "spoken replies"
        return None

    async def _set_voice(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, enabled: bool
    ) -> Tuple[str, bool]:
        """Store the choice; confirm it only once it is written.

        It is stored also while the host or a missing key keeps replies silent,
        so it is there when they no longer do.
        """
        try:
            await context.bot_data["storage"].set_voice_replies(user_id, enabled)
        except Exception as e:
            logger.error("Voice setting not saved", error_type=type(e).__name__)
            return VOICE_NOT_SAVED_TEXT, False

        if not enabled:
            return VOICE_SWITCHED_OFF_TEXT, True
        missing = self._voice_missing(context)
        if missing:
            return VOICE_NO_SPEECH_SAVED_TEXT.format(missing), True
        if not self.settings.enable_voice_replies:
            return VOICE_HOST_WINS_TEXT, True
        return VOICE_SWITCHED_ON_TEXT, True

    async def _voice_wanted(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int
    ) -> Optional[bool]:
        """The user's choice, or None when it cannot be read."""
        try:
            wanted = await context.bot_data["storage"].get_voice_replies(user_id)
        except Exception as e:
            logger.warning("Voice setting not read", error_type=type(e).__name__)
            return None
        return bool(wanted)

    async def agentic_voice(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Voice note -> visible transcript -> the same turn as typed text."""
        assert update.effective_user is not None  # message handlers have one
        assert update.message is not None and update.message.voice is not None
        user_id = update.effective_user.id
        message = update.message

        logger.info(
            "Agentic voice message",
            user_id=user_id,
            file_size=update.message.voice.file_size,
        )

        transcriber: Optional[Transcriber] = context.bot_data.get("transcriber")
        if transcriber is None:
            await message.reply_text(
                VOICE_NOT_SET_UP_TEXT, reply_to_message_id=message.message_id
            )
            return

        # Checked here, not in the turn: a refused note must cost nothing.
        if not await self._within_rate_limit(update, context):
            return

        try:
            transcript = await self._transcribe_voice(message, transcriber)
        except TranscriptionError as e:
            logger.warning("Voice transcription failed", user_id=user_id, reason=str(e))
            await message.reply_text(
                VOICE_FAILED_TEXT, reply_to_message_id=message.message_id
            )
            audit_logger = context.bot_data.get("audit_logger")
            if audit_logger:
                await audit_logger.log_command(
                    user_id=user_id, command="voice_message", args=[], success=False
                )
            return

        heard = f"🎤 Heard: {transcript.text}"
        for start in range(0, len(heard), SAFE_MESSAGE_LENGTH):
            await message.reply_text(
                heard[start : start + SAFE_MESSAGE_LENGTH],
                reply_to_message_id=message.message_id if start == 0 else None,
            )

        # Decided once, so the marker matches what happens to the answer.
        synthesizer = await self._reply_synthesizer(context, user_id)
        marker = voice_marker(
            transcript.language,
            self.settings.voice_expected_languages or [],
            read_aloud=synthesizer is not None,
        )
        prompt = f"{marker}\n{transcript.text}"
        if message.caption:
            prompt += f"\n\nCaption: {message.caption}"

        answer = await self.run_agentic_turn(
            update,
            context,
            prompt,
            audit_command="voice_message",
            rate_limit_checked=True,
        )
        if synthesizer is not None and answer is not None:
            await self._speak(message, answer, synthesizer)

    async def _reply_synthesizer(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int
    ) -> Optional[Synthesizer]:
        """Return what speaks the answer to a voice note, or None for text only.

        Text only also when the user's choice cannot be read: a lost "off" must
        not make the bot speak.
        """
        if not self.settings.enable_voice_replies:
            return None
        if not await self._voice_wanted(context, user_id):
            return None
        return context.bot_data.get("synthesizer")

    async def _speak(
        self, message: Message, answer: str, synthesizer: Synthesizer
    ) -> None:
        """Send Claude's answer as a voice message; a failure adds one line.

        Only the error type is logged: errors can carry the reply, the
        provider's response or a URL with the bot token.
        """
        text = remove_secrets(answer)
        if not text.strip():
            return

        try:
            async with self._chat_action(message, ChatAction.RECORD_VOICE):
                audio = await synthesizer.synthesize(text)
                await message.reply_voice(
                    audio,
                    filename="reply.mp3",
                    duration=mp3_duration(audio),
                    reply_to_message_id=message.message_id,
                    write_timeout=VOICE_UPLOAD_TIMEOUT_SECONDS,
                    read_timeout=VOICE_UPLOAD_TIMEOUT_SECONDS,
                )
            return
        except SpeechError as e:
            reason, notice = str(e), VOICE_REPLY_FAILED_TEXT
        except BadRequest as e:  # before TimedOut: both are NetworkErrors
            reason, notice = "Telegram refused the upload", VOICE_REPLY_FAILED_TEXT
            if any(known in e.message.lower() for known in _VOICE_BLOCKED_ERRORS):
                reason, notice = "blocked by privacy", VOICE_REPLY_BLOCKED_TEXT
        except TimedOut:
            reason, notice = "upload timed out", VOICE_REPLY_TIMED_OUT_TEXT
        except Exception as e:
            reason, notice = f"failed: {type(e).__name__}", VOICE_REPLY_FAILED_TEXT

        logger.warning("Voice reply failed", reason=reason)
        try:
            await message.reply_text(notice, reply_to_message_id=message.message_id)
        except Exception as e:
            logger.warning("Voice notice not sent", error_type=type(e).__name__)

    @staticmethod
    @asynccontextmanager
    async def _chat_action(message: Message, action: str) -> AsyncIterator[None]:
        """Keep a chat action visible, in the message's topic, during the block."""

        async def _show() -> None:
            try:
                # Unlike chat.send_action, this lands in the right topic.
                await message.reply_chat_action(action)
            except Exception:
                pass

        async def _keep_showing() -> None:
            while True:
                await asyncio.sleep(4)
                await _show()

        await _show()
        heartbeat = asyncio.create_task(_keep_showing())
        try:
            yield
        finally:
            heartbeat.cancel()

    async def _transcribe_voice(
        self, message: Message, transcriber: Transcriber
    ) -> Transcript:
        """Download and transcribe a voice note, showing activity meanwhile.

        The audio is only held in memory. Every failure is raised as a
        TranscriptionError: the download URL contains the bot token, so no
        error text from Telegram or a provider is passed on.
        """
        voice = message.voice
        assert voice is not None

        if voice.file_size and voice.file_size > FileSizeLimit.FILESIZE_DOWNLOAD:
            raise TranscriptionError("voice note exceeds the download limit")

        try:
            async with self._chat_action(message, ChatAction.TYPING):
                file = await voice.get_file()
                audio = bytes(await file.download_as_bytearray())
                # The size on the message is optional; this one is real.
                if len(audio) > FileSizeLimit.FILESIZE_DOWNLOAD:
                    raise TranscriptionError("voice note exceeds the download limit")
                return await transcriber.transcribe(audio)
        except TranscriptionError:
            raise
        except BadRequest as e:
            reason = (
                "voice note exceeds the download limit"
                if "file is too big" in e.message.lower()
                else "Telegram refused the download"
            )
            raise TranscriptionError(reason) from None
        except Exception as e:
            raise TranscriptionError(f"failed: {type(e).__name__}") from None

    async def _within_rate_limit(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> bool:
        """Charge one turn to the user's limits; tell them if it is refused."""
        assert update.effective_user is not None and update.message is not None
        rate_limiter = context.bot_data.get("rate_limiter")
        if rate_limiter:
            allowed, limit_message = await rate_limiter.check_rate_limit(
                update.effective_user.id, 0.001
            )
            if not allowed:
                await update.message.reply_text(f"⏱️ {limit_message}")
                return False
        return True

    async def run_agentic_turn(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        prompt: str,
        *,
        audit_command: str = "text_message",
        rate_limit_checked: bool = False,
    ) -> Optional[str]:
        """Run one Claude turn for a message: reply to it and record it.

        Returns Claude's unformatted answer, or None when the turn produced
        none; the user has then already been told why. A caller that already
        charged the rate limit, before doing paid work, sets
        ``rate_limit_checked``.
        """
        assert update.effective_user is not None  # message handlers have one
        user_id = update.effective_user.id

        if not rate_limit_checked and not await self._within_rate_limit(
            update, context
        ):
            return None

        chat = update.message.chat
        topic = self._topic_kwargs(update.message)
        await chat.send_action("typing", **topic)

        verbose_level = self._get_verbose_level(context)
        progress_msg = await update.message.reply_text("Working...")

        claude_integration = context.bot_data.get("claude_integration")
        if not claude_integration:
            await progress_msg.edit_text(
                "Claude integration not available. Check configuration."
            )
            return None

        current_dir = context.user_data.get(
            "current_directory", self.settings.approved_directory
        )
        session_id = context.user_data.get("claude_session_id")

        # Check if /new was used — skip auto-resume for this first message.
        # Flag is only cleared after a successful run so retries keep the intent.
        force_new = bool(context.user_data.get("force_new_session"))

        # --- Verbose progress tracking via stream callback ---
        tool_log: List[Dict[str, Any]] = []
        start_time = time.time()
        on_stream = self._make_stream_callback(
            verbose_level, progress_msg, tool_log, start_time
        )

        # Independent typing heartbeat — stays alive even with no stream events
        heartbeat = self._start_typing_heartbeat(chat, TYPING_INTERVAL_SECONDS, **topic)

        success = True
        answer: Optional[str] = None
        try:
            claude_response = await claude_integration.run_command(
                prompt=prompt,
                working_directory=current_dir,
                user_id=user_id,
                session_id=session_id,
                on_stream=on_stream,
                force_new=force_new,
            )

            # New session created successfully — clear the one-shot flag
            if force_new:
                context.user_data["force_new_session"] = False

            context.user_data["claude_session_id"] = claude_response.session_id

            # Track directory changes
            from .handlers.message import _update_working_directory_from_claude_response

            _update_working_directory_from_claude_response(
                claude_response, context, self.settings, user_id
            )

            # Store interaction
            storage = context.bot_data.get("storage")
            if storage:
                try:
                    await storage.save_claude_interaction(
                        user_id=user_id,
                        session_id=claude_response.session_id,
                        prompt=prompt,
                        response=claude_response,
                        ip_address=None,
                    )
                except Exception as e:
                    logger.warning("Failed to log interaction", error=str(e))

            # Format response (no reply_markup — strip keyboards)
            from .utils.formatting import ResponseFormatter

            formatter = ResponseFormatter(self.settings)
            formatted_messages = formatter.format_claude_response(
                claude_response.content
            )

            # An error response carries the bot's explanation, not an answer
            if not claude_response.is_error:
                answer = claude_response.content

        except ClaudeToolValidationError as e:
            success = False
            logger.error("Tool validation error", error=str(e), user_id=user_id)
            from .utils.formatting import FormattedMessage

            formatted_messages = [FormattedMessage(error_text(e), parse_mode="HTML")]

        except Exception as e:
            success = False
            logger.error("Claude integration failed", error=str(e), user_id=user_id)
            from .handlers.message import _format_error_message
            from .utils.formatting import FormattedMessage

            formatted_messages = [
                FormattedMessage(_format_error_message(e), parse_mode="HTML")
            ]
        finally:
            heartbeat.cancel()

        await progress_msg.delete()

        for i, message in enumerate(formatted_messages):
            if not message.text or not message.text.strip():
                continue
            try:
                await update.message.reply_text(
                    message.text,
                    parse_mode=message.parse_mode,
                    reply_markup=None,  # No keyboards in agentic mode
                    reply_to_message_id=(update.message.message_id if i == 0 else None),
                )
                if i < len(formatted_messages) - 1:
                    await asyncio.sleep(0.5)
            except Exception as send_err:
                logger.warning(
                    "Failed to send HTML response, retrying as plain text",
                    error=str(send_err),
                    message_index=i,
                )
                try:
                    await update.message.reply_text(
                        message.text,
                        reply_markup=None,
                        reply_to_message_id=(
                            update.message.message_id if i == 0 else None
                        ),
                    )
                except Exception as plain_err:
                    await update.message.reply_text(
                        f"Failed to deliver response "
                        f"(Telegram error: {error_text(plain_err)[:150]}). "
                        f"Please try again.",
                        reply_to_message_id=(
                            update.message.message_id if i == 0 else None
                        ),
                    )

        # Audit log
        audit_logger = context.bot_data.get("audit_logger")
        if audit_logger:
            await audit_logger.log_command(
                user_id=user_id,
                command=audit_command,
                args=[prompt[:100]],
                success=success,
            )

        return answer

    async def agentic_document(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Process file upload -> Claude, minimal chrome."""
        user_id = update.effective_user.id
        document = update.message.document

        logger.info(
            "Agentic document upload",
            user_id=user_id,
            filename=document.file_name,
        )

        # Security validation
        security_validator = context.bot_data.get("security_validator")
        if security_validator:
            valid, error = security_validator.validate_filename(document.file_name)
            if not valid:
                await update.message.reply_text(f"File rejected: {error}")
                return

        # Size check. The stated size is optional and unverified, so the limit
        # also applies to what is downloaded.
        max_size = 10 * 1024 * 1024
        file_size = document.file_size
        file_bytes = bytearray()
        if file_size is None or file_size <= max_size:
            try:
                file = await document.get_file()
                file_bytes = await file.download_as_bytearray()
            except Exception as e:
                logger.warning("Document download failed", error_type=type(e).__name__)
                await update.message.reply_text("Could not download the file.")
                return
            file_size = len(file_bytes)
        if file_size > max_size:
            await update.message.reply_text(
                f"File too large ({file_size / 1024 / 1024:.1f}MB). Max: 10MB."
            )
            return

        chat = update.message.chat
        await chat.send_action("typing")
        progress_msg = await update.message.reply_text("Working...")

        # Try enhanced file handler, fall back to basic
        features = context.bot_data.get("features")
        file_handler = features.get_file_handler() if features else None
        prompt: Optional[str] = None

        if file_handler:
            try:
                processed_file = await file_handler.handle_document_upload(
                    document,
                    user_id,
                    update.message.caption or "Please review this file:",
                    content=file_bytes,
                )
                prompt = processed_file.prompt
            except Exception:
                file_handler = None

        if not file_handler:
            try:
                content = file_bytes.decode("utf-8")
                if len(content) > 50000:
                    content = content[:50000] + "\n... (truncated)"
                caption = update.message.caption or "Please review this file:"
                prompt = (
                    f"{caption}\n\n**File:** `{document.file_name}`\n\n"
                    f"```\n{content}\n```"
                )
            except UnicodeDecodeError:
                await progress_msg.edit_text(
                    "Unsupported file format. Must be text-based (UTF-8)."
                )
                return

        # Process with Claude
        claude_integration = context.bot_data.get("claude_integration")
        if not claude_integration:
            await progress_msg.edit_text(
                "Claude integration not available. Check configuration."
            )
            return

        current_dir = context.user_data.get(
            "current_directory", self.settings.approved_directory
        )
        session_id = context.user_data.get("claude_session_id")

        # Check if /new was used — skip auto-resume for this first message.
        # Flag is only cleared after a successful run so retries keep the intent.
        force_new = bool(context.user_data.get("force_new_session"))

        verbose_level = self._get_verbose_level(context)
        tool_log: List[Dict[str, Any]] = []
        on_stream = self._make_stream_callback(
            verbose_level, progress_msg, tool_log, time.time()
        )

        heartbeat = self._start_typing_heartbeat(chat)
        try:
            claude_response = await claude_integration.run_command(
                prompt=prompt,
                working_directory=current_dir,
                user_id=user_id,
                session_id=session_id,
                on_stream=on_stream,
                force_new=force_new,
            )

            if force_new:
                context.user_data["force_new_session"] = False

            context.user_data["claude_session_id"] = claude_response.session_id

            from .handlers.message import _update_working_directory_from_claude_response

            _update_working_directory_from_claude_response(
                claude_response, context, self.settings, user_id
            )

            from .utils.formatting import ResponseFormatter

            formatter = ResponseFormatter(self.settings)
            formatted_messages = formatter.format_claude_response(
                claude_response.content
            )

            await progress_msg.delete()

            for i, message in enumerate(formatted_messages):
                await update.message.reply_text(
                    message.text,
                    parse_mode=message.parse_mode,
                    reply_markup=None,
                    reply_to_message_id=(update.message.message_id if i == 0 else None),
                )
                if i < len(formatted_messages) - 1:
                    await asyncio.sleep(0.5)

        except Exception as e:
            from .handlers.message import _format_error_message

            await progress_msg.edit_text(_format_error_message(e), parse_mode="HTML")
            logger.error("Claude file processing failed", error=str(e), user_id=user_id)
        finally:
            heartbeat.cancel()

    async def agentic_photo(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Process photo -> Claude, minimal chrome."""
        user_id = update.effective_user.id

        features = context.bot_data.get("features")
        image_handler = features.get_image_handler() if features else None

        if not image_handler:
            await update.message.reply_text("Photo processing is not available.")
            return

        chat = update.message.chat
        await chat.send_action("typing")
        progress_msg = await update.message.reply_text("Working...")

        # Download errors can quote the file URL, which holds the bot token.
        try:
            photo = update.message.photo[-1]
            processed_image = await image_handler.process_image(
                photo, update.message.caption
            )
        except ImageTooLargeError:
            await progress_msg.edit_text(f"Image too large (max {MAX_FILE_SIZE_MB}MB).")
            return
        except Exception as e:
            logger.error(
                "Photo download failed", error_type=type(e).__name__, user_id=user_id
            )
            await progress_msg.edit_text("Could not download or process the image.")
            return

        try:
            claude_integration = context.bot_data.get("claude_integration")
            if not claude_integration:
                await progress_msg.edit_text(
                    "Claude integration not available. Check configuration."
                )
                return

            current_dir = context.user_data.get(
                "current_directory", self.settings.approved_directory
            )
            session_id = context.user_data.get("claude_session_id")

            # Check if /new was used — skip auto-resume for this first message.
            # Flag is only cleared after a successful run so retries keep the intent.
            force_new = bool(context.user_data.get("force_new_session"))

            verbose_level = self._get_verbose_level(context)
            tool_log: List[Dict[str, Any]] = []
            on_stream = self._make_stream_callback(
                verbose_level, progress_msg, tool_log, time.time()
            )

            heartbeat = self._start_typing_heartbeat(chat)
            try:
                claude_response = await claude_integration.run_command(
                    prompt=processed_image.prompt,
                    working_directory=current_dir,
                    user_id=user_id,
                    session_id=session_id,
                    on_stream=on_stream,
                    force_new=force_new,
                )
            finally:
                heartbeat.cancel()

            if force_new:
                context.user_data["force_new_session"] = False

            context.user_data["claude_session_id"] = claude_response.session_id

            from .utils.formatting import ResponseFormatter

            formatter = ResponseFormatter(self.settings)
            formatted_messages = formatter.format_claude_response(
                claude_response.content
            )

            await progress_msg.delete()

            for i, message in enumerate(formatted_messages):
                await update.message.reply_text(
                    message.text,
                    parse_mode=message.parse_mode,
                    reply_markup=None,
                    reply_to_message_id=(update.message.message_id if i == 0 else None),
                )
                if i < len(formatted_messages) - 1:
                    await asyncio.sleep(0.5)

        except Exception as e:
            from .handlers.message import _format_error_message

            await progress_msg.edit_text(_format_error_message(e), parse_mode="HTML")
            logger.error(
                "Claude photo processing failed", error=str(e), user_id=user_id
            )

    def _target_directory(self, target_name: str) -> Optional[Path]:
        """Return an existing target directory, enforcing opt-in containment."""
        target_path = self.settings.approved_directory / target_name
        if not self.settings.restrict_working_directory:
            return target_path if target_path.is_dir() else None

        requested_path = Path(target_name)
        if requested_path.is_absolute() or ".." in requested_path.parts:
            return None
        try:
            base = self.settings.approved_directory.resolve()
            target_path = target_path.resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if not self._is_within(target_path, base):
            return None
        return target_path if target_path.is_dir() else None

    async def agentic_repo(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """List repos in workspace or switch to one.

        /repo          — list subdirectories with git indicators
        /repo <name>   — switch to that directory, resume session if available
        """
        args = update.message.text.split()[1:] if update.message.text else []
        base = self.settings.approved_directory
        current_dir = context.user_data.get("current_directory", base)

        if args:
            # Switch to named repo
            target_name = args[0]
            target_path = self._target_directory(target_name)
            if target_path is None:
                await update.message.reply_text(
                    f"Directory not found: <code>{escape_html(target_name)}</code>",
                    parse_mode="HTML",
                )
                return

            context.user_data["current_directory"] = target_path

            # Try to find a resumable session
            claude_integration = context.bot_data.get("claude_integration")
            session_id = None
            if claude_integration:
                existing = await claude_integration._find_resumable_session(
                    update.effective_user.id, target_path
                )
                if existing:
                    session_id = existing.session_id
            context.user_data["claude_session_id"] = session_id

            is_git = (target_path / ".git").is_dir()
            git_badge = " (git)" if is_git else ""
            session_badge = " · session resumed" if session_id else ""

            await update.message.reply_text(
                f"Switched to <code>{escape_html(target_name)}/</code>"
                f"{git_badge}{session_badge}",
                parse_mode="HTML",
            )
            return

        # No args — list repos
        try:
            entries = sorted(
                [
                    d
                    for d in base.iterdir()
                    if d.is_dir() and not d.name.startswith(".")
                ],
                key=lambda d: d.name,
            )
        except OSError as e:
            await update.message.reply_text(f"Error reading workspace: {error_text(e)}")
            return

        if not entries:
            await update.message.reply_text(
                f"No repos in <code>{escape_html(str(base))}</code>.\n"
                'Clone one by telling me, e.g. <i>"clone org/repo"</i>.',
                parse_mode="HTML",
            )
            return

        lines: List[str] = []
        keyboard_rows: List[list] = []  # type: ignore[type-arg]
        current_name = current_dir.name if current_dir != base else None

        for d in entries:
            is_git = (d / ".git").is_dir()
            icon = "\U0001f4e6" if is_git else "\U0001f4c1"
            marker = " \u25c0" if d.name == current_name else ""
            lines.append(f"{icon} <code>{escape_html(d.name)}/</code>{marker}")

        # Build inline keyboard (2 per row)
        for i in range(0, len(entries), 2):
            row = []
            for j in range(2):
                if i + j < len(entries):
                    name = entries[i + j].name
                    row.append(InlineKeyboardButton(name, callback_data=f"cd:{name}"))
            keyboard_rows.append(row)

        reply_markup = InlineKeyboardMarkup(keyboard_rows)

        await update.message.reply_text(
            "<b>Repos</b>\n\n" + "\n".join(lines),
            parse_mode="HTML",
            reply_markup=reply_markup,
        )

    async def _agentic_callback(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """Handle cd: callbacks — switch directory and resume session if available."""
        query = update.callback_query
        await query.answer()

        data = query.data
        _, project_name = data.split(":", 1)

        new_path = self._target_directory(project_name)

        if new_path is None:
            await query.edit_message_text(
                f"Directory not found: <code>{escape_html(project_name)}</code>",
                parse_mode="HTML",
            )
            return

        context.user_data["current_directory"] = new_path

        # Look for a resumable session instead of always clearing
        claude_integration = context.bot_data.get("claude_integration")
        session_id = None
        if claude_integration:
            existing = await claude_integration._find_resumable_session(
                query.from_user.id, new_path
            )
            if existing:
                session_id = existing.session_id
        context.user_data["claude_session_id"] = session_id

        is_git = (new_path / ".git").is_dir()
        git_badge = " (git)" if is_git else ""
        session_badge = " · session resumed" if session_id else ""

        await query.edit_message_text(
            f"Switched to <code>{escape_html(project_name)}/</code>"
            f"{git_badge}{session_badge}",
            parse_mode="HTML",
        )

        # Audit log
        audit_logger = context.bot_data.get("audit_logger")
        if audit_logger:
            await audit_logger.log_command(
                user_id=query.from_user.id,
                command="cd",
                args=[project_name],
                success=True,
            )
