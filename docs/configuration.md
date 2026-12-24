# Configuration Guide

This document provides comprehensive information about configuring the Claude Code Telegram Bot.

## Overview

The bot uses a configuration system built with Pydantic Settings v2 that provides:

- **Type Safety**: All configuration values are validated and type-checked
- **Environment Support**: Automatic environment-specific overrides
- **Feature Flags**: Dynamic enabling/disabling of functionality
- **Validation**: Cross-field validation and runtime checks

## Configuration Sources

Configuration is loaded in this order (later sources override earlier ones):

1. **Default values** defined in the Settings class
2. **Environment variables**
3. **`.env` file** (if present)
4. **Environment-specific overrides** (development/testing/production)

## Environment Variables

### Required Settings

```bash
# Telegram Bot Configuration
TELEGRAM_BOT_TOKEN=1234567890:ABC-DEF1234ghIkl-zyx57W2v1u123ew11
TELEGRAM_BOT_USERNAME=your_bot_name

# Security
APPROVED_DIRECTORY=/path/to/your/projects
ALLOWED_USERS=123456789,987654321  # At least one Telegram user ID is required
```

`ALLOWED_USERS` is mandatory and fail-closed. Startup aborts when it is unset,
empty, or contains only separators. This applies to development, testing, and
production; `DEVELOPMENT_MODE=true` never enables allow-all access. Token-based
authentication can be enabled in addition to the allowlist, but cannot replace it.

### Optional Settings

#### User Access Control

```bash
# Enable token-based authentication (requires AUTH_TOKEN_SECRET)
ENABLE_TOKEN_AUTH=false
AUTH_TOKEN_SECRET=your-secret-key-here
```

#### Security Relaxation (Trusted Environments Only)

```bash
# Disable dangerous pattern validation in SecurityValidator (default: false)
# WARNING: This allows characters such as pipes and redirections in validated paths.
DISABLE_SECURITY_PATTERNS=false

# Disable ToolMonitor allowlist/disallowlist checks (default: false)
# WARNING: This only skips tool-name allow/disallow checks; path and Bash safety checks still apply.
DISABLE_TOOL_VALIDATION=false

# Tool validation mode: observe (default) or enforce
# observe: ToolMonitor validates tool calls after the SDK dispatched them and reports violations.
# enforce: the same ToolMonitor rules also run in a PreToolUse hook and block the call before execution.
TOOL_VALIDATION_MODE=observe
```

##### Tool validation mode (`TOOL_VALIDATION_MODE`)

`enforce` reuses the existing rules only: `CLAUDE_ALLOWED_TOOLS`,
`CLAUDE_DISALLOWED_TOOLS`, and the file-tool path boundary check
(`Read`/`Write`/`Edit` and the legacy `read_file`/`edit_file`/`create_file`
names) against `APPROVED_DIRECTORY`. It adds no second tool list, no Bash
blocklist in agentic mode, no per-command approval prompts, and does not change
`permission_mode` or the sandbox settings.

Mechanism: with `claude-agent-sdk` 0.2.190, `ClaudeAgentOptions.hooks` gets a
`PreToolUse` hook (`src/claude/tool_gate.py`). The CLI awaits the hook before
running the tool; the hook returns `permissionDecision: "deny"` for rejected
calls, and `{}` (no opinion, no added prompt) for accepted ones. The hook fails
closed if validation itself raises. `can_use_tool` is deliberately not used:
the SDK only invokes it when the CLI permission result is "ask", so tools in
`allowed_tools` (the default) would never reach it, and registering it switches
the CLI to the stdio permission prompt tool.

Interaction with other settings:

- `DISABLE_TOOL_VALIDATION=true` still skips only the allow/disallow name
  checks, in both modes. In `enforce` the path checks are still enforced.
- In `enforce` the post-hoc stream validation is skipped (the hook is the single
  evaluation point), so denied calls are logged and recorded in
  `ToolMonitor.security_violations`, and Claude receives the deny reason, but
  the Telegram "Tool Access Blocked" error reply is not generated.
