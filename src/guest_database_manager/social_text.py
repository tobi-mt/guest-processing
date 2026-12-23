"""Plain-text cleanup for everything that leaves the product as a social post.

Feed imports, pasted show notes and AI helper copy can carry HTML fragment tags
such as ``<p>`` or ``<br />``.  Social captions and generated artwork must only
ever contain rendered words, never markup.  These helpers strip tags, decode
entities and tidy whitespace while keeping paragraph breaks readable.
"""

from __future__ import annotations

import html
import re
from typing import Any

# Tags that visually create a line or paragraph break.
_BLOCK_END_RE = re.compile(
    r"</\s*(?:p|div|li|ul|ol|h[1-6]|blockquote|tr|table|section|article|header|footer|figure|figcaption)\s*>",
    re.IGNORECASE,
)
_LINE_BREAK_RE = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)
_LIST_ITEM_START_RE = re.compile(r"<\s*li(?:\s[^>]*)?>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[^>]*>")
_SCRIPT_STYLE_RE = re.compile(
    r"<\s*(script|style)\b[^>]*>.*?<\s*/\s*\1\s*>", re.IGNORECASE | re.DOTALL
)
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_HSPACE_RE = re.compile(r"[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]+")


def clean_post_text(value: Any, *, keep_paragraphs: bool = True) -> str:
    """Return human-readable plain text with no HTML tags or entities.

    ``keep_paragraphs`` preserves paragraph breaks (for captions); pass
    ``False`` for one-line uses such as headlines and image text.
    """
    if value is None:
        return ""
    text = str(value)
    if not text:
        return ""
    # Decode before stripping tags so escaped markup ("&lt;p&gt;") is removed
    # too. Repeat once more below after tag removal for double-escaped input.
    text = html.unescape(text)
    text = _SCRIPT_STYLE_RE.sub("", text)
    text = _LINE_BREAK_RE.sub("\n", text)
    text = _LIST_ITEM_START_RE.sub("\n• ", text)
    text = _BLOCK_END_RE.sub("\n\n", text)
    text = _ANY_TAG_RE.sub("", text)
    text = html.unescape(text)
    # A malformed fragment can still leave a tag shell after the first pass.
    if "<" in text and ">" in text:
        text = _ANY_TAG_RE.sub("", text)
    text = _INVISIBLE_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _HSPACE_RE.sub(" ", text)

    if not keep_paragraphs:
        return " ".join(text.split()).strip()

    paragraphs: list[str] = []
    for block in re.split(r"\n\s*\n+", text):
        lines = [line.strip() for line in block.split("\n")]
        lines = [line for line in lines if line]
        if lines:
            paragraphs.append("\n".join(lines))
    return "\n\n".join(paragraphs).strip()


# Historic deployment origins that may still appear in stored captions.
LEGACY_PUBLIC_ORIGINS = ("https://guest-processing-production.up.railway.app",)


def refresh_public_links(
    value: Any,
    public_base_url: str,
    *,
    legacy_origins: tuple[str, ...] = LEGACY_PUBLIC_ORIGINS,
) -> str:
    """Point unpublished captions at the current public origin.

    Captions keep the link generated when they were queued. When a branded
    domain replaces a deployment host, only the origin on those links changes;
    the rest of the caption is preserved verbatim.
    """
    text = str(value or "")
    base = str(public_base_url or "").strip().rstrip("/")
    if not text or not base.startswith("https://"):
        return text
    for origin in legacy_origins:
        legacy = str(origin or "").strip().rstrip("/")
        if not legacy or legacy == base:
            continue
        text = text.replace(f"{legacy}/", f"{base}/")
    return text


def plain_line(value: Any) -> str:
    """Single-line plain text suitable for headlines, pills and SVG labels."""
    return clean_post_text(value, keep_paragraphs=False)
