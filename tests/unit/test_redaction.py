"""Secret patterns: tool progress shown in chat, and text sent to speech."""

import re
import time
from typing import List

import pytest

from src.utils.redaction import redact_bot_tokens, redact_secrets, remove_secrets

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


def test_password_starting_with_a_number_is_not_taken_for_a_port():
    command = "postgres://u:2024Summer!@h"

    assert "2024Summer!" not in remove_secrets(command)
    assert "2024Summer!" not in redact_secrets(command)


def test_password_with_a_space_is_hidden_in_tool_progress_only():
    command = f"mysql://root:pa {KEY}@db"

    assert KEY not in redact_secrets(command)
    assert remove_secrets(command) == command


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


@pytest.mark.parametrize(
    "text",
    [
        "Open `http://localhost:8080` and then email ola@example.com.",
        "Serveren kjører på **http://localhost:8080**, og @arne har tilgang.",
        "Visit http://localhost:8080! Then ping @arne.",
        "Se (http://localhost:3000): kontakt kari@example.no.",
        "Kjør mot http://localhost:{port} og send til drift@example.com.",
        "Run `redis://localhost:6379` then `ssh deploy@server`.",
        "Image: docker://registry:latest and tag it with name@sha256.",
        'The button label is Password: "Show password" on the login page.',
        'In short, the secret: "keep functions small and focused".',
        "Passordet: 'minst åtte tegn' står det i kravene.",
    ],
)
def test_prose_near_urls_and_quoted_phrases_is_spoken(text):
    assert remove_secrets(text) == text


# Replies of the kind Claude gives about this repository.
REPLIES = [
    "Alle 736 testene er grønne. Jeg har pushet til `feat/32-spoken-replies`.",
    "Commit 005ae6290b2539713518633ea1a10ba37d9a9692 ligger på **development**.",
    "I rebased onto `e54bcf0` and force-pushed; CI is running on #38.",
    "API-serveren lytter på http://127.0.0.1:8080/health. Vil du at jeg tester den?",
    "The webhook is at `POST http://localhost:8080/webhooks/github`, "
    "signed with `GITHUB_WEBHOOK_SECRET`.",
    "Sett `OPENROUTER_API_KEY` i `.env`, så virker talemeldingene.",
    "Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_BOT_USERNAME`; both are required.",
    "Token-autentisering slås på med `ENABLE_TOKEN_AUTH=true` og "
    "`AUTH_TOKEN_SECRET`.",
    "**Short answer:** the token is a `SecretStr`, so it never reaches the logs.",
    "Passordet lagres ikke. Token-hashen ligger i tabellen `user_tokens`.",
    "The rate limiter uses a token bucket: 10 requests per 60 seconds.",
    "`max_tokens: 4096` is not set here; the SDK decides.",
    "Spør @arne eller send e-post til arne@example.com hvis nøkkelen mangler.",
    "Ask @sn3akyLynx to merge; the PR is https://github.com/sn3akyLynx/"
    "claude-code-telegram/pull/38.",
    "Clone with `git clone git@github.com:sn3akyLynx/claude-code-telegram.git`.",
    "Docs are at https://openrouter.ai/docs/guides/overview/multimodal/tts.",
    "Bot-API-et ligger på https://api.telegram.org, og filgrensen er 20 MB.",
    "- `ALLOWED_USERS`: comma-separated IDs\n- `APPROVED_DIRECTORY`: the sandbox",
    "Jeg fant tre ting:\n1. Tokenet utløper.\n2. Loggen er full.\n3. Testen feiler.",
    "`SecurityValidator` blocks `.env`, `.ssh`, `id_rsa` and `.pem` files.",
    "The auth header is `Authorization: Bearer <token>` for generic webhooks.",
    "Bearer-autentisering brukes for andre leverandører enn GitHub.",
    "GitHub uses HMAC-SHA256, not Basic authentication.",
    "Kjør `poetry run pytest -k test_name -v` for å teste én ting.",
    "Use `--token` to pass it, or leave it out and the bot reads the environment.",
    "The secret is compared with `hmac.compare_digest`, which is timing safe.",
    "I set `password = None` as the default in `create_test_config`.",
    'Feilen var `KeyError: "token"` i `src/security/auth.py`, linje 112.',
    'The config key is `"api_key": null` until you set one.',
    "Database: `sqlite:///data/bot.db`. Ingen passord trengs.",
    "Proxy-URL-en har formen `http://bruker:passord@vert:port`.",
    "Redis would be `redis://localhost:6379/0`; we do not use it, @arne.",
    "Versjon 1.3.0 er ute. Neste blir 1.4.0 (tag `v1.4.0`).",
    "The session ID is stored per user and directory, so `/new` resets it.",
    "Du kan slå av stemmen med `ENABLE_VOICE_REPLIES=false`.",
    "Secrets such as API keys: never commit them. Passwords: same rule.",
]


@pytest.mark.parametrize("reply", REPLIES)
def test_realistic_replies_are_spoken_unaltered(reply):
    assert remove_secrets(reply) == reply


@pytest.mark.parametrize(
    "text",
    [
        "Fetch http://localhost:4873/lodash@4.17.21 first.",
        "GET http://server:8080/api/users/ola@firma.no returns the user.",
        "Try http://localhost:8080/users?email=ola@firma.no now.",
        "It is served at http://localhost:8080/npm/vue@3/dist today.",
    ],
)
def test_port_with_a_later_at_sign_is_spoken(text):
    assert remove_secrets(text) == text


def test_tool_progress_still_hides_what_follows_a_port_up_to_an_at_sign():
    command = "curl http://localhost:4873/lodash@4.17.21"
    assert redact_secrets(command) == "curl http://localhost:***4.17.21"


_SECRET_PART = "AAH-abcdefghijklmnopqrstuvwxyz_01234"
_TOKEN_FORMS = {
    "long id": f"123456789012345:{_SECRET_PART}",
    "html decimal": f"123456789&#58;{_SECRET_PART}",
    "html hex": f"123456789&#x3A;{_SECRET_PART}",
    "html named": f"123456789&colon;{_SECRET_PART}",
    "json": f"123456789\\u003a{_SECRET_PART}",
    "json twice": f"123456789\\\\u003A{_SECRET_PART}",
    "url long id": f"https://h/bot123456789012&#58;{_SECRET_PART}/x",
}


@pytest.mark.parametrize("redact", [redact_secrets, remove_secrets, redact_bot_tokens])
@pytest.mark.parametrize("form", _TOKEN_FORMS)
def test_token_forms_are_hidden(redact, form):
    out = redact(f"see {_TOKEN_FORMS[form]} now")

    assert "abcdefghij" not in out
    assert out.startswith("see ") and out.endswith("now")


@pytest.mark.parametrize("redact", [redact_secrets, remove_secrets, redact_bot_tokens])
@pytest.mark.parametrize(
    "text",
    [
        "at 12:30:45 user 123456789:short and ip 1.2.3.4:8080",
        "cache 1703412345678:da39a3ee5e6b4b0d3255bfef95601890afd80709 written",
        "id 123456789012&#58; see the notes",
        "our robot123456789012: AbsolutelyNothingSecretHereAtAllOkay",
        "key 1234567\\u003aAbcdefghijklmnopqrstuvwxyz_0123456789",
    ],
)
def test_ordinary_text_is_left_alone(redact, text):
    assert redact(text) == text
