"""Recognise keys, tokens and passwords (ent_15d1ec99a95548408435e65dea039329).

One list of patterns serves both uses: tool commands shown in chat keep a short
prefix of each match, while text sent to speech loses the whole match.

Every pattern searches the original text and what they find is hidden together,
so no pattern can stop another from matching by changing the text first.
"""

import base64
import logging
import re
from typing import Iterator, List, Optional, Tuple

# The colon of a Telegram bot token, possibly percent-encoded or escaped as in
# HTML ("&#58;") or JSON ("\\u003a").
_COLON = (
    r"(?::|%(?:25)*3[Aa]"
    r"|&(?:amp;)*(?:#0{0,8}58;|#[xX]0{0,8}3[Aa];|colon;)"
    r"|\\+u003[Aa])"
)
# A token on its own. After a longer bot ID, a value of only hex digits is taken
# for a checksum, as in "<timestamp>:<sha1>".
_BARE_TOKEN = (
    r"(?:\d{8,10}"
    + _COLON
    + r"|\d{11,}"
    + _COLON
    + r"(?![0-9A-Fa-f]+(?![A-Za-z0-9_-])))[A-Za-z0-9_-]{35,}"
)

_PEM_LABEL = r"[A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
# Key material: what tells a key block from a mention of its first line.
_PEM_DATA = re.compile(r"[A-Za-z0-9+/=]{16,}")
# A quote, possibly escaped as in JSON inside a string.
_QUOTE = r"(?:\\?[\"'`])"

# Characters of a URL. Stopping at the next "://" keeps long runs of URLs fast.
_IN_URL = r"(?:[^\s@:]|:(?!//))"
_IN_PASSWORD = r"(?:[^\s:]|:(?!//))"

# "://user:" before a password. A port is not a password.
_USER = (
    r"(://(?!\[)[^\s:/]*:)"
    r"(?!\d{1,5}[.,;)\]\"'>]*(?:[\s?#]|$))"  # host:8080 and more
    r"(?!\d{1,5}/(?:" + _IN_URL + r"*/)?@)"  # host:3000/@scope
    r"(?!\d{1,5}/" + _IN_URL + r"*(?:\s|$))"  # host:8080/path and more
    r"(?=\S)"
)

_FLAG = r"((?:--token|--secret|--password|--api-key|--apikey|--auth)[= ]+)"

# A wider form of a pattern is listed beside it, not in its place: a longer
# match could otherwise swallow the marker of the next secret.
# Named groups: "guess", "basic", "env" and "quoted" are values that speech
# looks at before dropping a match. The first other group is a prefix that is
# safe to show.
_SECRET_PATTERNS: List[re.Pattern[str]] = [
    # Private key blocks. Without an end line, only the key lines that follow.
    re.compile(
        r"(?P<pem>-----BEGIN "
        + _PEM_LABEL
        +
        # The body stops at the next BEGIN, which keeps long replies fast.
        r"(?:(?:(?!-----BEGIN )[\s\S])*?-----END "
        + _PEM_LABEL
        + r"|(?:(?:\s|\\[rn])*[A-Za-z0-9+/=]{16,})*))"
    ),
    # JSON Web Tokens. Matched from the start of the run before the first dot,
    # without consuming it, which stays fast and finds a token after "\n" or
    # "%20". The secret starts at "eyJ".
    re.compile(r"(?<![\w-])(?=(?P<head>[\w-]{8,})(?P<rest>\.eyJ[\w-]{5,}\.[\w-]*))"),
    # Telegram bot tokens, also inside api.telegram.org/bot<token>/ URLs
    re.compile(r"(?:(?<!\d)|(?<=%[0-9A-Fa-f]{2}))" + _BARE_TOKEN),
    # Quoted password, token, secret and API key assignments, also as
    # config["password"] = "...", password: str = "..." and password := "..."
    re.compile(
        r"(?i)((?<![\w-])" + _QUOTE + r"?[\w-]*"
        r"(?:password|passord(?:et)?|passwd|pwd|secret|token|api[_-]?key"
        r"|access[_-]?key)(?:[_-]?key)?" + _QUOTE + r"?\]?"
        r"(?:\s*:\s*(?:str|string|Optional\[str\]|SecretStr)\b)?"
        r"\s*(?::=|=|:)\s*)"
        r"(?P<quoted>\\\"[^\"\\\n]{6,}\\\"|\"[^\"\n]{6,}\"|'[^'\n]{6,}'"
        r"|`[^`\n]{6,}`)"
    ),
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
    re.compile(_FLAG + r"['\"]?(?P<guess>[A-Za-z0-9+/_.:-]{8,})['\"]?"),
    # The same, for values with other symbols, such as "!"
    re.compile(_FLAG + r"['\"]?(?![$<{])(?P<guess>[^\s'\"`]{8,})['\"]?"),
    # Inline env assignments like KEY=value
    re.compile(
        r"((?:TOKEN|SECRET|PASSWORD|API_KEY|APIKEY|AUTH_TOKEN|PRIVATE_KEY"
        r"|ACCESS_KEY|CLIENT_SECRET|WEBHOOK_SECRET)"
        r"=)['\"]?(?P<env>[^\s'\"]{8,})['\"]?"
    ),
    # Bearer / Basic auth headers
    re.compile(
        r"(Bearer )(?P<guess>[A-Za-z0-9+/_.:-]{8,})"
        r"|(Basic )(?P<basic>[A-Za-z0-9+/=]{8,})"
    ),
    # A Bearer token with padding or "~"
    re.compile(r"(Bearer )(?P<guess>[A-Za-z0-9+/_.:=~-]{8,})"),
    # Connection strings with credentials  user:pass@host
    re.compile(_USER + r"(?P<login>" + _IN_PASSWORD + r"{4,})(@)"),
    # A password may hold spaces, up to the first "@". Only for tool commands:
    # in prose this runs from any URL with a port to a later "@".
    re.compile(_USER + r"(?P<spaced>[^@\n]{4,200})(@)"),
]

