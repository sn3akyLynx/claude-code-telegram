"""Configuration management using Pydantic Settings.

Features:
- Environment variable loading
- Type validation
- Default values
- Computed properties
- Environment-specific settings
"""

import ipaddress
import json
import os
import re
from pathlib import Path
from typing import Any, List, Literal, Optional

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.utils.constants import (
    DEFAULT_CLAUDE_MAX_COST_PER_USER,
    DEFAULT_CLAUDE_MAX_TURNS,
    DEFAULT_CLAUDE_TIMEOUT_SECONDS,
    DEFAULT_DATABASE_URL,
    DEFAULT_MAX_SESSIONS_PER_USER,
    DEFAULT_RATE_LIMIT_BURST,
    DEFAULT_RATE_LIMIT_REQUESTS,
    DEFAULT_RATE_LIMIT_WINDOW,
    DEFAULT_SESSION_TIMEOUT_HOURS,
    DEFAULT_VOICE_EXPECTED_LANGUAGES,
    DEFAULT_VOICE_INSTRUCTION,
    DEFAULT_VOICE_SPEECH_MODEL,
    DEFAULT_VOICE_SPEECH_VOICE,
    DEFAULT_VOICE_TRANSCRIPTION_MODELS,
    VOICE_PROVIDERS,
)
from src.utils.languages import language_name


