"""Session export functionality for exporting chat history in various formats."""

import html
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Dict, List

from src.storage.facade import Storage
from src.utils.constants import MAX_SESSION_LENGTH


class ExportFormat(Enum):
    """Supported export formats."""

    MARKDOWN = "markdown"
    JSON = "json"
    HTML = "html"


@dataclass
class ExportedSession:
    """Exported session data."""

    format: ExportFormat
    content: str
    filename: str
    mime_type: str
    size_bytes: int
    created_at: datetime


class SessionExporter:
    """Handles exporting chat sessions in various formats."""

    def __init__(self, storage: Storage):
        """Initialize exporter with storage dependency.

        Args:
            storage: Storage facade for session data access
        """
        self.storage = storage

    async def export_session(
        self,
        user_id: int,
        session_id: str,
        format: ExportFormat = ExportFormat.MARKDOWN,
    ) -> ExportedSession:
        """Export a session in the specified format.

        Args:
            user_id: User ID
            session_id: Session ID to export
            format: Export format (markdown, json, html)

        Returns:
            ExportedSession with exported content

        Raises:
            ValueError: If session not found or invalid format
        """
        # Get session data (and enforce ownership)
        session_model = await self.storage.sessions.get_session(session_id)
        if not session_model or session_model.user_id != user_id:
            raise ValueError(f"Session {session_id} not found")

        session: Dict[str, Any] = {
            "id": session_model.session_id,
            "user_id": session_model.user_id,
            "project_path": session_model.project_path,
            "created_at": session_model.created_at,
            "updated_at": session_model.last_used,
        }

        # Get session messages (storage returns newest first)
        records = await self.storage.messages.get_session_messages(
            session_id, limit=MAX_SESSION_LENGTH
        )
        messages = self._flatten_messages(list(reversed(records)))

        # Export based on format
        if format == ExportFormat.MARKDOWN:
            content = await self._export_markdown(session, messages)
            mime_type = "text/markdown"
            extension = "md"
        elif format == ExportFormat.JSON:
            content = await self._export_json(session, messages)
            mime_type = "application/json"
            extension = "json"
        elif format == ExportFormat.HTML:
            content = await self._export_html(session, messages)
            mime_type = "text/html"
            extension = "html"
        else:
            raise ValueError(f"Unsupported export format: {format}")

        # Create filename
        timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        filename = f"session_{session_id[:8]}_{timestamp}.{extension}"

        return ExportedSession(
            format=format,
            content=content,
            filename=filename,
            mime_type=mime_type,
            size_bytes=len(content.encode()),
            created_at=datetime.now(UTC),
        )

    @staticmethod
    def _flatten_messages(records: List[Any]) -> List[Dict[str, Any]]:
        """Convert stored prompt/response records into role-tagged messages."""
        messages: List[Dict[str, Any]] = []
        for record in records:
            base_id = record.message_id or 0
            messages.append(
                {
                    "id": base_id,
                    "role": "user",
                    "content": record.prompt or "",
                    "created_at": record.timestamp,
                }
            )
            if record.response:
                messages.append(
                    {
                        "id": base_id,
                        "role": "assistant",
                        "content": record.response,
                        "created_at": record.timestamp,
                    }
                )
        return messages

    async def _export_markdown(self, session: dict, messages: list) -> str:
        """Export session as Markdown.

        Args:
            session: Session metadata
            messages: List of messages

        Returns:
            Markdown formatted content
        """
        lines = []

        # Header
        lines.append("# Claude Code Session Export")
        lines.append(f"\n**Session ID:** `{session['id']}`")
        lines.append(f"**Created:** {session['created_at']}")
        if session.get("updated_at"):
            lines.append(f"**Last Updated:** {session['updated_at']}")
        lines.append(f"**Message Count:** {len(messages)}")
        lines.append("\n---\n")

        # Messages
        for msg in messages:
            timestamp = msg["created_at"]
            role = "You" if msg["role"] == "user" else "Claude"
            content = msg["content"]

            lines.append(f"### {role} - {timestamp}")
            lines.append(f"\n{content}\n")
            lines.append("---\n")

        return "\n".join(lines)

    async def _export_json(self, session: dict, messages: list) -> str:
        """Export session as JSON.

        Args:
            session: Session metadata
            messages: List of messages

        Returns:
            JSON formatted content
        """
        export_data = {
            "session": {
                "id": session["id"],
                "user_id": session["user_id"],
                "created_at": session["created_at"].isoformat(),
                "updated_at": (
                    session.get("updated_at", "").isoformat()
                    if session.get("updated_at")
                    else None
                ),
                "message_count": len(messages),
            },
            "messages": [
                {
                    "id": msg["id"],
                    "role": msg["role"],
                    "content": msg["content"],
                    "created_at": msg["created_at"].isoformat(),
                }
                for msg in messages
            ],
        }

        return json.dumps(export_data, indent=2, ensure_ascii=False)

    async def _export_html(self, session: dict, messages: list) -> str:
        """Export session as HTML.

        Args:
            session: Session metadata
            messages: List of messages

        Returns:
            HTML formatted content
        """
        # Convert markdown content to HTML (all text is escaped first)
        markdown_content = await self._export_markdown(session, messages)
        html_content = self._markdown_to_html(markdown_content)

        # HTML template
        template = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Claude Code Session - {html.escape(str(session['id'])[:8], quote=True)}</title>
    <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            line-height: 1.6;
            color: #333;
            max-width: 800px;
            margin: 0 auto;
            padding: 20px;
            background-color: #f5f5f5;
        }}
        .container {{
            background-color: white;
            padding: 30px;
            border-radius: 10px;
            box-shadow: 0 2px 10px rgba(0,0,0,0.1);
        }}
        h1 {{
            color: #2c3e50;
            border-bottom: 3px solid #3498db;
            padding-bottom: 10px;
        }}
        h3 {{
            color: #34495e;
            margin-top: 20px;
        }}
        code {{
            background-color: #f8f8f8;
            padding: 2px 6px;
            border-radius: 3px;
            font-family: 'Courier New', monospace;
        }}
        pre {{
            background-color: #f8f8f8;
            padding: 15px;
            border-radius: 5px;
            overflow-x: auto;
            border: 1px solid #e1e4e8;
        }}
        .metadata {{
            background-color: #f0f7ff;
            padding: 15px;
            border-radius: 5px;
            margin-bottom: 20px;
        }}
        .message {{
            margin: 20px 0;
            padding: 15px;
            border-left: 4px solid #3498db;
            background-color: #f9f9f9;
        }}
        .message.claude {{
            border-left-color: #2ecc71;
        }}
        .timestamp {{
            color: #7f8c8d;
            font-size: 0.9em;
        }}
        hr {{
            border: none;
            border-top: 1px solid #e1e4e8;
            margin: 30px 0;
        }}
    </style>