- `CLAUDE_ALLOWED_TOOLS`/`CLAUDE_DISALLOWED_TOOLS` entries are compared by exact
  tool name (existing `ToolMonitor` behaviour). A pattern entry such as
  `Bash(git:*)` does not match the tool name `Bash`, so in `enforce` it would
  deny `Bash`; use plain tool names with this mode.
- With `ENABLE_MCP=true`, MCP tools (`mcp__<server>__<tool>`) are subject to
  the same allow-list: in `enforce` each MCP tool the agent should use must be
  listed by its exact name in `CLAUDE_ALLOWED_TOOLS`, otherwise it is denied.
- Start with `observe`, check logs for `Tool not allowed`/`Invalid file path`
  warnings, then switch to `enforce`.

##### Secret isolation for Claude subprocesses

The SDK spawns the CLI with `{**os.environ, **options.env}`
(`SubprocessCLITransport.connect`, `_internal/transport/subprocess_cli.py`
around lines 851-860 in 0.2.190); `options.env` can add or override keys but
cannot remove inherited ones. The bot therefore removes its own secrets from
`os.environ` when `ClaudeSDKManager` is created and again before every
command (`src/security/env_isolation.py`): `TELEGRAM_BOT_TOKEN`,
`WEBHOOK_SECRET_TOKEN`, `GITHUB_WEBHOOK_SECRET`, `WEBHOOK_API_SECRET`,
`AUTH_TOKEN_SECRET`, `OPENROUTER_API_KEY`, `MISTRAL_API_KEY` and
`OPENAI_API_KEY`. Names match in any letter case, as settings are read. The
list is derived from the secret-bearing `Settings`
fields (a test fails if a new one is added without being covered). Settings
values are unaffected because they are already loaded. `ANTHROPIC_*`,
`CLAUDE_*`, Bedrock/Vertex/AWS/Google variables and `~/.claude` credentials
are never touched.

##### Residual limitations

- Hooks only see tool calls the CLI routes through its tool pipeline. Path
  rules are the existing ones: `Glob`, `Grep`, `LS`, `NotebookEdit`,
  `MultiEdit` and Bash command arguments are not path-checked by
  `ToolMonitor` (Bash relies on the OS sandbox plus the accepted
  `SANDBOX_EXCLUDED_COMMANDS` defaults; excluded commands run unsandboxed).
- The hook runs in the bot process; a hook timeout or SDK/CLI failure is
  CLI-defined. The bot denies on its own validation errors but cannot make
  the CLI fail closed on transport faults (`HookMatcher.on_failure="block"`
  is not used to stay compatible with older user-supplied CLIs).
- Scrubbing removes secrets from the bot's in-process environment only.
  Variables present in the initial process environment (not loaded from
  `.env` by `load_dotenv`) may still be readable by same-user processes via
  `/proc/<bot pid>/environ`, and the `.env` file itself is readable by Claude
  Bash commands unless excluded by the sandbox. Run the bot as a dedicated
  user, keep `.env` outside `APPROVED_DIRECTORY` and mode 0600.
- `MCP` servers and `ANTHROPIC_API_KEY` are intentionally passed through.

##### Claude Agent SDK version

Pinned to `claude-agent-sdk==0.2.190` (PyPI, released 2026-12-04; requires
Python >=3.10, `mcp>=1.23,<3`, `jsonschema`, `sniffio`). It bundles Claude
Code CLI 2.1.337 (`claude_agent_sdk/_bundled/claude.version`); a user-supplied
`CLAUDE_CLI_PATH` or `claude` on `PATH` is still preferred. Release notes:
<https://github.com/anthropics/claude-agent-sdk-python/blob/main/CHANGELOG.md>
(0.2.121 is the issue's minimum and fixes argv flag injection via `resume`/`session_id`; on 2026-12-24 the changelog on `main` has entries up to 0.2.194, none of them for 0.2.190 (0.2.178 is followed by 0.2.194), so 0.2.190 behavior was verified directly in the installed source; 0.2.128 documents that
`can_use_tool` is shadowed by `allowed_tools`; 0.2.129 breaking change: invalid
`skills` names raise `ValueError`, which the bot does not use; 0.2.177 adds
`HookMatcher.on_failure`). The bot still relies on the private
`ClaudeSDKClient._query.receive_messages()` and
`claude_agent_sdk._internal.message_parser.parse_message`; both exist in
0.2.190 and are covered by the SDK integration tests.

