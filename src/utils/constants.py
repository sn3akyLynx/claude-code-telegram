"""Application-wide constants."""

# Version info
APP_NAME = "Claude Code Telegram Bot"
APP_DESCRIPTION = "Telegram bot for remote Claude Code access"

# Default limits
DEFAULT_CLAUDE_TIMEOUT_SECONDS = 300
DEFAULT_CLAUDE_MAX_TURNS = 10
DEFAULT_CLAUDE_MAX_COST_PER_USER = 10.0

DEFAULT_RATE_LIMIT_REQUESTS = 10
DEFAULT_RATE_LIMIT_WINDOW = 60
DEFAULT_RATE_LIMIT_BURST = 20

DEFAULT_SESSION_TIMEOUT_HOURS = 24
DEFAULT_MAX_SESSIONS_PER_USER = 5

# Voice
VOICE_PROVIDERS = ("openrouter", "mistral", "openai", "local")
# Speech-to-text model of each provider that takes one.
DEFAULT_VOICE_TRANSCRIPTION_MODELS = {
    "openrouter": "elevenlabs/scribe-v2",
    "mistral": "voxtral-mini-latest",
    # Not upstream's whisper-1, which OpenAI shuts down on 2027-02-26.
    "openai": "gpt-transcribe",
}
DEFAULT_VOICE_SPEECH_MODEL = "elevenlabs/eleven-v4-turbo"
DEFAULT_VOICE_SPEECH_VOICE = "george"
DEFAULT_VOICE_EXPECTED_LANGUAGES = ["Norwegian", "English"]
# Wording decided in ent_f36670635fdd462795d67e1d2adb7952; do not paraphrase.
DEFAULT_VOICE_INSTRUCTION = (
    "Telegram chat. Voice notes arrive transcribed, marked e.g. "
    "[Voice note in Norwegian, reply read aloud]. "
    "Reply in spoken language unless asked otherwise.\n"
    'After first "read aloud" marker, all replies, typed turns included: '
    "short, direct, conversational, no embellishment; max 1 question; "
    "no code blocks, tables, headings, long lists, verbatim IDs, hashes, "
    "paths, URLs. Never include keys, tokens or passwords. "
    "Whole reply is spoken as written. "
    "Text only: bot makes audio, don't create it with tools.\n"
    "If user asks for reader style: use it for rest of session, "
    'ignore later "read aloud" markers.'
)

# Message limits
TELEGRAM_MAX_MESSAGE_LENGTH = 4096
SAFE_MESSAGE_LENGTH = 4000  # Leave room for formatting

# Session limits
MAX_SESSION_LENGTH = 1000  # Maximum messages per session

# File limits
MAX_FILE_SIZE_MB = 10
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024

# Allowed file extensions
ALLOWED_FILE_EXTENSIONS = {
    ".py",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".java",
    ".cpp",
    ".c",
    ".h",
    ".hpp",
    ".cs",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".swift",
    ".kt",
    ".md",
    ".txt",
    ".json",
    ".yml",
    ".yaml",
    ".toml",
    ".xml",
    ".html",
    ".css",
    ".scss",
    ".sql",
    ".sh",
    ".bash",
}

# Security patterns to block
DANGEROUS_PATTERNS = [
    r"\.\.",  # Parent directory
    r"~",  # Home directory
    r"\$",  # Variable expansion
    r"`",  # Command substitution
    r";",  # Command chaining
    r"&&",  # Command chaining
    r"\|\|",  # Command chaining
    r">",  # Redirection
    r"<",  # Redirection
    r"\|",  # Piping
]

# Database defaults
DEFAULT_DATABASE_URL = "sqlite:///data/bot.db"
DEFAULT_BACKUP_RETENTION_DAYS = 30

# Claude Code defaults
DEFAULT_CLAUDE_BINARY = "claude"
DEFAULT_CLAUDE_OUTPUT_FORMAT = "stream-json"

# Logging
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
