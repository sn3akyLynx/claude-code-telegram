# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Voice notes** (agentic mode): a Telegram voice note is transcribed through
  OpenRouter, shown, and answered by Claude in text and then as a voice message.
  Needs `OPENROUTER_API_KEY`. Settings: `VOICE_TRANSCRIPTION_MODEL`,
  `VOICE_SPEECH_MODEL`, `VOICE_SPEECH_VOICE`, `VOICE_EXPECTED_LANGUAGES`,
  `VOICE_INSTRUCTION`, and `ENABLE_VOICE_REPLIES` to answer in text only.
  Agentic sessions' system prompt now describes voice notes. Recognised secrets
  are removed from the audio.
- **`/voice on|off`** (agentic mode): switch spoken replies for yourself, in
  every chat and project; `/voice` shows the setting. Stored in the database
  (schema version 5), on by default. `ENABLE_VOICE_REPLIES=false` wins.
- **Other transcription providers**, ported from upstream: `VOICE_PROVIDER`
  chooses `openrouter` (default), `mistral`, `openai` or `local` (whisper.cpp
  and ffmpeg). Mistral and OpenAI need the optional `mistral` or `openai` extra
  (`voice` installs both). Spoken replies still come from OpenRouter.
  `MISTRAL_API_KEY` and `OPENAI_API_KEY` are now removed from the environment of
  Claude and its tools. Differences from upstream: the OpenAI default model is
  `gpt-transcribe`, and whisper.cpp's program is `whisper-cli`.
- **Version Management & Distribution**:
  - Single source of truth: version read from `pyproject.toml` via `importlib.metadata`
  - GitHub Release workflow triggered by `v*` tags -- runs tests, creates Release
  - Rolling `latest` git tag updated on each stable release for `pip install git+...@latest`
  - Makefile targets: `bump-patch`, `bump-minor`, `bump-major`, `release`, `version`
  - Pre-release support (`-rc`, `-beta`, `-alpha` tags)

### Security
- Telegram bot tokens are removed from error text in chat replies and audit
  records. Token recognition also covers longer bot IDs and a colon written as
  an HTML or JSON escape.
- `/git`: a filter driver with an empty name (`[filter ""]`) is switched off
  like any other. `git describe --dirty`/`--broken` are rejected, as they run a
  submodule's programs.
- Download errors are no longer repeated in chat replies, and Telegram bot
  tokens are removed from log output, including python-telegram-bot's own.
- The document size limit applies to the downloaded file, not only to the size
  Telegram states.
- `/git`: a repository's partial-clone settings, `format.pretty`, signature
  program settings and non-UTF-8 filter names no longer lead git to run
  programs. A missing object now makes `diff`/`log` fail instead of being
  fetched. `format.pretty` from the repository is ignored; `status -v`,
  `--remerge-diff` and `--diff-merges` are rejected.
- Bot secrets are removed from Claude's environment whatever the letter case of
  their names.
- `WEBHOOK_SECRET_TOKEN` values built by repeating a short unit are refused.
  Deployments using one need a new random token.

### Fixed
- An upload whose size Telegram omits is handled instead of going unanswered.
  Photos now have a 10 MB limit, and the voice note download limit applies to
  the downloaded audio.
- HTML session export keeps the label of a link that contains inline code or
  bold text.
- A run that the Claude SDK ends with an error, such as reaching the turn limit,
  is now recorded as an error instead of as a successful answer. What the chat
  shows is unchanged.
- In a project topic, the typing indicator during a Claude run now appears in
  that topic.
- Secret redaction in tool progress messages no longer matches inside ordinary
  words (`task-...`) or across the text of a plain URL, and now covers Telegram
  bot tokens, JWTs, private keys and quoted password or token assignments.
- Speech no longer garbles a URL with a port and a later `@`, such as
  `http://localhost:4873/lodash@4.17.21`.

### Previously Added
- **Agentic Mode** (default interaction model):
  - `MessageOrchestrator` routes messages to agentic (3 commands) or classic (13 commands) handlers based on `AGENTIC_MODE` setting
  - Natural language conversation with Claude -- no terminal commands needed
  - Automatic session persistence per user/project directory