#### Working-Directory Containment

```bash
# Contain agentic /repo and cd: selection to APPROVED_DIRECTORY (default: false)
RESTRICT_WORKING_DIRECTORY=false
```

When `RESTRICT_WORKING_DIRECTORY=true`, agentic `/repo <name>` commands and `cd:`
callbacks accept only existing directories whose resolved paths are within
`APPROVED_DIRECTORY`. Absolute paths, any `..` path component, parent-directory
escapes, and symbolic-link escapes are rejected. Resolution also covers existing
symlinks followed by non-existent path components, and path comparisons are
component-aware so similarly prefixed sibling directories are not treated as
children.

The default `false` deliberately preserves the existing ability to select
external directories through these agentic commands. This setting does not change
classic-mode path validation, tool validation, or sandbox exclusions.

#### Claude Configuration

```bash
# Authentication
ANTHROPIC_API_KEY=sk-ant-api03-...    # Optional: API key for SDK (uses CLI auth if omitted)

# Maximum conversation turns before requiring new session
CLAUDE_MAX_TURNS=10

# Timeout for Claude operations in seconds
CLAUDE_TIMEOUT_SECONDS=300

# Maximum cost per user in USD
CLAUDE_MAX_COST_PER_USER=10.0

# Allowed Claude tools (comma-separated list; see docs/tools.md for descriptions)
CLAUDE_ALLOWED_TOOLS=Read,Write,Edit,Bash,Glob,Grep,LS,Task,TaskOutput,MultiEdit,NotebookRead,NotebookEdit,WebFetch,TodoRead,TodoWrite,WebSearch
```

#### Rate Limiting

```bash
# Number of requests allowed per window
RATE_LIMIT_REQUESTS=10

# Rate limit window in seconds
RATE_LIMIT_WINDOW=60

# Burst capacity for rate limiting
RATE_LIMIT_BURST=20
```

#### Storage & Database

```bash
# Database URL (SQLite by default)
DATABASE_URL=sqlite:///data/bot.db

# Session management
SESSION_TIMEOUT_HOURS=24           # Session timeout in hours
MAX_SESSIONS_PER_USER=5            # Max concurrent sessions per user

# Data retention
DATA_RETENTION_DAYS=90            # Days to keep old data
AUDIT_LOG_RETENTION_DAYS=365     # Days to keep audit logs
```

#### Mode Selection

```bash
# Agentic mode (default: true)
# true = conversational mode with 3 commands (/start, /new, /status)
# false = classic terminal mode with 13 commands and inline keyboards
AGENTIC_MODE=true
```

#### Feature Flags

```bash
# Enable Model Context Protocol
ENABLE_MCP=false
MCP_CONFIG_PATH=/path/to/mcp/config.json

# Enable Git integration (classic mode)
ENABLE_GIT_INTEGRATION=true

# Enable file upload handling
ENABLE_FILE_UPLOADS=true

# Enable quick action buttons (classic mode)
ENABLE_QUICK_ACTIONS=true
```

#### Voice Notes (agentic mode)

```bash
# OpenRouter API key. Without it, a voice note gets a "not set up" reply.
OPENROUTER_API_KEY=

# Who transcribes: openrouter, mistral, openai or local (see below)
VOICE_PROVIDER=openrouter

# Speech-to-text model; blank means the provider's default
# (elevenlabs/scribe-v2 for openrouter)
VOICE_TRANSCRIPTION_MODEL=

# Answer voice notes with a voice message as well as text
ENABLE_VOICE_REPLIES=true

# Text-to-speech model (OpenRouter model id, must support MP3) and its voice
VOICE_SPEECH_MODEL=elevenlabs/eleven-v4-turbo
VOICE_SPEECH_VOICE=george

# Languages the voice marker may name: English names or ISO 639 codes.
# An unknown value stops startup.
VOICE_EXPECTED_LANGUAGES=Norwegian,English

# Replaces the default text about voice notes in the system prompt
# VOICE_INSTRUCTION="..."
```

