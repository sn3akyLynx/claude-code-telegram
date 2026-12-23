"""Secret patterns: tool progress shown in chat, and text sent to speech."""

import re
import time
from typing import List

import pytest

from src.utils.redaction import redact_secrets, remove_secrets

# development's implementation before the patterns moved (e54bcf0), verbatim:
# nothing it hid may show now.
_SECRET_PATTERNS: List[re.Pattern[str]] = [
    # API keys / tokens (sk-ant-..., sk-..., ghp_..., gho_..., github_pat_..., xoxb-...)
    re.compile(
        r"(sk-ant-api\d*-[A-Za-z0-9_-]{10})[A-Za-z0-9_-]*"
        r"|(sk-[A-Za-z0-9_-]{20})[A-Za-z0-9_-]*"
        r"|(ghp_[A-Za-z0-9]{5})[A-Za-z0-9]*"
        r"|(gho_[A-Za-z0-9]{5})[A-Za-z0-9]*"
        r"|(github_pat_[A-Za-z0-9_]{5})[A-Za-z0-9_]*"
        r"|(xoxb-[A-Za-z0-9]{5})[A-Za-z0-9-]*"
    ),
    # AWS access keys
    re.compile(r"(AKIA[0-9A-Z]{4})[0-9A-Z]{12}"),
    # Generic long hex/base64 tokens after common flags/env patterns
    re.compile(
        r"((?:--token|--secret|--password|--api-key|--apikey|--auth)"
        r"[= ]+)['\"]?[A-Za-z0-9+/_.:-]{8,}['\"]?"
    ),
    # Inline env assignments like KEY=value
    re.compile(
        r"((?:TOKEN|SECRET|PASSWORD|API_KEY|APIKEY|AUTH_TOKEN|PRIVATE_KEY"
        r"|ACCESS_KEY|CLIENT_SECRET|WEBHOOK_SECRET)"
        r"=)['\"]?[^\s'\"]{8,}['\"]?"
    ),
    # Bearer / Basic auth headers
    re.compile(r"(Bearer )[A-Za-z0-9+/_.:-]{8,}" r"|(Basic )[A-Za-z0-9+/=]{8,}"),
    # Connection strings with credentials  user:pass@host
    re.compile(r"://([^:]+:)[^@]{4,}(@)"),
]


def _redact_secrets(text: str) -> str:
    """Replace likely secrets/credentials with redacted placeholders."""
    result = text
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub(
            lambda m: next((g + "***" for g in m.groups() if g is not None), "***"),
            result,
        )
    return result


KEY = "Zq9xK2mP7wL4"
HEX = "0f1e2d3c4b5a6978" * 4
LONG = "Ab1dE2fG3h" * 9

# (tool command, the secret part of it)
HIDDEN_BEFORE = [
    (f"psql postgres://admin:aB3/{KEY}@db/x", KEY),
    (f"git clone https://user:ab/cd+{KEY}@host/r.git", KEY),
    (f"mysql://root:pa {KEY}@db", KEY),
    (f"postgres://admin:{KEY} x@db", KEY),
    (f"ftp://me@example.com:{KEY}@host", KEY),
    (f"postgres://admin:1234/{KEY}@db", KEY),
    (f'echo -e "key\\nsk-ant-api03-{LONG}"', LONG[12:]),
    (f'curl "https://x?k=a%3Dsk-or-v1-{HEX}"', HEX[24:]),
    (f"echo KEYsk-{LONG}", LONG[24:]),
    (f"x\\nghp_{LONG}", LONG[8:]),
    (f"a%3Dgho_{LONG}", LONG[8:]),
    (f"a%3Dgithub_pat_{LONG}", LONG[8:]),
    (f"tokenxoxb-{LONG}", LONG[8:]),
    (f"sk-{LONG}", LONG[24:]),
    ("aws AKIAIOSFODNN7EXAMQLE", "FODNN7EXAMQLE"),
    (f"cli --token {KEY}", KEY),
    (f"cli --token=abcdefgh,--password {KEY}", KEY),
    (f"curl -H 'Bearer token=x Basic {KEY}'", KEY),
    (f"curl -H 'Bearer token=SECRETBasic {KEY}'", KEY),
    (f"cli --password='{KEY}'", KEY),
    (f'cli --password "{KEY} more"', KEY),
    (f'grep "password=" --token "{KEY}"', KEY),
    (f"cli --auth correcthorse{KEY}", KEY),
    (f"export GITHUB_TOKEN={KEY}", KEY),
    (f'TOKEN="{KEY}"', KEY),
    (f"PASSWORD='{KEY} ij'", KEY),
    (f"PASSWORD=<{KEY}>", KEY),
    (f"API_KEY=os.environ_{KEY}", KEY),
    (f"curl -H 'Authorization: Bearer {KEY}'", KEY),
    ("curl -H 'Authorization: Bearer abcdefghijkl'", "abcdefghijkl"),
    ("curl -H 'Authorization: Basic dXNlcjpwYXNz'", "dXNlcjpwYXNz"),
]


