"""Keep bot secrets out of the Claude CLI and tool subprocess environments.

``claude-agent-sdk`` spawns the CLI with ``{**os.environ, **options.env}``
(``SubprocessCLITransport.connect``), and ``options.env`` can only add or
override keys. Unrelated bot secrets loaded from ``.env`` (``load_dotenv``) or
the process environment would therefore be inherited by Claude and by every
tool it runs. They are removed from ``os.environ`` once settings are loaded.

Only a denylist derived from the secret-bearing ``Settings`` fields is
removed, matching names case-insensitively. Anthropic/Claude/cloud-provider
variables are never touched.
"""

import os
import re
from typing import Dict, FrozenSet, MutableMapping, Optional, Set, get_args

import structlog
from pydantic import SecretStr

from ..config.settings import Settings

logger = structlog.get_logger()

# Settings fields that must keep reaching the Claude CLI (authentication).
_PRESERVED_FIELDS: FrozenSet[str] = frozenset({"anthropic_api_key"})
_PRESERVED_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "AWS_", "GOOGLE_", "VERTEX_")
_SECRET_NAME = re.compile(r"(secret|token|password)", re.IGNORECASE)


def _is_str_like(annotation: object) -> bool:
    if annotation in (str, SecretStr):
        return True
    return any(_is_str_like(arg) for arg in get_args(annotation))


def bot_secret_env_names() -> FrozenSet[str]:
    """Environment variable names holding bot secrets, derived from Settings."""
    names: Set[str] = set()
    for field_name, field in Settings.model_fields.items():
        if field_name in _PRESERVED_FIELDS or not _is_str_like(field.annotation):
            continue
        is_secret_type = SecretStr in (field.annotation, *get_args(field.annotation))
        if is_secret_type or _SECRET_NAME.search(field_name):
            env_name = field_name.upper()
            if not env_name.startswith(_PRESERVED_PREFIXES):
                names.add(env_name)
    return frozenset(names)


def scrub_bot_secrets(environ: Optional[MutableMapping[str, str]] = None) -> Set[str]:
    """Remove bot secrets from ``environ`` (default ``os.environ``).

    Names match in any case, as ``Settings`` reads them. Returns the names
    removed (never the values). Idempotent.
    """
    target = os.environ if environ is None else environ
    names = bot_secret_env_names()
    removed = {name for name in target if name.upper() in names}
    for name in removed:
        target.pop(name, None)
    if removed:
        logger.info(
            "Scrubbed bot secrets from process environment", names=sorted(removed)
        )
    return removed


def clean_env_snapshot(environ: Dict[str, str]) -> Dict[str, str]:
    """Return a copy of ``environ`` without bot secrets (for tests/diagnostics)."""
    names = bot_secret_env_names()
    return {k: v for k, v in environ.items() if k.upper() not in names}