A Telegram voice note (also a forwarded one) is transcribed through OpenRouter,
the transcript is shown, and Claude answers in the same session as typed
messages: first in text, then with the same answer as a voice message. Typed
messages, webhooks and scheduled jobs are never spoken, nor are errors and
notices from the bot, including a run that ends with an error such as the turn
limit. Audio file attachments, video notes and edited messages are ignored,
and classic mode has no voice support.

- **What Claude is told.** Every agentic session's system prompt carries the
  voice instruction from its first turn, and each voice prompt starts with a
  marker such as `[Voice note in Norwegian, reply read aloud]`. A language that
  is missing or not in `VOICE_EXPECTED_LANGUAGES` is left out, and so is "reply
  read aloud" when no audio will be sent. Sessions that are already open pick
  up a changed instruction after `/new` or compaction.
- **`/voice on|off`.** Each user switches spoken replies for themselves, in
  every chat and project; `/voice` shows the setting. It is on until switched
  off and is kept in the database across restarts. Off silences audio only:
  voice notes are still transcribed and answered in text.
  `ENABLE_VOICE_REPLIES=false` wins over `/voice on`; the choice is saved and
  applies if the host allows spoken replies again. If the setting cannot be
  read, nothing is spoken. Messages are handled one at a time, so `/voice off`
  sent while a reply is being prepared takes effect after it: that reply is
  still spoken.
- **Limits.** Telegram lets a bot download 20 MB, and OpenRouter gives a
  provider about 60 seconds. A note that fails, for those or any other reason,
  gets a short reply and is not retried.
- **Spoken replies.** The whole answer is spoken, however long; the only change
  is that recognised keys, tokens and passwords are cut out of the audio (the
  text keeps them). A password written in ordinary prose is not recognised. The
  bot waits up to a minute plus 60 s per 1,000 characters (at most 15 minutes)
  for the audio, and the OpenRouter model's own length limit applies. If the
  audio cannot be made or sent, one line says so; Telegram privacy settings
  that block voice messages are named. While one reply is being spoken, later
  messages wait.
- **Privacy and spending** are controlled in the OpenRouter account and key; the
  bot sends no provider preferences. Audio is held in memory only; the reply
  text is sent to the text-to-speech provider.
- **Secrets.** `OPENROUTER_API_KEY` is removed from the environment of Claude
  and its tools, including MCP servers. To keep the Telegram bot token out of
  the logs, `httpx` request logging is off, also with `--debug`.

##### Transcription providers

`VOICE_PROVIDER` chooses who turns voice notes into text. Restart the bot after
changing it or installing anything it needs.

| `VOICE_PROVIDER` | Needs | Default model | Install |
|-|-|-|-|
| `openrouter` (default) | `OPENROUTER_API_KEY` | `elevenlabs/scribe-v2` | nothing |
| `mistral` | `MISTRAL_API_KEY` | `voxtral-mini-latest` | `poetry install --extras mistral` |
| `openai` | `OPENAI_API_KEY` | `gpt-transcribe` | `poetry install --extras openai` |
| `local` | whisper.cpp, a model file and ffmpeg | `WHISPER_CPP_MODEL_PATH` | [guide](local-whisper-cpp.md) |

`poetry install --extras voice` installs both SDKs; run these in your checkout.
For a pip install, name the extra with this fork's git URL and a release tag
that has it:

```bash
pip install "claude-code-telegram[mistral] @ git+https://github.com/sn3akyLynx/claude-code-telegram@<tag>"
```

This project is not on PyPI under that name, so never install it by name alone.

**When you change `VOICE_PROVIDER`, clear or change
`VOICE_TRANSCRIPTION_MODEL`.** A model set for one provider, such as an
OpenRouter model id, is sent to the new one, which refuses it.

If the chosen provider lacks its key, extra, program or
model, a voice note gets the "not set up" reply and the startup log says what is
missing. The flow is otherwise the same for all four. A provider that reports no
language leaves it out of the marker; `local` never reports one.