@pytest.mark.parametrize("command, secret", HIDDEN_BEFORE)
def test_nothing_hidden_before_shows_in_tool_progress(command, secret):
    assert secret not in _redact_secrets(command), "not a case the old code hid"
    assert secret not in redact_secrets(command)


@pytest.mark.parametrize(
    "command",
    [
        f"psql postgres://admin:aB3/{KEY}@db/x",
        f"git clone https://user:ab/cd+{KEY}@host/r.git",
        f"mysql://root:pa {KEY}@db",
        # A value that ends with the next marker.
        f"cli TOKEN=abcdefghBearer {KEY}",
        f"cli Bearer abcdefgh.:Basic {KEY}",
        f"cli PASSWORD=abcdefghTOKEN='{KEY}'",
        f"redis://:{KEY}@localhost",
        f"postgres://admin:p@{KEY}@db",
        f'echo -e "key\\nsk-ant-api03-{LONG}{KEY}"',
        f"a%3Dsk-or-v1-{HEX}{KEY}",
        f"x\\nghp_{KEY}",
        f"a%20712345678:AA{KEY}{HEX[:21]}%3D",
        f"a%20eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.{KEY}",
        f"{LONG}.eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.{KEY}",
        f'{{"msg": "-----BEGIN PRIVATE KEY-----\\n{LONG}\\n{KEY}{HEX}"}}',
        f'config["password"] = "{KEY}"',
        f"os.environ['API_KEY'] = '{KEY}'",
        f'\\"password\\": \\"{KEY}\\"',
        f'PASSWORD: str = "{KEY}"',
        f'password := "{KEY}"',
        f'passordet: "{KEY}"',
        f'password = "min hemmelige {KEY}"',
        f"PASSWORD='abcdefgh {KEY}'",
        f"--password SuperSecretPass{KEY}",
    ],
)
def test_secret_is_dropped_from_speech_and_tool_progress(command):
    assert KEY not in remove_secrets(command)
    assert KEY not in redact_secrets(command)


def test_value_with_capitals_after_a_flag_is_a_secret():
    assert remove_secrets("run --password SuperSecretPass now") == "run  now"


@pytest.mark.parametrize(
    "text",
    [
        "See http://localhost:8080 and mail arne@example.com about it.",
        "See http://localhost:8080, then mail arne@example.com.",
        "Open http://localhost:8080/health and mail arne@example.com.",
        "Docs: http://example.com: ask arne@example.com.",
        "The dev server serves http://localhost:3000/@vite/client now.",
        "git+ssh://git@host:2222/repo, owned by arne@example.com.",
        "The task-specific-configuration-loader and disk-usage-report-generator-v2.",
    ],
)
def test_ordinary_text_is_left_alone_in_both(text):
    assert remove_secrets(text) == text
    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "It starts with -----BEGIN PRIVATE KEY----- and ends with "
        "-----END PRIVATE KEY-----.",
        'In code: API_KEY=os.environ["API_KEY"] reads it.',
        "Set PASSWORD=<your-password> in the env file.",
        'Write token = "your-token-here" as a placeholder.',
        'In the schema, "password": "string" is required.',
        "Pass --token <your-token> on the command line.",
        "Set TOKEN=${GITHUB_TOKEN} first.",
        "Run it with --auth required, or --password-stdin.",
    ],
)
def test_placeholders_and_mentions_are_spoken(text):
    assert remove_secrets(text) == text


ADVERSARIAL = [
    "a", "a-", "password", "password-", "token_", '"', "'", "`", 'password = "',
    'password="a', "password: str ", "eyJ", "eyJ-", "eyJaaaaa.", "-eyJaaaaa.eyJaaaaa",
    "a.eyJ", "sk-", "1", "1234567890:", "%20", "://", "://a:", "://a:aaaa ",
    "://:aaaa", "://:1/", "://a:1/a", "://a:1234", "://a@", "-----BEGIN PRIVATE KEY-----", "-----BEGIN PRIVATE KEY-----\n",
    "A" * 16 + " ", "Bearer ", "Basic ", "--password ", "--password===", "TOKEN=",
    "token: ", "token                 ", " ", "\n", "\\n", "= ", "[", "]",
]  # fmt: skip


def test_adversarial_input_does_not_stall_any_pattern():
    size = 100_000
    texts = [(unit * (size // len(unit) + 1))[:size] for unit in ADVERSARIAL]
    openers = ["-----BEGIN PRIVATE KEY-----", "password", 'password = "', "TOKEN="]
    texts += [
        opener + filler * size for opener in openers for filler in (" ", "a", "A")
    ]

    for text in texts:
        started = time.perf_counter()
        remove_secrets(text)
        redact_secrets(text)
        # Generous: the quadratic pattern this guards against took over 8 s.
        assert time.perf_counter() - started < 3, repr(text[:60])
