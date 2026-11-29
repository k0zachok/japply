"""HTML to plain text, ported from jobpilot.core.strip_html."""

import html
import re

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")
_BREAK = re.compile(r"(?i)<\s*(br|/p|/li|/h\d|/div|/tr)\s*/?>")
_LIST_ITEM = re.compile(r"(?i)<\s*li[^>]*>")
_SCRIPT = re.compile(r"(?is)<(script|style).*?</\1>")
_BLANK_LINES = re.compile(r"\n\s*\n\s*\n+")


def html_to_text(value: str | None) -> str:
    """Plain text with paragraph breaks and list bullets; tolerates double-escaped HTML."""
    if not value:
        return ""
    text = html.unescape(value)  # some APIs double-escape HTML
    text = _BREAK.sub("\n", text)
    text = _LIST_ITEM.sub("\n• ", text)
    text = _SCRIPT.sub("", text)
    text = html.unescape(_TAG.sub("", text))
    text = _WS.sub(" ", text)
    text = _BLANK_LINES.sub("\n\n", text)
    return text.strip()