- **Spoken replies** always come from OpenRouter, whatever transcribes. Without
  `OPENROUTER_API_KEY`, voice notes are answered in text only, and `/voice`
  says that spoken replies are not set up.
- **Models.** OpenAI shuts `whisper-1` down on 2027-02-26.
- **Hidden variables.** Setting `MISTRAL_API_KEY` or `OPENAI_API_KEY` also
  removes that variable from the environment of Claude, its tools and its MCP
  servers, even if voice uses another provider. The same holds for
  `OPENROUTER_API_KEY`. Anything there that relied on inheriting one needs the
  key by another route.
- **Privacy.** Mistral and OpenAI receive the audio under your account with
  them. `local` sends it nowhere, but writes it to temporary files that are
  deleted when the transcription ends.

#### Agentic Platform

```bash
# Webhook API Server
ENABLE_API_SERVER=false               # Enable FastAPI webhook server
API_SERVER_PORT=8080                  # Server port (default: 8080)

# Webhook Authentication
GITHUB_WEBHOOK_SECRET=your-secret    # GitHub HMAC-SHA256 secret
WEBHOOK_API_SECRET=your-secret       # Bearer token for generic providers

# Job Scheduler
ENABLE_SCHEDULER=false                # Enable cron job scheduler

# Notifications
NOTIFICATION_CHAT_IDS=123456,789012  # Default Telegram chat IDs for proactive notifications
```

#### Project Thread Mode

```bash
# Strict project routing via Telegram project topics
ENABLE_PROJECT_THREADS=false

# Mode: private (default) or group
PROJECT_THREADS_MODE=private

# YAML registry file with project slugs/names/paths
PROJECTS_CONFIG_PATH=config/projects.yaml

# Required only for PROJECT_THREADS_MODE=group
PROJECT_THREADS_CHAT_ID=-1001234567890
```

`PROJECTS_CONFIG_PATH` schema:

```yaml
projects:
  - slug: my-app
    name: My App
    path: my-app
    enabled: true
```

When `ENABLE_PROJECT_THREADS=true`:
- `PROJECT_THREADS_MODE=private`:
  - `/start` and `/sync_threads` are allowed outside topics in private chat.
  - all other updates must be inside mapped project topics.
- `PROJECT_THREADS_MODE=group`:
  - behavior remains forum-topic based using `PROJECT_THREADS_CHAT_ID`.

#### Monitoring & Logging

```bash
# Log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
LOG_LEVEL=INFO

# Enable anonymous telemetry
ENABLE_TELEMETRY=false

# Sentry DSN for error tracking
SENTRY_DSN=https://your-sentry-dsn@sentry.io/project
```

#### Development

```bash
# Enable debug mode
DEBUG=false

# Enable development features
DEVELOPMENT_MODE=false

# Environment override (development, testing, production)
ENVIRONMENT=development
```

#### Telegram Delivery (Polling vs Webhook)

Leave `WEBHOOK_URL` unset or empty to use Telegram polling. Polling is the default
and does not require any of the webhook settings below.

To enable Telegram webhook delivery instead, generate an independent random
secret and configure the public HTTPS URL and local receiver:

```bash
# Generate with: openssl rand -hex 32
# Replace this placeholder with the command's output; do not use a static example.
WEBHOOK_SECRET_TOKEN=<64-lowercase-hex-characters-from-the-command-above>
WEBHOOK_URL=https://bot.example.com/webhook
WEBHOOK_PATH=/webhook
WEBHOOK_PORT=8443

# Safe default: only a same-host reverse proxy can reach the receiver.
WEBHOOK_LISTEN=127.0.0.1
WEBHOOK_ALLOW_NON_LOOPBACK=false
```

`WEBHOOK_SECRET_TOKEN` is mandatory in webhook mode. Startup fails closed if it
is missing, blank, a common placeholder, shorter than 32 characters, or built by
repeating a unit of up to half its length (ignoring case). Telegram permits 1-256 characters from `A-Z`,
`a-z`, `0-9`, `_`, and `-`; this application additionally requires at least 32
characters. The token is registered with Telegram and authenticated by the
receiver through the `X-Telegram-Bot-Api-Secret-Token` request header.

