"""Tests for session export (HTML safety, formats) and the export callback."""

import json
import re
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.bot.features.session_export import ExportFormat, SessionExporter
from src.bot.handlers import callback
from src.storage.facade import Storage
from src.storage.models import MessageModel

USER_ID = 42
SESSION_ID = "abcdef12-session"


@pytest.fixture
async def storage(tmp_path):
    store = Storage(f"sqlite:///{tmp_path / 'test.db'}")
    await store.initialize()
    await store.get_or_create_user(USER_ID, "tester")
    await store.get_or_create_user(7, "other")
    await store.create_session(USER_ID, "/tmp/proj", SESSION_ID)
    yield store
    await store.close()


async def _add(storage, prompt, response):
    await storage.messages.save_message(
        MessageModel(
            session_id=SESSION_ID,
            user_id=USER_ID,
            timestamp=datetime.now(UTC),
            prompt=prompt,
            response=response,
        )
    )


@pytest.fixture
def exporter(storage):
    return SessionExporter(storage)


def test_malicious_markup_is_escaped(exporter):
    payload = (
        "<script>alert(1)</script>\n\n"
        "<img src=x onerror=alert(1)>\n\n"
        '"><svg onload=alert(1)>\n\n'
        "[x](javascript:alert(1)) [y](data:text/html,<b>) [z](  JaVaScRiPt:x)"
    )
    out = exporter._markdown_to_html(payload)
    assert "<script" not in out
    assert "<img" not in out
    assert "<svg" not in out
    assert "<a " not in out
    assert "href" not in out
    assert "&lt;script&gt;" in out


def test_safe_links_and_attribute_breakout(exporter):
    out = exporter._markdown_to_html(
        '[ok](https://example.com/a?b=1&c="x) [m](mailto:a@b.co)'
    )
    assert '<a href="https://example.com/a?b=1&amp;c=&quot;x"' in out
    assert '<a href="mailto:a@b.co"' in out
    assert '"x"' not in out.replace("&quot;", "")


def test_normal_formatting_not_double_escaped(exporter):
    md = (
        "# Title\n\n### You - now\n\nHello **bold** and `a<b && c`\n\n"
        "```python\nif a < b & c:\n    print('<hi>')\n```\n\n---\n"
    )
    out = exporter._markdown_to_html(md)
    assert "<h1>Title</h1>" in out
    assert "<h3>You - now</h3>" in out
    assert "<strong>bold</strong>" in out
    assert "<code>a&lt;b &amp;&amp; c</code>" in out
    assert "if a &lt; b &amp; c:" in out
    assert "&amp;lt;" not in out and "&amp;amp;" not in out
    assert "<pre><code>" in out
    assert "<hr>" in out


def test_placeholder_forgery_and_code_not_reformatted(exporter):
    out = exporter._markdown_to_html("\x000\x00 `**x**`")
    assert "<strong>" not in out
    assert "\x00" not in out


@pytest.mark.parametrize(
    "markdown, expected",
    [
        ("[`code`](https://x.io)", "{a}<code>code</code></a>"),
        ("see [run `a<b` now](https://x.io).", "{a}run <code>a&lt;b</code> now</a>"),
        ("[**bold**](https://x.io)", "{a}<strong>bold</strong></a>"),
        ("[**`both`**](https://x.io)", "{a}<strong><code>both</code></strong></a>"),
        ("**[`c`](https://x.io)**", "<strong>{a}<code>c</code></a></strong>"),
        ("## The [`c`](https://x.io) *it*", "<h2>The {a}<code>c</code></a> *it*</h2>"),
        ("# **`c`**", "<h1><strong><code>c</code></strong></h1>"),
        ("[*it* _it_](https://x.io)", "{a}*it* _it_</a>"),
    ],
)
def test_nested_formatting_keeps_its_text(exporter, markdown, expected):
    out = exporter._markdown_to_html(markdown)
    assert expected.format(a='<a href="https://x.io" rel="noopener noreferrer">') in out
    assert "\x00" not in out