</head>
<body>
    <div class="container">
        {html_content}
    </div>
</body>
</html>"""

        return template

    def _markdown_to_html(self, markdown: str) -> str:
        """Convert markdown to HTML safely.

        All input text is HTML-escaped first, so the only markup in the output
        is what this converter generates. Code spans/blocks and links are
        stashed as placeholders so their content is escaped exactly once and
        is not touched by later formatting rules.

        Args:
            markdown: Markdown content (untrusted)

        Returns:
            HTML content
        """
        # Placeholders use NUL delimiters; make sure input cannot forge them
        text = html.escape(markdown.replace("\x00", ""), quote=True)
        stash: List[str] = []

        def bold(value: str) -> str:
            return re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", value)

        def restore(value: str) -> str:
            # A stashed fragment may hold earlier placeholders (code in a link
            # label), and only earlier ones, so this ends.
            return re.sub(
                r"\x00(\d+)\x00", lambda m: restore(stash[int(m.group(1))]), value
            )

        def keep(fragment: str) -> str:
            stash.append(fragment)
            return f"\x00{len(stash) - 1}\x00"

        # Fenced code blocks (content already escaped)
        text = re.sub(
            r"```[^\n`]*\n(.*?)```",
            lambda m: keep(f"<pre><code>{m.group(1)}</code></pre>"),
            text,
            flags=re.DOTALL,
        )
        # Inline code
        text = re.sub(
            r"`([^`\n]+)`", lambda m: keep(f"<code>{m.group(1)}</code>"), text
        )

        # Links: only http(s)/mailto are linkified; others stay as plain text
        def link(m: "re.Match[str]") -> str:
            label, url = m.group(1), m.group(2)
            raw = re.sub(r"[\x00-\x20\x7f]", "", html.unescape(url)).lower()
            # A placeholder in the URL would restore markup into the attribute.
            if "\x00" not in url and raw.startswith(("http://", "https://", "mailto:")):
                return keep(
                    f'<a href="{url}" rel="noopener noreferrer">{bold(label)}</a>'
                )
            return m.group(0)

        text = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)\)", link, text)

        # Headers and horizontal rules (line based)
        out_lines = []
        for line in text.split("\n"):
            header = re.match(r"^(#{1,6}) (.*)$", line)
            if header:
                level = len(header.group(1))
                out_lines.append(f"<h{level}>{header.group(2)}</h{level}>")
            elif line.strip() == "---":
                out_lines.append("<hr>")
            else:
                out_lines.append(line)
        text = "\n".join(out_lines)

        # Bold / italic
        text = bold(text)

        # Paragraphs: blocks separated by blank lines, block elements left bare
        blocks = []
        for block in re.split(r"\n{2,}", text):
            block = block.strip("\n")
            if not block:
                continue
            if re.match(r"^(<h[1-6]>|<hr>|\x00\d+\x00$)", block) and "\n" not in block:
                blocks.append(block)
            else:
                blocks.append(f"<p>{block.replace(chr(10), '<br>' + chr(10))}</p>")
        text = "\n".join(blocks)

        # Restore stashed fragments
        return restore(text)