The built-in receiver speaks HTTP on `WEBHOOK_LISTEN:WEBHOOK_PORT`. Terminate
TLS at a reverse proxy on the same host and proxy only the configured path to
the loopback listener. For example, with the settings above, an HTTPS Nginx
server can use:

```nginx
location /webhook {
    proxy_pass http://127.0.0.1:8443;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto https;
}
```

Do not expose port 8443 through the host firewall, and do not strip the
Telegram secret header in the proxy. `WEBHOOK_URL` must be the public HTTPS URL
whose path matches `WEBHOOK_PATH`.

A non-loopback receiver is not required for a same-host proxy. If a deployment
deliberately places the proxy elsewhere, the operator must explicitly set both
`WEBHOOK_LISTEN` to the desired interface and
`WEBHOOK_ALLOW_NON_LOOPBACK=true`, restrict that interface with firewall rules,
and provide a trusted private transport plus public TLS termination.

These `WEBHOOK_*` settings configure **only Telegram update delivery through
python-telegram-bot**. They are independent of the excluded FastAPI/GitHub
webhook surface: `ENABLE_API_SERVER`, `/webhooks/{provider}`,
`GITHUB_WEBHOOK_SECRET`, and generic-provider `WEBHOOK_API_SECRET` do not enable
or authenticate Telegram delivery, and Telegram delivery does not enable that
separate server.

## Environment-Specific Configuration

The bot automatically applies different settings based on the environment:

### Development Environment

Activated when `ENVIRONMENT=development` or when `DEBUG=true`:

- `debug = true`
- `development_mode = true`
- `log_level = "DEBUG"`
- `rate_limit_requests = 100` (more lenient)
- `claude_timeout_seconds = 600` (longer timeout)
- `enable_telemetry = false`

### Testing Environment

Activated when `ENVIRONMENT=testing`:

- `debug = true`
- `database_url = "sqlite:///:memory:"` (in-memory database)
- `approved_directory = "/tmp/test_projects"`
- `claude_timeout_seconds = 30` (faster timeout)
- `rate_limit_requests = 1000` (no effective rate limiting)

### Production Environment

Activated when `ENVIRONMENT=production`:

- `debug = false`
- `log_level = "INFO"`
- `enable_telemetry = true`
- `claude_max_cost_per_user = 5.0` (stricter cost limit)
- `rate_limit_requests = 5` (stricter rate limiting)
- `session_timeout_hours = 12` (shorter session timeout)

## Feature Flags

Feature flags allow you to enable or disable functionality dynamically:

```python
from src.config import load_config, FeatureFlags

config = load_config()
features = FeatureFlags(config)

if features.agentic_mode_enabled:
    # Use agentic mode handlers
    pass

if features.api_server_enabled:
    # Start webhook API server
    pass
```

Available feature flags:

- `agentic_mode_enabled`: Agentic conversational mode (default: true)
- `api_server_enabled`: Webhook API server
- `scheduler_enabled`: Cron job scheduler
- `mcp_enabled`: Model Context Protocol support
- `git_enabled`: Git integration commands
- `file_uploads_enabled`: File upload handling
- `quick_actions_enabled`: Quick action buttons
- `telemetry_enabled`: Anonymous usage telemetry
- `token_auth_enabled`: Token-based authentication
- `webhook_enabled`: Telegram webhook mode (vs polling)
- `development_features_enabled`: Development-only features

## Validation

The configuration system performs extensive validation:

### Path Validation

- `APPROVED_DIRECTORY` must exist and be accessible
- `MCP_CONFIG_PATH` must exist if MCP is enabled

### Cross-Field Validation

- `AUTH_TOKEN_SECRET` is required when `ENABLE_TOKEN_AUTH=true`
- `MCP_CONFIG_PATH` is required when `ENABLE_MCP=true`
- `WEBHOOK_SECRET_TOKEN` is required and must be random when `WEBHOOK_URL` is set
- `WEBHOOK_ALLOW_NON_LOOPBACK=true` is required for a non-loopback Telegram listener

### Value Validation

