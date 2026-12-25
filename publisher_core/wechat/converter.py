"""Markdown to WeChat Official Account HTML converter.

Preserves CommonMark ASCII word-boundary rules for `_`/`__` emphasis so snake_case
identifiers and handles (for example `academia_hack`, `nvidia_rs`) stay intact.
"""

from __future__ import annotations

import html
import re
from typing import Any

from publisher_core.security import sanitize_for_html, sanitize_for_yaml

_INLINE_STYLES: dict[str, str] = {
    "article": (
        "font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', "
        "'Hiragino Sans GB', 'Microsoft YaHei', 'Helvetica Neue', Helvetica, Arial, sans-serif; "
        "line-height: 1.8; color: #2c3e50; background-color: #ffffff; margin: 0 auto; max-width: 800px;"
    ),
    "wechat-title": (
        "color: rgb(239, 112, 96); padding: 12px 0; margin: 25px 0 16px 0; "
        "border-bottom: 2px solid rgb(239, 112, 96); font-weight: 700;"
    ),
    "title-number": "margin-right: 10px; font-size: 0.9em; color: rgb(239, 112, 96);",
    "title-text": "font-weight: 700; color: rgb(239, 112, 96);",
    "content-paragraph": "font-size: 16px; margin: 15px 0; text-align: justify; color: #2c3e50;",
    "link-paragraph": (
        "background: #f8f9fa; border-left: 4px solid #3498db; padding: 12px 15px; "
        "margin: 15px 0; border-radius: 0 4px 4px 0; font-size: 15px;"
    ),
    "image-container": "text-align: center; margin: 20px 0;",
    "wechat-image": (
        "max-width: 100%; height: auto; border-radius: 8px; "
        "box-shadow: 0 4px 20px rgba(0, 0, 0, 0.1);"
    ),
    "inline-code": (
        'background: #f1f2f6; color: #e74c3c; padding: 2px 6px; border-radius: 4px; '
        'font-family: "Monaco", "Menlo", "Ubuntu Mono", monospace; font-size: 14px;'
    ),
    "wechat-separator": (
        "border: none; height: 2px; "
        "background: linear-gradient(90deg, transparent, #bdc3c7, transparent); margin: 30px 0;"
    ),
}


class WeChatArticleConverter:
    """Converts Markdown articles with YAML frontmatter into WeChat-compatible HTML."""

    def convert(self, markdown_content: str) -> str:
        """Return a complete HTML document ready for WeChat draft extraction."""
        yaml_data = self._extract_yaml_header(markdown_content)
        body_html = self._process_markdown_content(markdown_content)
        safe_title = sanitize_for_html(sanitize_for_yaml(str(yaml_data["title"])))
        return (
            "<!DOCTYPE html>\n"
            '<html lang="zh-CN">\n'
            "<head>\n"
            '    <meta charset="UTF-8">\n'
            '    <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
            f"    <title>{safe_title}</title>\n"
            "</head>\n"
            "<body>\n"
            f'    <article style="{_INLINE_STYLES["article"]}">\n'
            "        <div>\n"
            f"            {body_html}\n"
            "        </div>\n"
            "    </article>\n"
            "</body>\n"
            "</html>"
        )

    @staticmethod
    def _extract_yaml_header(content: str) -> dict[str, Any]:
        yaml_data: dict[str, Any] = {
            "title": "Hacker News 摘要",
            "author": "hacknews",
            "description": "",
            "pubDatetime": "",
            "tags": [],
        }
        match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", content, re.DOTALL)
        if not match:
            return yaml_data
        for line in match.group(1).splitlines():
            if ":" not in line or line.startswith(" "):
                continue
            key, value = line.split(":", 1)
            key = key.strip()
            value = value.strip().strip("'\"")
            if key in {"title", "author", "description", "pubDatetime"}:
                yaml_data[key] = value
        return yaml_data

    def _process_markdown_content(self, content: str) -> str:
        stripped = re.sub(r"^---\r?\n.*?\r?\n---\r?\n", "", content, count=1, flags=re.DOTALL)
        html_lines: list[str] = []
        for raw_line in stripped.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("## "):
                html_lines.append(self._process_heading(line))
            elif line == "---":
                html_lines.append(f'<hr style="{_INLINE_STYLES["wechat-separator"]}">')
            elif line.startswith("!["):
                html_lines.append(self._process_image(line))
            elif "：" in line and "http" in line:
                html_lines.append(
                    f'<p style="{_INLINE_STYLES["link-paragraph"]}">{sanitize_for_html(line)}</p>'
                )
            else:
                html_lines.append(self._process_paragraph(line))
        return "\n".join(html_lines)

    def _process_heading(self, line: str) -> str:
        match = re.match(r"^##\s+(\d+)\.\s+(.+)$", line)
        if match:
            number = match.group(1)
            text = self._process_emphasis_on_non_code(sanitize_for_html(match.group(2)))
            return (
                f'<h2 style="{_INLINE_STYLES["wechat-title"]}">\n'
                f'    <span style="{_INLINE_STYLES["title-number"]}">{number}.</span>\n'
                f'    <span style="{_INLINE_STYLES["title-text"]}">{text}</span>\n'
                "</h2>"
            )
        return f"<h2>{sanitize_for_html(line[3:])}</h2>"

    @staticmethod
    def _process_image(line: str) -> str:
        match = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", line)
        if not match:
            return sanitize_for_html(line)
        alt_text = sanitize_for_html(match.group(1))
        src_url = sanitize_for_html(match.group(2))
        return (
            f'<div style="{_INLINE_STYLES["image-container"]}">\n'
            f'    <img src="{src_url}" alt="{alt_text}" style="{_INLINE_STYLES["wechat-image"]}">\n'
            "</div>"
        )

    def _process_paragraph(self, line: str) -> str:
        escaped = html.escape(line)
        escaped = re.sub(
            r"`([^`]+)`",
            lambda m: f'<code style="{_INLINE_STYLES["inline-code"]}">{m.group(1)}</code>',
            escaped,
        )
        escaped = self._process_emphasis_on_non_code(escaped)
        return f'<p style="{_INLINE_STYLES["content-paragraph"]}">{escaped}</p>'

    def _process_emphasis_on_non_code(self, text: str) -> str:
        parts = re.split(r"(<code[^>]*>.*?</code>)", text)
        for idx in range(0, len(parts), 2):
            parts[idx] = self._process_emphasis(parts[idx])
        return "".join(parts)

    @staticmethod
    def _process_emphasis(text: str) -> str:
        text = re.sub(r"\*\*(.+?)\*\*", r"<STRONG>\1</STRONG>", text)
        text = re.sub(
            r"(?<![A-Za-z0-9_])__(?!\s)(.+?)(?<!\s)__(?![A-Za-z0-9_])",
            r"<STRONG>\1</STRONG>",
            text,
        )
        text = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<EM>\1</EM>", text)
        text = re.sub(
            r"(?<![A-Za-z0-9_])_(?!\s)(.+?)(?<!\s)_(?![A-Za-z0-9_])",
            r"<EM>\1</EM>",
            text,
        )
        return text


def convert_markdown_to_html(markdown_content: str) -> str:
    """Convert Markdown text into WeChat-compatible HTML."""
    return WeChatArticleConverter().convert(markdown_content)