- **Event-Driven Platform**:
  - `EventBus` -- async pub/sub system with typed event subscriptions (UserMessage, Webhook, Scheduled, AgentResponse)
  - `AgentHandler` -- bridges events to `ClaudeIntegration.run_command()` for webhook and scheduled event processing
  - `EventSecurityMiddleware` -- validates events before handler processing
- **Webhook API Server** (FastAPI):
  - `POST /webhooks/{provider}` endpoint for GitHub, Notion, and generic providers
  - GitHub HMAC-SHA256 signature verification
  - Generic Bearer token authentication
  - Atomic deduplication via `webhook_events` table
  - Health check at `GET /health`
- **Job Scheduler** (APScheduler):
  - Cron-based job scheduling with persistent storage in `scheduled_jobs` table
  - Jobs publish `ScheduledEvent` to event bus on trigger
  - Add, remove, and list jobs programmatically
- **Notification Service**:
  - Subscribes to `AgentResponseEvent` for Telegram delivery
  - Per-chat rate limiting (1 msg/sec) to respect Telegram limits
  - Message splitting at 4096 char boundary
  - Broadcast to configurable default chat IDs
- **Database Migration 3**: `scheduled_jobs` and `webhook_events` tables, WAL mode enabled
- **Automatic Session Resumption**: Sessions are now automatically resumed per user+directory
  - SDK integration passes `resume` parameter to Claude Code for real session continuity
  - Session IDs extracted from Claude's `ResultMessage` instead of generated locally
  - `/cd` looks up and resumes existing sessions for the target directory
  - Auto-resume from SQLite database survives bot restarts
  - Graceful fallback to fresh session when resume fails
  - `/new` and `/end` are the only ways to explicitly clear session context

### Recently Completed

#### Storage Layer Implementation (TODO-6) - 2025-06-06
- **SQLite Database with Complete Schema**:
  - 7 core tables: users, sessions, messages, tool_usage, audit_log, user_tokens, cost_tracking
  - Foreign key relationships and proper indexing for performance
  - Migration system with schema versioning and automatic upgrades
  - Connection pooling for efficient database resource management
- **Repository Pattern Data Access Layer**:
  - UserRepository, SessionRepository, MessageRepository, ToolUsageRepository
  - AuditLogRepository, CostTrackingRepository, AnalyticsRepository
- **Persistent Session Management**:
  - SQLiteSessionStorage replacing in-memory storage
  - Session persistence across bot restarts and deployments
- **Analytics and Reporting System**:
  - User dashboards with usage statistics and cost tracking
  - Admin dashboards with system-wide analytics

#### Telegram Bot Core (TODO-4) - 2025-06-06
- Complete Telegram bot with command routing, message parsing, inline keyboards
- Navigation commands: /cd, /ls, /pwd for directory management
- Session commands: /new, /continue, /status for Claude sessions
- File upload support, progress indicators, response formatting

#### Claude Code Integration (TODO-5) - 2025-06-06
- Async process execution with timeout handling
- Session state management and cross-conversation continuity
- Streaming JSON output parsing, tool call extraction
- Cost tracking and usage monitoring

#### Authentication & Security Framework (TODO-3) - 2025-06-05
- Multi-provider authentication (whitelist + token)
- Rate limiting with token bucket algorithm
- Input validation, path traversal prevention
- Security audit logging with risk assessment
- Bot middleware framework (auth, rate limit, security, burst protection)

## [0.1.0] - 2025-06-05

### Added

#### Project Foundation (TODO-1)
- Complete project structure with Poetry dependency management
- Exception hierarchy, structured logging, testing framework
- Code quality tools: Black, isort, flake8, mypy with strict settings

#### Configuration System (TODO-2)
- Pydantic Settings v2 with environment variable loading
- Environment-specific overrides (development, testing, production)
- Feature flags system for dynamic functionality control
- Comprehensive validation with cross-field dependencies

## Development Status

- **TODO-1**: Project Structure & Core Setup -- Complete
- **TODO-2**: Configuration Management -- Complete
- **TODO-3**: Authentication & Security Framework -- Complete
- **TODO-4**: Telegram Bot Core -- Complete
- **TODO-5**: Claude Code Integration -- Complete
- **TODO-6**: Storage & Persistence -- Complete
- **TODO-7**: Advanced Features -- Complete (agentic platform, webhooks, scheduler, notifications)
- **TODO-8**: Complete Testing Suite -- In progress
- **TODO-9**: Deployment & Documentation -- In progress