def _is_repetition(value: str) -> bool:
    """Whether ``value`` repeats a unit of at most half its length.

    The last repeat may be cut short, and case is ignored. A random token does
    not have this shape.
    """
    text = value.lower()
    return any(text[n:] == text[:-n] for n in range(1, len(text) // 2 + 1))


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Bot settings
    telegram_bot_token: SecretStr = Field(
        ..., description="Telegram bot token from BotFather"
    )
    telegram_bot_username: str = Field(..., description="Bot username without @")

    # Security
    approved_directory: Path = Field(..., description="Base directory for projects")
    allowed_users: Optional[List[int]] = Field(
        None, description="Allowed Telegram user IDs"
    )
    enable_token_auth: bool = Field(
        False, description="Enable token-based authentication"
    )
    auth_token_secret: Optional[SecretStr] = Field(
        None, description="Secret for auth tokens"
    )

    # Security relaxation (for trusted environments)
    disable_security_patterns: bool = Field(
        False,
        description=(
            "Disable dangerous pattern validation (pipes, redirections, etc.)"
        ),
    )
    disable_tool_validation: bool = Field(
        False,
        description="Allow all Claude tools by bypassing tool validation checks",
    )
    tool_validation_mode: Literal["observe", "enforce"] = Field(
        "observe",
        description=(
            "observe: validate tool calls after dispatch and report violations; "
            "enforce: also block disallowed tool calls before execution"
        ),
    )
    restrict_working_directory: bool = Field(
        False,
        description="Contain agentic working-directory selection to approved directory",
    )

    # Claude settings
    claude_binary_path: Optional[str] = Field(
        None, description="Path to Claude CLI binary (deprecated)"
    )
    claude_cli_path: Optional[str] = Field(
        None, description="Path to Claude CLI executable"
    )
    anthropic_api_key: Optional[SecretStr] = Field(
        None,
        description="Anthropic API key for SDK (optional if CLI logged in)",
    )
    claude_model: str = Field(
        "claude-3-5-sonnet-20241022", description="Claude model to use"
    )
    claude_max_turns: int = Field(
        DEFAULT_CLAUDE_MAX_TURNS, description="Max conversation turns"
    )
    claude_timeout_seconds: int = Field(
        DEFAULT_CLAUDE_TIMEOUT_SECONDS, description="Claude timeout"
    )
    claude_max_cost_per_user: float = Field(
        DEFAULT_CLAUDE_MAX_COST_PER_USER, description="Max cost per user"
    )
    # NOTE: When changing this list, also update docs/tools.md,
    # docs/configuration.md, .env.example,
    # src/claude/facade.py (_get_admin_instructions),
    # and src/bot/orchestrator.py (_TOOL_ICONS).
    claude_allowed_tools: Optional[List[str]] = Field(
        default=[
            "Read",
            "Write",
            "Edit",
            "Bash",
            "Glob",
            "Grep",
            "LS",
            "Task",
            "TaskOutput",
            "MultiEdit",
            "NotebookRead",
            "NotebookEdit",
            "WebFetch",
            "TodoRead",
            "TodoWrite",
            "WebSearch",
        ],
        description="List of allowed Claude tools",
    )
    claude_disallowed_tools: Optional[List[str]] = Field(
        default=[],
        description="List of explicitly disallowed Claude tools/commands",
    )

    # Sandbox settings
    sandbox_enabled: bool = Field(
        True,
        description="Enable OS-level bash sandboxing for approved dir",
    )
    sandbox_excluded_commands: Optional[List[str]] = Field(
        default=["git", "npm", "pip", "poetry", "make", "docker"],
        description="Commands that run outside the sandbox (need system access)",
    )

    # Rate limiting
    rate_limit_requests: int = Field(
        DEFAULT_RATE_LIMIT_REQUESTS, description="Requests per window"
    )
    rate_limit_window: int = Field(
        DEFAULT_RATE_LIMIT_WINDOW, description="Rate limit window seconds"
    )
    rate_limit_burst: int = Field(
        DEFAULT_RATE_LIMIT_BURST, description="Burst capacity"
    )

    # Storage
    database_url: str = Field(
        DEFAULT_DATABASE_URL, description="Database connection URL"
    )
    session_timeout_hours: int = Field(
        DEFAULT_SESSION_TIMEOUT_HOURS, description="Session timeout"
    )
    session_timeout_minutes: int = Field(
        default=120,
        description="Session timeout in minutes",
        ge=10,
        le=1440,  # Max 24 hours
    )
    max_sessions_per_user: int = Field(
        DEFAULT_MAX_SESSIONS_PER_USER, description="Max concurrent sessions"
    )

    # Features
    enable_mcp: bool = Field(False, description="Enable Model Context Protocol")
    mcp_config_path: Optional[Path] = Field(
        None, description="MCP configuration file path"
    )
    enable_git_integration: bool = Field(True, description="Enable git commands")
    enable_file_uploads: bool = Field(True, description="Enable file upload handling")
    enable_quick_actions: bool = Field(True, description="Enable quick action buttons")
    agentic_mode: bool = Field(
        True,
        description="Conversational agentic mode (default) vs classic command mode",
    )

    # Output verbosity (0=quiet, 1=normal, 2=detailed)
    verbose_level: int = Field(
        1,
        description=(
            "Bot output verbosity: 0=quiet (final response only), "
            "1=normal (tool names + reasoning), "
            "2=detailed (tool inputs + longer reasoning)"
        ),
        ge=0,
        le=2,
    )

    # Voice (agentic mode)
    openrouter_api_key: Optional[SecretStr] = Field(
        None,
        description="OpenRouter API key, for voice notes and spoken replies",
    )
    voice_provider: str = Field(
        "openrouter",
        description="Who transcribes voice notes: openrouter, mistral, openai or local",
    )
    mistral_api_key: Optional[SecretStr] = Field(
        None, description="Mistral API key, for VOICE_PROVIDER=mistral"
    )
    openai_api_key: Optional[SecretStr] = Field(
        None, description="OpenAI API key, for VOICE_PROVIDER=openai"
    )
    voice_transcription_model: Optional[str] = Field(
        None,
        description="Speech-to-text model; unset means the provider's default",
    )
    whisper_cpp_binary_path: Optional[str] = Field(
        None,
        description="whisper.cpp program for VOICE_PROVIDER=local (whisper-cli)",
    )
    whisper_cpp_model_path: Optional[str] = Field(
        None,
        description="whisper.cpp model: a file path, or a name such as base",
    )
    enable_voice_replies: bool = Field(
        True, description="Answer voice notes with a voice message as well"
    )
    voice_speech_model: str = Field(
        DEFAULT_VOICE_SPEECH_MODEL,
        description="OpenRouter text-to-speech model for voice replies",
    )
    voice_speech_voice: str = Field(
        DEFAULT_VOICE_SPEECH_VOICE,
        description="Voice of the text-to-speech model",
    )
    voice_expected_languages: Optional[List[str]] = Field(
        default=list(DEFAULT_VOICE_EXPECTED_LANGUAGES),
        description="Languages the voice marker may name",
    )
    voice_instruction: str = Field(
        DEFAULT_VOICE_INSTRUCTION,
        description="Text about voice notes added to the agentic system prompt",
    )

    # Monitoring
    log_level: str = Field("INFO", description="Logging level")
    enable_telemetry: bool = Field(False, description="Enable anonymous telemetry")
    sentry_dsn: Optional[str] = Field(None, description="Sentry DSN for error tracking")

    # Development
    debug: bool = Field(False, description="Enable debug mode")
    development_mode: bool = Field(False, description="Enable development features")

    # Webhook settings (optional)
    webhook_url: Optional[str] = Field(None, description="Webhook URL for bot")
    webhook_listen: str = Field(
        "127.0.0.1", description="Host/interface for the Telegram webhook listener"
    )
    webhook_allow_non_loopback: bool = Field(
        False,
        description="Explicitly allow a non-loopback Telegram webhook listener",
    )
    webhook_port: int = Field(8443, description="Webhook port")
    webhook_path: str = Field("/webhook", description="Webhook path")
    webhook_secret_token: Optional[SecretStr] = Field(
        None, description="Random secret used to authenticate Telegram webhook requests"
    )

    # Agentic platform settings
    enable_api_server: bool = Field(False, description="Enable FastAPI webhook server")
    api_server_port: int = Field(8080, description="Webhook API server port")
    enable_scheduler: bool = Field(False, description="Enable job scheduler")
    github_webhook_secret: Optional[str] = Field(
        None, description="GitHub webhook HMAC secret"
    )
    webhook_api_secret: Optional[str] = Field(
        None, description="Shared secret for generic webhook providers"
    )
    notification_chat_ids: Optional[List[int]] = Field(
        None, description="Default Telegram chat IDs for proactive notifications"
    )
    enable_project_threads: bool = Field(
        False,
        description="Enable strict routing by Telegram forum project threads",
    )
    project_threads_mode: Literal["private", "group"] = Field(
        "private",
        description="Project thread mode: private chat topics or group forum topics",
    )
    project_threads_chat_id: Optional[int] = Field(
        None, description="Telegram forum chat ID where project topics are managed"
    )
    projects_config_path: Optional[Path] = Field(
        None, description="Path to YAML project registry for thread mode"
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # Startup errors are logged, and inputs include secrets.
        hide_input_in_errors=True,
    )

    @field_validator("tool_validation_mode", mode="before")
    @classmethod
    def normalize_tool_validation_mode(cls, v: Any) -> Any:
        """Accept any casing/whitespace for the tool validation mode."""
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("allowed_users", "notification_chat_ids", mode="before")
    @classmethod
    def parse_int_list(cls, v: Any) -> Optional[List[int]]:
        """Parse comma-separated integer lists."""
        if v is None:
            return None
        if isinstance(v, int):
            return [v]
        if isinstance(v, str):
            return [int(uid.strip()) for uid in v.split(",") if uid.strip()]
        if isinstance(v, list):
            return [int(uid) for uid in v]
        return v  # type: ignore[no-any-return]

    @field_validator("claude_allowed_tools", mode="before")
    @classmethod
    def parse_claude_allowed_tools(cls, v: Any) -> Optional[List[str]]:
        """Parse comma-separated tool names."""
        if v is None:
            return None
        if isinstance(v, str):
            return [tool.strip() for tool in v.split(",") if tool.strip()]
        if isinstance(v, list):
            return [str(tool) for tool in v]
        return v  # type: ignore[no-any-return]

    @field_validator("voice_expected_languages", mode="before")
    @classmethod
    def parse_voice_expected_languages(cls, v: Any) -> List[str]:
        """Parse comma-separated language names or codes into English names."""
        items = v.split(",") if isinstance(v, str) else v or []
        items = [str(item).strip() for item in items if str(item).strip()]
        names = []
        for item in items or DEFAULT_VOICE_EXPECTED_LANGUAGES:
            name = language_name(item)
            if name is None:
                raise ValueError(
                    f"VOICE_EXPECTED_LANGUAGES: unknown language {item!r}; "
                    "use comma-separated English names or ISO 639 codes, "
                    "such as Norwegian,English"
                )
            names.append(name)
        return names

    @field_validator("voice_provider", mode="before")
    @classmethod
    def validate_voice_provider(cls, v: Any) -> str:
        """Normalize the provider name; blank means the default."""
        provider = str(v or "").strip().lower() or "openrouter"
        if provider not in VOICE_PROVIDERS:
            raise ValueError(
                f"VOICE_PROVIDER must be one of {', '.join(VOICE_PROVIDERS)}"
            )
        return provider

    @field_validator(
        "voice_transcription_model",
        "whisper_cpp_binary_path",
        "whisper_cpp_model_path",
        "voice_speech_model",
        "voice_speech_voice",
        "voice_instruction",
        mode="before",
    )
    @classmethod
    def default_blank_voice_text(cls, v: Any, info: Any) -> Any:
        """Treat a blank value as unset."""
        if v is None or (isinstance(v, str) and not v.strip()):
            return cls.model_fields[info.field_name].default
        return v

    @field_validator("approved_directory")
    @classmethod
    def validate_approved_directory(cls, v: Any) -> Path:
        """Ensure approved directory exists and is absolute."""
        if isinstance(v, str):
            v = Path(v)

        path = v.resolve()
        if not path.exists():
            raise ValueError(f"Approved directory does not exist: {path}")
        if not path.is_dir():
            raise ValueError(f"Approved directory is not a directory: {path}")
        return path  # type: ignore[no-any-return]

    @field_validator("mcp_config_path", mode="before")
    @classmethod
    def validate_mcp_config(cls, v: Any, info: Any) -> Optional[Path]:
        """Validate MCP configuration path if MCP is enabled."""
        if not v:
            return v  # type: ignore[no-any-return]
        if isinstance(v, str):
            v = Path(v)
        if not v.exists():
            raise ValueError(f"MCP config file does not exist: {v}")
        # Validate that the file contains valid JSON with mcpServers
        try:
            with open(v) as f:
                config_data = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"MCP config file is not valid JSON: {e}")
        if not isinstance(config_data, dict):
            raise ValueError("MCP config file must contain a JSON object")
        if "mcpServers" not in config_data:
            raise ValueError(
                "MCP config file must contain a 'mcpServers' key. "
                'Format: {"mcpServers": {"name": {"command": ...}}}'
            )
        if not isinstance(config_data["mcpServers"], dict):
            raise ValueError(
                "'mcpServers' must be an object mapping server names to configurations"
            )
        if not config_data["mcpServers"]:
            raise ValueError(
                "'mcpServers' must contain at least one server configuration"
            )
        return v  # type: ignore[no-any-return]

    @field_validator("projects_config_path", mode="before")
    @classmethod
    def validate_projects_config_path(cls, v: Any) -> Optional[Path]:
        """Validate projects config path if provided."""
        if not v:
            return None
        if isinstance(v, str):
            value = v.strip()
            if not value:
                return None
            v = Path(value)
        if not v.exists():
            raise ValueError(f"Projects config file does not exist: {v}")
        if not v.is_file():
            raise ValueError(f"Projects config path is not a file: {v}")
        return v  # type: ignore[no-any-return]

    @field_validator("project_threads_mode", mode="before")
    @classmethod
    def validate_project_threads_mode(cls, v: Any) -> str:
        """Validate project thread mode."""
        if v is None:
            return "private"
        mode = str(v).strip().lower()
        if mode not in {"private", "group"}:
            raise ValueError("project_threads_mode must be one of ['private', 'group']")
        return mode

    @field_validator("project_threads_chat_id", mode="before")
    @classmethod
    def validate_project_threads_chat_id(cls, v: Any) -> Optional[int]:
        """Allow empty chat ID for private mode by treating blank values as None."""
        if v is None:
            return None
        if isinstance(v, str):
            value = v.strip()
            if not value:
                return None
            return int(value)
        if isinstance(v, int):
            return v
        return v  # type: ignore[no-any-return]

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: Any) -> str:
        """Validate log level."""
        valid_levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
        if v.upper() not in valid_levels:
            raise ValueError(f"log_level must be one of {valid_levels}")
        return v.upper()  # type: ignore[no-any-return]

    @model_validator(mode="after")
    def validate_cross_field_dependencies(self) -> "Settings":
        """Validate dependencies between fields."""
        # Check auth token requirements
        if self.enable_token_auth and not self.auth_token_secret:
            raise ValueError(
                "auth_token_secret required when enable_token_auth is True"
            )

        # Telegram webhook delivery must be authenticated before a listener starts.
        if self.webhook_url:
            secret = (
                self.webhook_secret_token.get_secret_value()
                if self.webhook_secret_token
                else ""
            )
            if not secret:
                raise ValueError(
                    "WEBHOOK_SECRET_TOKEN is required when WEBHOOK_URL enables "
                    "Telegram webhook mode; generate a random token"
                )
            placeholders = {
                "changeme",
                "change-me",
                "default",
                "password",
                "secret",
                "telegram-webhook-secret",
                "token",
                "webhook-secret",
                "webhook_secret",
                "your-secret",
                "your_secret",
                "your-webhook-secret",
            }
            if (
                len(secret) < 32
                or secret.strip().lower() in placeholders
                or _is_repetition(secret)
            ):
                raise ValueError(
                    "WEBHOOK_SECRET_TOKEN must be a randomly generated token "
                    "of at least 32 characters; static/default values are not allowed"
                )

            if len(secret) > 256 or re.fullmatch(r"[A-Za-z0-9_-]+", secret) is None:
                raise ValueError(
                    "WEBHOOK_SECRET_TOKEN must contain 1-256 characters using "
                    "only A-Z, a-z, 0-9, _ and -"
                )

            try:
                is_loopback = ipaddress.ip_address(self.webhook_listen).is_loopback
            except ValueError:
                is_loopback = self.webhook_listen.lower() == "localhost"
            if not is_loopback and not self.webhook_allow_non_loopback:
                raise ValueError(
                    "WEBHOOK_ALLOW_NON_LOOPBACK=true is required when "
                    "WEBHOOK_LISTEN is not a loopback address; use a TLS reverse proxy"
                )

        # Check MCP requirements
        if self.enable_mcp and not self.mcp_config_path:
            raise ValueError("mcp_config_path required when enable_mcp is True")

        if self.enable_project_threads:
            if (
                self.project_threads_mode == "group"
                and self.project_threads_chat_id is None
            ):
                raise ValueError(
                    "project_threads_chat_id required when "
                    "project_threads_mode is 'group'"
                )
            if not self.projects_config_path:
                raise ValueError(
                    "projects_config_path required when enable_project_threads is True"
                )

        return self

    @property
    def is_production(self) -> bool:
        """Check if running in production mode."""
        return not (self.debug or self.development_mode)

    @property
    def database_path(self) -> Optional[Path]:
        """Extract path from SQLite database URL."""
        if self.database_url.startswith("sqlite:///"):
            db_path = self.database_url.replace("sqlite:///", "")
            return Path(db_path).resolve()
        return None

    @property
    def telegram_token_str(self) -> str:
        """Get Telegram token as string."""
        return self.telegram_bot_token.get_secret_value()

    @property
    def webhook_secret_token_str(self) -> Optional[str]:
        """Get the Telegram webhook delivery secret as a string."""
        if self.webhook_secret_token:
            return self.webhook_secret_token.get_secret_value()
        return None

    @property
    def openrouter_api_key_str(self) -> Optional[str]:
        """Get the OpenRouter API key as string; None when blank."""
        if self.openrouter_api_key:
            return self.openrouter_api_key.get_secret_value().strip() or None
        return None

    @property
    def mistral_api_key_str(self) -> Optional[str]:
        """Get the Mistral API key as string; None when blank."""
        if self.mistral_api_key:
            return self.mistral_api_key.get_secret_value().strip() or None
        return None

    @property
    def openai_api_key_str(self) -> Optional[str]:
        """Get the OpenAI API key as string; None when blank."""
        if self.openai_api_key:
            return self.openai_api_key.get_secret_value().strip() or None
        return None

    @property
    def resolved_voice_transcription_model(self) -> str:
        """The configured speech-to-text model, or the provider's default."""
        return self.voice_transcription_model or (
            DEFAULT_VOICE_TRANSCRIPTION_MODELS.get(self.voice_provider, "")
        )

    @property
    def resolved_whisper_cpp_binary(self) -> str:
        """The whisper.cpp program, by default ``whisper-cli`` from PATH."""
        return os.path.expanduser(self.whisper_cpp_binary_path or "whisper-cli")

    @property
    def resolved_whisper_cpp_model_path(self) -> str:
        """The model file; a bare name is looked up in ~/.cache/whisper-cpp."""
        model = self.whisper_cpp_model_path or "base"
        if "/" in model or model.endswith(".bin"):
            return os.path.expanduser(model)
        return str(Path.home() / ".cache" / "whisper-cpp" / f"ggml-{model}.bin")

    @property
    def auth_secret_str(self) -> Optional[str]:
        """Get auth token secret as string."""
        if self.auth_token_secret:
            return self.auth_token_secret.get_secret_value()
        return None

    @property
    def anthropic_api_key_str(self) -> Optional[str]:
        """Get Anthropic API key as string."""
        return (
            self.anthropic_api_key.get_secret_value()
            if self.anthropic_api_key
            else None
        )
