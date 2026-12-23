"""Recognise keys, tokens and passwords (ent_15d1ec99a95548408435e65dea039329).

One list of patterns serves both uses: tool commands shown in chat keep a short
prefix of each match, while text sent to speech loses the whole match.
"""

import base64
import re
from typing import List

# Patterns that look like secrets/credentials. Private keys, JWTs and Telegram
# tokens come first, so that no other pattern cuts a piece out of one.
_SECRET_PATTERNS: List[re.Pattern[str]] = [
    # Private key blocks. Without an end line, only the key lines that follow.
    re.compile(
        r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
        # The body stops at the next BEGIN, which keeps long replies fast.
        r"(?:(?:(?!-----BEGIN )[\s\S])*?-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
        r"|(?:\s*[A-Za-z0-9+/=]{16,})*)"
    ),
    # JSON Web Tokens
    re.compile(r"(?<![A-Za-z0-9])eyJ[\w-]{5,}\.eyJ[\w-]{5,}\.[\w-]*"),
    # Telegram bot tokens, also inside api.telegram.org/bot<token>/ URLs
    re.compile(r"(?<!\d)\d{8,10}:[A-Za-z0-9_-]{35,}"),
    # Quoted password, token, secret and API key assignments
    re.compile(
        r"(?i)(?<![\w-])[\"'`]?[\w-]*(?:password|passord|passwd|pwd|secret|token"
        r"|api[_-]?key|access[_-]?key)(?:[_-]?key)?[\"'`]?\s*[=:]\s*"
        r"(?:\"[^\"\s]{6,}\"|'[^'\s]{6,}'|`[^`\s]{6,}`)"
    ),
    # API keys / tokens (sk-ant-..., sk-..., ghp_..., gho_..., github_pat_..., xoxb-...)
    re.compile(
        r"(?<![A-Za-z0-9])(?:"
        r"(sk-ant-api\d*-[A-Za-z0-9_-]{10})[A-Za-z0-9_-]*"
        r"|(sk-[A-Za-z0-9_-]{20})[A-Za-z0-9_-]*"
        r"|(ghp_[A-Za-z0-9]{5})[A-Za-z0-9]*"
        r"|(gho_[A-Za-z0-9]{5})[A-Za-z0-9]*"
        r"|(github_pat_[A-Za-z0-9_]{5})[A-Za-z0-9_]*"
        r"|(xoxb-[A-Za-z0-9]{5})[A-Za-z0-9-]*"
        r")"
    ),
    # AWS access keys
    re.compile(r"(AKIA[0-9A-Z]{4})[0-9A-Z]{12}"),
    # Generic long hex/base64 tokens after common flags/env patterns
    re.compile(
        r"((?:--token|--secret|--password|--api-key|--apikey|--auth)"
        r"[= ]+)['\"]?(?![$<{])(?P<guess>[^\s'\"`]{8,})['\"]?"
    ),
    # Inline env assignments like KEY=value
    re.compile(
        r"((?:TOKEN|SECRET|PASSWORD|API_KEY|APIKEY|AUTH_TOKEN|PRIVATE_KEY"
        r"|ACCESS_KEY|CLIENT_SECRET|WEBHOOK_SECRET)"
        r"=)['\"]?[^\s'\"]{8,}['\"]?"
    ),
    # Bearer / Basic auth headers
    re.compile(
        r"(Bearer )(?P<guess>[A-Za-z0-9+/_.:=~-]{8,})"
        r"|(Basic )(?P<basic>[A-Za-z0-9+/=]{8,})"
    ),
    # Connection strings with credentials  user:pass@host
    re.compile(r"://([^\s:/@]*:)[^\s/]{4,}(@)"),
]


def redact_secrets(text: str) -> str:
    """Replace likely secrets/credentials with redacted placeholders."""
    result = text
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub(_keep_prefix, result)
    return result


def remove_secrets(text: str) -> str:
    """Drop likely secrets/credentials altogether, leaving prose alone."""
    result = text
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub(_drop, result)
    return result


def _keep_prefix(match: re.Match[str]) -> str:
    groups = match.groupdict()
    # The named groups mark values, which must not be kept as a prefix.
    values = {match.re.groupindex[name] for name in groups}
    for index, group in enumerate(match.groups(), start=1):
        if group is not None and index not in values:
            return group + "***"
    return "***"


def _drop(match: re.Match[str]) -> str:
    """Remove a match, unless the value after a loose marker is just a word."""
    groups = match.groupdict()
    basic = groups.get("basic")
    if basic is not None:
        return "" if _is_credentials(basic) or _looks_random(basic) else match[0]
    value = groups.get("guess")
    if value is None or "=" in match[0] or _looks_random(value):
        return ""
    return match[0]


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