@pytest.mark.parametrize(
    "markdown",
    [
        "[a](https://x.io/`b`)",
        "[a](https://x.io/```\nb```)",
        "[`<img src=x onerror=1>`](javascript:alert`1`)",
        "[`\x000\x00`](https://x.io) \x001\x00 \x0099\x00",
        "`a ```\n<b>``` c`",
    ],
)
def test_nesting_never_weakens_escaping(exporter, markdown):
    out = exporter._markdown_to_html(markdown)
    assert "\x00" not in out
    assert "<img" not in out and "<b>" not in out
    assert 'href="javascript' not in out
    # Attribute values never contain generated markup
    for value in re.findall(r'href="([^"]*)"', out):
        assert "<" not in value and ">" not in value


async def test_html_export_end_to_end(storage, exporter):
    await _add(
        storage,
        "<script>alert(1)</script> hi",
        "Use `<b>` & **this**\n```\n<div>&</div>\n```",
    )
    result = await exporter.export_session(USER_ID, SESSION_ID, ExportFormat.HTML)
    assert result.mime_type == "text/html"
    assert result.filename.startswith("session_abcdef12_")
    assert result.filename.endswith(".html")
    assert result.size_bytes == len(result.content.encode())
    assert "<script" not in result.content
    assert "&lt;script&gt;alert(1)&lt;/script&gt; hi" in result.content
    assert "<strong>this</strong>" in result.content
    assert "<code>&lt;b&gt;</code>" in result.content
    assert "Content-Security-Policy" in result.content
    # Only the template's own <style> element, no scripts anywhere
    assert re.findall(r"<script", result.content, re.I) == []


async def test_markdown_and_json_exports_unchanged_semantics(storage, exporter):
    await _add(storage, "a <b> & c", "reply")
    md = await exporter.export_session(USER_ID, SESSION_ID, ExportFormat.MARKDOWN)
    assert md.mime_type == "text/markdown"
    assert "a <b> & c" in md.content  # raw, not HTML-escaped
    js = await exporter.export_session(USER_ID, SESSION_ID, ExportFormat.JSON)
    data = json.loads(js.content)
    assert js.mime_type == "application/json"
    assert [m["role"] for m in data["messages"]] == ["user", "assistant"]
    assert data["messages"][0]["content"] == "a <b> & c"


async def test_export_rejects_other_users_session(exporter):
    with pytest.raises(ValueError):
        await exporter.export_session(7, SESSION_ID, ExportFormat.HTML)
    with pytest.raises(ValueError):
        await exporter.export_session(USER_ID, "missing", ExportFormat.HTML)


def _callback_env(exporter_mock, session_id=SESSION_ID):
    query = MagicMock()
    query.from_user.id = USER_ID
    query.edit_message_text = AsyncMock()
    query.message.reply_document = AsyncMock()
    features = MagicMock()
    features.get_session_export.return_value = exporter_mock
    context = MagicMock()
    context.bot_data = {"features": features}
    context.user_data = {"claude_session_id": session_id}
    return query, context


@pytest.mark.parametrize("fmt", ["markdown", "html", "json"])
async def test_callback_passes_user_session_and_format(fmt, storage):
    real = SessionExporter(storage)
    await _add(storage, "p", "r")
    spy = AsyncMock(wraps=real.export_session)
    mock_exporter = MagicMock()
    mock_exporter.export_session = spy
    query, context = _callback_env(mock_exporter)

    await callback.handle_export_callback(query, fmt, context)

    spy.assert_awaited_once_with(USER_ID, SESSION_ID, ExportFormat(fmt))
    query.message.reply_document.assert_awaited_once()
    kwargs = query.message.reply_document.await_args.kwargs
    assert kwargs["filename"].endswith(
        {"markdown": ".md", "html": ".html", "json": ".json"}[fmt]
    )
    assert kwargs["document"].read()


async def test_callback_rejects_unknown_format():
    mock_exporter = MagicMock()
    mock_exporter.export_session = AsyncMock()
    query, context = _callback_env(mock_exporter)
    await callback.handle_export_callback(query, "exe", context)
    mock_exporter.export_session.assert_not_called()
    assert "Invalid Export Format" in query.edit_message_text.await_args.args[0]