- `LOG_LEVEL` must be one of: DEBUG, INFO, WARNING, ERROR, CRITICAL
- `VOICE_EXPECTED_LANGUAGES` must name known languages
- `VOICE_PROVIDER` must be `openrouter`, `mistral`, `openai` or `local`
- Numeric values must be positive where appropriate
- User IDs in `ALLOWED_USERS` must be valid integers

## Claude Integration Options

### Authentication Options

#### Option 1: Use Existing Claude CLI Authentication (Recommended)
```bash
# No ANTHROPIC_API_KEY needed - SDK will use CLI credentials
# Ensure Claude CLI is installed and authenticated: claude auth login
```

#### Option 2: Direct API Key
```bash
ANTHROPIC_API_KEY=sk-ant-api03-your-key-here
```

## Troubleshooting

### Common Issues

1. **"Approved directory does not exist"**
   - Ensure the path in `APPROVED_DIRECTORY` exists
   - Use absolute paths, not relative paths
   - Check file permissions

2. **"auth_token_secret required"**
   - Set `AUTH_TOKEN_SECRET` when using `ENABLE_TOKEN_AUTH=true`
   - Generate a secure secret: `openssl rand -hex 32`

3. **"MCP config file does not exist"**
   - Ensure `MCP_CONFIG_PATH` points to an existing file
   - Or disable MCP with `ENABLE_MCP=false`

## Security Considerations

- **Never commit secrets** to version control
- **Use environment variables** for sensitive data
- **Rotate tokens regularly** if using token-based auth
- **Restrict `APPROVED_DIRECTORY`** to only necessary paths
- **Monitor logs** for configuration errors and security events

### Git subprocess hardening

The built-in git integration (`/git`, classic mode) runs only `git status`,
`diff`, `log` and a few other read-only subcommands, always as an argument
array (no shell) with the working directory checked against
`APPROVED_DIRECTORY`. Because git itself executes programs named in a
repository's `.git/config` and `.gitattributes`, every invocation is hardened
(`src/bot/features/git_integration.py`):

