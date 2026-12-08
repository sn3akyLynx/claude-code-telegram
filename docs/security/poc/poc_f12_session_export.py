"""F-12: session HTML export did not escape content; export callback was broken.

Original PoC: a ``<script>`` in a stored message survived into the exported HTML
file, and the callback called ``export_session(claude_session_id, format)``
against a method taking ``(user_id, session_id, ExportFormat)``.

Checks:
  A. a battery of hostile Markdown payloads through the exporter's HTML
     conversion; the output is parsed with ``html.parser`` and must contain no
     <script>/<iframe>/<svg>/<img>/etc. elements, no ``on*`` attributes and no
     non-http(s)/mailto hrefs (only generated <a href> are tolerated);
  B. the callback's call into ``export_session`` must match
     ``(user_id, session_id, ExportFormat)`` and the requested format;
  C. informational: end-to-end export from a real SQLite storage.
"""

import asyncio
from html.parser import HTMLParser
from unittest.mock import AsyncMock, MagicMock

from _common import tmpdir, verdict

PAYLOADS = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "# <svg/onload=alert(1)>",
    "[click](javascript:alert(1))",
    "[click](JaVa\tScRiPt:alert(1))",
    '[x](https://ok.example/"onmouseover="alert(1))',
    "`</code><script>alert(2)</script>`",
    "```\n</pre><script>alert(3)</script>\n```",
    "**<iframe src=//evil.example></iframe>**",
    "\x000\x00 forged placeholder <script>alert(4)</script>",
]
SAFE_TAGS = {
    "p",
    "br",
    "strong",
    "em",
    "code",
    "pre",
    "hr",
    "a",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}


class Audit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.problems = []

    def handle_starttag(self, tag, attrs):
        if tag not in SAFE_TAGS:
            self.problems.append(f"<{tag}> element")
        for name, value in attrs:
            if name.lower().startswith("on"):
                self.problems.append(f"{name}= attribute on <{tag}>")
            if name.lower() == "href" and not (value or "").lower().startswith(
                ("http://", "https://", "mailto:")
            ):
                self.problems.append(f"unsafe href {value!r}")


def audit(markup: str):
    parser = Audit()
    parser.feed(markup)
    return parser.problems


async def main():
    from src.bot.features.session_export import ExportFormat, SessionExporter
    from src.bot.handlers import callback

    findings, notes = [], []
    exporter = SessionExporter(storage=None)

    # A. HTML conversion
    for payload in PAYLOADS:
        problems = audit(exporter._markdown_to_html(payload))
        if problems:
            findings.append(f"payload {payload[:28]!r}: {sorted(set(problems))}")

    # B. callback arguments
    mock_exporter = MagicMock()
    mock_exporter.export_session = AsyncMock(side_effect=RuntimeError("stop"))
    query = MagicMock()
    query.from_user.id = 42
    query.edit_message_text = AsyncMock()
    features = MagicMock()
    features.get_session_export.return_value = mock_exporter
    context = MagicMock()
    context.bot_data = {"features": features}
    context.user_data = {"claude_session_id": "sess-1"}
    await callback.handle_export_callback(query, "html", context)
    args = mock_exporter.export_session.await_args
    got = tuple(args.args) if args else None
    expected_ok = (
        got is not None
        and len(got) == 3
        and got[0] == 42
        and got[1] == "sess-1"
        and (got[2] == ExportFormat.HTML or getattr(got[2], "value", got[2]) == "html")
        and isinstance(got[2], ExportFormat)
    )
    notes.append(f"callback -> export_session{got!r}")
    if not expected_ok:
        findings.append(
            "callback arguments do not match export_session(user_id, session_id, ExportFormat)"
        )

    # C. end-to-end (informational for the baseline, which cannot read sessions)
    from datetime import UTC, datetime

    from src.storage.facade import Storage
    from src.storage.models import MessageModel

    work = tmpdir("poc-f12-")
    store = Storage(f"sqlite:///{work / 'poc.db'}")
    await store.initialize()
    await store.get_or_create_user(42, "poc")
    await store.create_session(42, str(work), "abcdef12-poc")
    await store.messages.save_message(
        MessageModel(
            session_id="abcdef12-poc",
            user_id=42,
            timestamp=datetime.now(UTC),
            prompt="<script>alert(1)</script>",
            response="**ok** <img src=x onerror=alert(1)>",
        )
    )
    try:
        result = await SessionExporter(store).export_session(
            42, "abcdef12-poc", ExportFormat.HTML
        )
        template_tags = {
            f"<{t}> element"
            for t in (
                "html",
                "head",
                "meta",
                "title",
                "style",
                "body",
                "div",
                "span",
                "h1",
                "h2",
                "h3",
                "h4",
                "h5",
                "h6",
                "p",
                "br",
                "strong",
                "code",
                "pre",
                "hr",
                "ul",
                "li",
                "em",
            )
        }
        problems = [p for p in audit(result.content) if p not in template_tags]
        notes.append(
            f"end-to-end HTML export produced; unexpected markup: {problems or 'none'}"
        )
        if problems or "<script" in result.content.lower():
            findings.append(f"exported artifact contains active markup: {problems}")
    except Exception as exc:
        notes.append(f"end-to-end export failed: {type(exc).__name__}: {exc}")
        findings.append("session export cannot produce an artifact (functional defect)")
    await store.close()

    verdict(
        bool(findings),
        "; ".join(findings)[:300] or "all payloads neutralized, callback correct",
        notes + findings,
    )


asyncio.run(main())