# Bot tokens as they reach logs and error text: in full, or after "/bot" in any
# length.
_BOT_TOKEN_IN_LOG = re.compile(
    r"(?<=bot)\d+" + _COLON + r"[A-Za-z0-9_-]+|(?<!\d)" + _BARE_TOKEN
)


def redact_bot_tokens(text: str) -> str:
    """Replace Telegram bot tokens, leaving the rest of the text as it is."""
    return _BOT_TOKEN_IN_LOG.sub("***", text)


def error_text(error: object) -> str:
    """The text of an error, fit to be shown in chat or kept in a record.

    A Telegram error can quote the requested URL, which holds the bot token.
    Redact before cutting the text short, so that no part of a token is left.
    """
    return redact_bot_tokens(str(error))


class BotTokenRedactingFormatter(logging.Formatter):
    """Remove bot tokens from whatever another formatter produces.

    Working on the finished line covers messages, arguments and tracebacks of
    every logger, including those of libraries.
    """

    def __init__(self, inner: logging.Formatter) -> None:
        super().__init__()
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        return redact_bot_tokens(self._inner.format(record))


# Longer than any marker, such as "WEBHOOK_SECRET=" or "-----BEGIN ".
_MARKER_LENGTH = 24

# A value that only stands for a secret.
_PLACEHOLDER = re.compile(
    r"<[^<>]*>|\$\{?[A-Z_]+\}?|\$\(.*|\.{3,}|\*+|your[-_ ][\w -]*"
    r"|(?:os\.environ|os\.getenv|process\.env)\b.*|string|none|null",
    re.IGNORECASE,
)
# What a "login" value starts with when it is really a port and a path.
_PORT_AND_PATH = re.compile(r"\d{1,5}/")
# What follows "sk-" in words such as "task-specific-loader-v2".
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+|v?\d{1,8}")
# "\n" or "%3D" written out just before a key.
_ESCAPE = re.compile(r"(?:\\[A-Za-z]|%[0-9A-Fa-f]{2})$")

# Where a secret is, and where the prefix that may be shown ends.
_Found = Tuple[int, int, str, int]


def redact_secrets(text: str) -> str:
    """Replace likely secrets/credentials with redacted placeholders."""
    found = _find(text, speech=False)
    parts: List[str] = []
    done = 0
    for start, end, group in _merge(found):
        # Keep the shortest prefix, unless another secret starts inside it.
        prefix, prefix_end = min(
            ((p, stop) for s, _, p, stop in group if s == start),
            key=lambda item: len(item[0]),
        )
        if any(start < s < prefix_end for s, _, _, _ in group):
            prefix = ""
        parts += [text[done:start], prefix, "***"]
        done = end
    return "".join(parts) + text[done:]


def remove_secrets(text: str) -> str:
    """Drop likely secrets/credentials altogether, leaving prose alone."""
    parts: List[str] = []
    done = 0
    for start, end, _ in _merge(_find(text, speech=True)):
        parts.append(text[done:start])
        done = end
    return "".join(parts) + text[done:]