| Vector | Neutralized by | Reference |
|--------|----------------|-----------|
| `core.fsmonitor` | `-c core.fsmonitor=false` | [git-config](https://git-scm.com/docs/git-config#Documentation/git-config.txt-corefsmonitor) |
| Hooks (e.g. `post-index-change` fired when `status` refreshes the index) | `-c core.hooksPath=/dev/null`, `GIT_OPTIONAL_LOCKS=0` | [githooks](https://git-scm.com/docs/githooks), [git](https://git-scm.com/docs/git#Documentation/git.txt-codeGITOPTIONALLOCKScode) |
| `diff.external`, `diff.<driver>.command`, `diff.<driver>.textconv` | `--no-ext-diff --no-textconv` on `diff`/`log`/`show` | [git-diff](https://git-scm.com/docs/git-diff) |
| Clean/smudge/process filters (run by `status`/`diff` to compare content) | each `filter.<name>.*` found in the repo is blanked, `required=false` (names are handled as bytes, so they need not be UTF-8, and may be empty; a listed key of any other form stops the command) | [gitattributes](https://git-scm.com/docs/gitattributes#_filter) |
| `gpg.program` / `log.showSignature` | `-c log.showSignature=false`, `--no-show-signature` | [git-log](https://git-scm.com/docs/git-log) |
| `core.pager`, `pager.<cmd>` | `git --no-pager` | [git](https://git-scm.com/docs/git) |
| `format.pretty` with `%G` placeholders, `gpg.program`, `gpg.<format>.program` | `-c format.pretty=medium`; `-c gpg.program=/dev/null`, likewise `gpg.openpgp`, `gpg.x509` and `gpg.ssh` | [git-config](https://git-scm.com/docs/git-config#Documentation/git-config.txt-formatpretty), [gpg.program](https://git-scm.com/docs/git-config#Documentation/git-config.txt-gpgprogram) |
| Lazy fetch in a partial clone (`remote.<name>.uploadpack`, `core.sshCommand`, `core.gitProxy`, `remote.<name>.vcs`, `ext::` URLs, `credential.helper`, `core.askPass`, `core.alternateRefsCommand`) | `GIT_NO_LAZY_FETCH=1`; for older git, `GIT_ALLOW_PROTOCOL` set to empty (no transport allowed, also for `git remote show`) and `GIT_SSH_COMMAND=false` | [git(1) at v2.45.0](https://github.com/git/git/blob/v2.45.0/Documentation/git.txt), [GIT_ALLOW_PROTOCOL](https://git-scm.com/docs/git#Documentation/git.txt-codeGITALLOWPROTOCOLcode) |
| `diff.<driver>.textconv` under `status -v`, which has no switch against it | `status -v`/`--verbose` is rejected | [git-status](https://git-scm.com/docs/git-status) |
| `merge.<name>.driver` under `--remerge-diff` or `log.diffMerges=remerge` | `--remerge-diff` and `--diff-merges` are rejected; `-c log.diffMerges=separate` | [git-log](https://git-scm.com/docs/git-log) |
| A submodule's config under `describe --dirty`/`--broken`, which has no switch against it | `--dirty` and `--broken` are rejected | [git-describe](https://git-scm.com/docs/git-describe) |
| `core.editor` (`git branch --edit-description`) | `GIT_EDITOR=false` | [git](https://git-scm.com/docs/git) |
| Aliases | fixed built-in subcommand from an allow-list (built-ins cannot be shadowed by aliases) | [git-config](https://git-scm.com/docs/git-config#Documentation/git-config.txt-alias) |
| Inherited `GIT_DIR`, `GIT_EXTERNAL_DIFF`, `GIT_PAGER`, `GIT_CONFIG_*` | minimal child environment (`PATH` only is inherited) | [git](https://git-scm.com/docs/git#_git_commits) |
| System/global/user config | `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `HOME=/nonexistent` | [git-config](https://git-scm.com/docs/git-config#FILES) |

| Submodule recursion (git runs inside submodules, using *their* config/filters) | `--ignore-submodules=all`, `-c submodule.recurse=false`, `-c diff.submodule=short`, `-c status.submoduleSummary=false` | [git-status](https://git-scm.com/docs/git-status), [git-config](https://git-scm.com/docs/git-config#Documentation/git-config.txt-submodulerecurse) |

Other program settings are not reached by `status`, `diff` or `log` here:
`interactive.diffFilter` (`add -p`), `gpg.ssh.defaultKeyCommand` (signing),
`trailer.<key>.cmd` (`interpret-trailers`, `commit`), `sequence.editor`,
`difftool`/`mergetool`, `gc.recentObjectsHook` and `uploadpack.*` (gc and
serving), `browser`/`man`/`web`/`instaweb`, `sendemail`, `imap.tunnel`,
`tar.<format>.command` (`archive`) and `submodule.<name>.update` (`submodule
update`). None of these commands is allowed.

A partial clone with a missing object makes `diff` or `log` fail instead of
fetching it.

Trade-off: modified or new commits inside a submodule are not reported by
`/git` status or diff. A repository's `core.worktree` can point outside the
approved directory (information disclosure only, no execution); it is not
overridden because that breaks legitimate submodule/linked-worktree layouts.

Options that would re-enable these (`--ext-diff`, `--textconv`,
`--show-signature`, `--paginate`, `--output`, `--submodule`,
`--recurse-submodules`, `--ignore-submodules`) are rejected.

Git version assumptions: `GIT_NO_LAZY_FETCH` is documented in
`Documentation/git.txt` at git 2.45.0, whose release notes mention only the
`--no-lazy-fetch` option; the source of the maintenance releases 2.39.4, 2.40.2, 2.41.1,
2.42.2, 2.43.4 and 2.44.1 honours it too. Older git relies on
`GIT_ALLOW_PROTOCOL` (2.6.1 or later). `GIT_CONFIG_GLOBAL` requires git >= 2.32 (older
versions fall back to the non-existent `HOME`), `GIT_OPTIONAL_LOCKS` >= 2.15,
`--no-show-signature` >= 2.10. Tested with git 2.53.0. Because global config is
ignored, git's `safe.directory` (honoured only from global/system config)
cannot be used, so repositories owned by a different OS user are refused by git
("dubious ownership"); run the bot as the repository owner.