def _find(text: str, *, speech: bool) -> List[_Found]:
    """Every match of every pattern that is a secret."""
    found: List[_Found] = []
    for pattern in _SECRET_PATTERNS:
        for match in _matches(pattern, text):
            span = _secret_span(match, text)
            if span is None or (speech and _is_harmless(match)):
                continue
            prefix, prefix_end = _prefix(match)
            found.append((*span, prefix, prefix_end))
    return found


def _matches(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """Matches of a pattern, including one that starts in the end of another.

    A value can end with the marker of the next secret, as in "--token a=Bearer
    x", so each search starts again shortly before the last match ended.
    """
    position = 0
    while match := pattern.search(text, position):
        yield match
        position = max(match.start() + 1, match.end() - _MARKER_LENGTH)


def _merge(found: List[_Found]) -> List[Tuple[int, int, List[_Found]]]:
    """Join overlapping matches, so that all of each is hidden."""
    merged: List[Tuple[int, int, List[_Found]]] = []
    for item in sorted(found):
        if merged and item[0] < merged[-1][1]:
            start, end, group = merged[-1]
            group.append(item)
            merged[-1] = (start, max(end, item[1]), group)
        else:
            merged.append((item[0], item[1], [item]))
    return merged


def _secret_span(match: re.Match[str], text: str) -> Optional[Tuple[int, int]]:
    """Where the secret is, or None if the match is not one after all."""
    groups = match.groupdict()
    if "head" in groups:
        at = match["head"].find("eyJ")
        if at < 0 or len(match["head"]) - at < 8:
            return None
        return match.start() + at, match.end("rest")
    if "pem" in groups and not _PEM_DATA.search(match[0]):
        return None
    if match[0].startswith("sk-") and _is_part_of_a_word(match, text):
        return None
    return match.span()


def _is_part_of_a_word(match: re.Match[str], text: str) -> bool:
    """Whether "sk-" ends a word such as "task-" and only words follow."""
    start = match.start()
    if not text[:start][-1:].isalnum() or _ESCAPE.search(
        text[max(0, start - 3) : start]
    ):
        return False
    return all(_WORD.fullmatch(part) for part in re.split(r"[-_]", match[0]) if part)


def _prefix(match: re.Match[str]) -> Tuple[str, int]:
    """The part of a match that may be shown, and where it ends."""
    named = set(match.re.groupindex.values())
    for index, group in enumerate(match.groups(), start=1):
        if group is not None and index not in named:
            return group, match.end(index)
    return "", match.start()


def _is_harmless(match: re.Match[str]) -> bool:
    """Whether the value is plainly not a secret, so speech can keep it."""
    groups = match.groupdict()
    if "spaced" in groups:
        return True
    login = groups.get("login")
    if login is not None:
        # "user:password@host" describes the form of a connection string.
        return (
            login.lower() in ("password", "passord")
            or bool(_PLACEHOLDER.fullmatch(login))
            # A port and a path, as in host:4873/lodash@4.17.21
            or bool(_PORT_AND_PATH.match(login))
        )
    basic = groups.get("basic")
    if basic is not None:
        return not (_is_credentials(basic) or _looks_random(basic))
    quoted = groups.get("quoted")
    if quoted is not None:
        value = quoted.strip("\\\"'`")
        words = value.split()
        # A phrase, such as a button label, unless a word in it looks like a key.
        if len(words) > 1:
            return not any(len(w) >= 6 and _looks_random(w) for w in words)
        return bool(_PLACEHOLDER.fullmatch(value))
    env = groups.get("env")
    if env is not None:
        # The value stops at a quote: os.environ["KEY"] leaves "os.environ[".
        return bool(_PLACEHOLDER.fullmatch(env.rstrip(".,;:)`")))
    value = groups.get("guess")
    if value is None or "=" in match[0]:
        return False
    if match[0].startswith("--"):
        word = value.rstrip(".,:;-")
        # Capitals inside, as in SuperSecretPass, are not how words look.
        return word[1:] == word[1:].lower() and not _looks_random(value)
    return not _looks_random(value)


def _looks_random(value: str) -> bool:
    """Tell a token from a word such as "authentication"."""
    value = value.rstrip(".:-")
    if any(c.isdigit() or c in "+=" for c in value):
        return True
    rest = value[1:]
    mixed = rest != rest.lower() and rest != rest.upper()
    return mixed and len(value) >= 24


def _is_credentials(value: str) -> bool:
    """Whether a Basic value decodes to user:password."""
    try:
        decoded = base64.b64decode(value + "=" * (-len(value) % 4), validate=True)
        return ":" in decoded.decode("utf-8")
    except ValueError:
        return False
