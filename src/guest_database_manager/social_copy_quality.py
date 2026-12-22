"""Editorial quality helpers for social captions and show-notes enrichment.

The social copy engine should never echo an auto-generated guest/host title
back into a caption, and it should use the published episode page as an
editorial source when the internal episode record is sparse.
"""

from __future__ import annotations

from html.parser import HTMLParser
import re
from typing import Any, Dict, Iterable, List

import requests

from guest_database_manager.social_text import clean_post_text, plain_line

HOST_NAMES = (
    "Oluwatobi Bolaji Ojekunle",
    "Oluwatobi Ojekunle",
    "Tobi Ojekunle",
)
HOST_NAME_PATTERN = re.compile(
    r"\b(?:Oluwatobi(?:\s+Bolaji)?|Tobi)\s+Ojekunle\b",
    re.IGNORECASE,
)
_NAME_STOPWORDS = {
    "a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "the",
    "to", "with", "feat", "featuring",
}
_BOILERPLATE_PAGE_RE = re.compile(
    r"(?:share this|like this|related conversations|podcast rss|apple podcasts|"
    r"spotify|amazon music|iheartradio|deezer|goodpods|youtube|leave a review|"
    r"subscribe|newsletter|cookie|privacy policy|terms of service|all rights reserved|"
    r"powered by|skip to content|on this page|table of contents|read more|"
    r"sign up|log in|contact us|advertise with us|support us|"
    r"what this conversation explores|begin with the question|stay with the idea|"
    r"three questions worth|continue reading|in this conversation you)",
    re.IGNORECASE,
)
_ALLOWED_FETCH_HOSTS = (
    "mirrortalkpodcast.com",
    "www.mirrortalkpodcast.com",
)
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36"
)


def display_guest_name(name: Any) -> str:
    """Return a natural, properly cased guest name for public copy."""
    value = plain_line(name)
    if not value:
        return ""
    if value != value.casefold() and value != value.upper():
        return value
    parts = []
    for word in value.split():
        pieces = [piece[:1].upper() + piece[1:].lower() if piece else piece for piece in word.split("-")]
        parts.append("-".join(pieces))
    return " ".join(parts)


def _name_tokens(value: str) -> set[str]:
    return {
        token
        for token in re.sub(r"[^a-z0-9 ]+", " ", plain_line(value).casefold()).split()
        if token and token not in _NAME_STOPWORDS
    }


def strip_host_names(value: Any, *, preserve_lines: bool = False) -> str:
    """Remove the host's name from titles/captions when it was auto-inserted."""
    raw = str(value or "")
    if not raw:
        return ""
    if preserve_lines:
        lines = []
        for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            cleaned_line = HOST_NAME_PATTERN.sub("", line)
            cleaned_line = re.sub(r"\b(?:and|with|&)\s+Tobi\b", "", cleaned_line, flags=re.IGNORECASE)
            cleaned_line = re.sub(r"[ \t]+", " ", cleaned_line)
            cleaned_line = re.sub(r"^[ \t,;:|&–—-]+", "", cleaned_line)
            cleaned_line = re.sub(r"[ \t,;:|&–—-]+$", "", cleaned_line)
            lines.append(cleaned_line)
        text = "\n".join(lines)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()
    text = plain_line(value)
    if not text:
        return ""
    text = HOST_NAME_PATTERN.sub("", text)
    text = re.sub(r"\b(?:and|with|&)\s+Tobi\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"^[\s,;:|&–—-]+", "", text)
    text = re.sub(r"[\s,;:|&–—-]+$", "", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text.strip()


def is_name_only_title(title: Any, guest_raw: Any) -> bool:
    """True when a title only repeats the guest and/or host names."""
    tokens = _name_tokens(str(title or ""))
    if not tokens:
        return True
    name_tokens = _name_tokens(str(guest_raw or ""))
    for host in HOST_NAMES:
        name_tokens |= _name_tokens(host)
    return tokens <= name_tokens


def _strip_trailing_author(value: str) -> str:
    parts = [part.strip() for part in value.split("|")]
    if len(parts) < 2:
        return value
    while len(parts) > 1:
        tail = parts[-1]
        left = " | ".join(parts[:-1]).strip()
        if len(left) < 12:
            break
        looks_like_show = bool(re.search(r"mirror\s*talk|soulful conversations", tail, re.IGNORECASE))
        looks_like_person = bool(
            re.fullmatch(
                r"[A-Z][A-Za-z'’.-]*(?:\s+[A-Z][A-Za-z'’.-]*\.?){0,4}",
                tail,
            )
        )
        if looks_like_show or looks_like_person:
            parts.pop()
            continue
        break
    return " | ".join(parts).strip()


def clean_episode_title(title: Any, guest_raw: Any = "") -> str:
    """Return a clean editorial title, or empty string for a name-only title."""
    value = plain_line(title)
    if not value:
        return ""
    value = _strip_trailing_author(value)
    value = re.sub(r"\s*[|·–—]\s*Mirror Talk.*$", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\s*-\s*Mirror Talk(?::.*)?$", "", value, flags=re.IGNORECASE)
    guest = plain_line(guest_raw)
    if guest:
        escaped = re.escape(guest)
        value = re.sub(
            rf"\s*[\(\[]\s*(?:with\s+)?{escaped}\s*[\)\]]\s*$",
            "",
            value,
            flags=re.IGNORECASE,
        )
        value = re.sub(
            rf"\s*[-–—:|]?\s*(?:with|feat\.?|featuring)\s+{escaped}\s*$",
            "",
            value,
            flags=re.IGNORECASE,
        )
        value = re.sub(rf"^{escaped}\s*[:\-–—]\s*", "", value, flags=re.IGNORECASE)
        # "Richard Riccardi and Tobi Ojekunle" or "Tobi and Richard" patterns.
        value = re.sub(
            rf"\s*(?:and|&|with)\s+{escaped}\s*$",
            "",
            value,
            flags=re.IGNORECASE,
        )
        value = re.sub(
            rf"^{escaped}\s*(?:and|&|with)\s+",
            "",
            value,
            flags=re.IGNORECASE,
        )
    value = strip_host_names(value)
    value = re.sub(r"\s+", " ", value).strip(" -–—:|,")
    value = re.sub(r"^(?:new episode|soulful conversation)\s*[:|-]\s*", "", value, flags=re.IGNORECASE)
    if guest and value.casefold() == guest.casefold():
        return ""
    if is_name_only_title(value, guest):
        return ""
    # A generic "Soulful Conversation" shell is less useful than the episode page.
    if re.fullmatch(r"soulful conversations?", value, re.IGNORECASE):
        return ""
    return value


def extract_guest_display_name(guest_name: Any, context: Dict[str, Any]) -> str:
    """Use the episode page to recover a fuller guest name (e.g. middle initial)."""
    raw = plain_line(guest_name)
    if not raw:
        return ""
    tokens = raw.split()
    if len(tokens) < 2:
        return display_guest_name(raw)
    first, last = tokens[0], tokens[-1]
    pattern = re.compile(
        rf"\b{re.escape(first)}(?:\s+[A-Z][a-z]?\.?){{0,2}}\s+{re.escape(last)}\b",
        re.IGNORECASE,
    )
    haystacks = [
        context.get("title"),
        context.get("description"),
        *(context.get("headings") or []),
        *(context.get("paragraphs") or [])[:4],
    ]
    for haystack in haystacks:
        match = pattern.search(str(haystack or ""))
        if match:
            found = display_guest_name(match.group(0))
            if found:
                return found
    return display_guest_name(raw)


class _PageTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: Dict[str, str] = {}
        self.title = ""
        self.h1: List[str] = []
        self.h2: List[str] = []
        self.h3: List[str] = []
        self.paragraphs: List[str] = []
        self.list_items: List[str] = []
        self.blockquotes: List[str] = []
        self._skip_depth = 0
        self._capture_tag = ""
        self._capture_buffer: List[str] = []
        self._capture_key = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {str(name).lower(): str(value or "") for name, value in attrs}
        if tag in {"script", "style", "noscript", "svg", "form"}:
            self._skip_depth += 1
            return
        if tag == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").strip().lower()
            content = attr_map.get("content", "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
            return
        if self._skip_depth:
            return
        if tag in {"title", "h1", "h2", "h3", "p", "li", "blockquote"}:
            self._capture_tag = tag
            self._capture_key = tag
            self._capture_buffer = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg", "form"}:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == self._capture_tag:
            text = re.sub(r"\s+", " ", " ".join(self._capture_buffer)).strip()
            self._capture_buffer = []
            self._capture_tag = ""
            if not text:
                return
            if tag == "title":
                self.title = text
            elif tag == "h1":
                self.h1.append(text)
            elif tag == "h2":
                self.h2.append(text)
            elif tag == "h3":
                self.h3.append(text)
            elif tag == "p":
                self.paragraphs.append(text)
            elif tag == "li":
                self.list_items.append(text)
            elif tag == "blockquote":
                self.blockquotes.append(text)

    def handle_data(self, data: str) -> None:
        if self._capture_tag and not self._skip_depth:
            self._capture_buffer.append(data)


def _unique(values: Iterable[str], *, limit: int = 20) -> List[str]:
    result: List[str] = []
    seen: set[str] = set()
    for raw in values:
        value = re.sub(r"\s+", " ", plain_line(raw))
        if len(value) < 12 or len(value) > 600:
            continue
        key = value.casefold()
        if key in seen:
            continue
        if _BOILERPLATE_PAGE_RE.search(value):
            continue
        if re.search(r"https?://|www\.", value, re.IGNORECASE):
            continue
        seen.add(key)
        result.append(value)
        if len(result) >= limit:
            break
    return result


def fetch_show_notes_context(url: Any, *, guest_name: Any = "") -> Dict[str, Any]:
    """Fetch and parse a published episode page into reusable editorial context."""
    source_url = str(url or "").strip()
    if not source_url.startswith(("https://", "http://")):
        return {}
    try:
        host = source_url.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0].lower()
    except IndexError:
        return {}
    if host not in _ALLOWED_FETCH_HOSTS:
        return {}
    try:
        response = requests.get(
            source_url,
            headers={"User-Agent": _USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            timeout=12,
        )
    except requests.RequestException:
        return {}
    if not response.ok:
        return {}
    parser = _PageTextParser()
    try:
        parser.feed(response.text[:1_500_000])
    except Exception:
        return {}
    raw_title = (parser.h1[0] if parser.h1 else "") or parser.meta.get("og:title") or parser.title
    title = clean_episode_title(raw_title, guest_name)
    description = plain_line(
        parser.meta.get("description")
        or parser.meta.get("og:description")
        or parser.meta.get("twitter:description")
    )
    raw_headings = _unique(parser.h2 + parser.h3, limit=24)
    headings: List[str] = []
    for item in raw_headings:
        cleaned = clean_episode_title(item, guest_name) or plain_line(item)
        if not cleaned or cleaned.casefold() == title.casefold():
            continue
        if cleaned not in headings:
            headings.append(cleaned)
        if len(headings) >= 14:
            break
    paragraphs = [
        item for item in _unique(parser.paragraphs, limit=20)
        if len(item.split()) >= 6
        and not re.fullmatch(r"[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2}", item)
    ][:14]
    list_items = _unique(parser.list_items, limit=14)
    bullets = [
        item for item in list_items
        if len(item) >= 55 and item.endswith((".", "!", "?"))
    ][:6]
    blockquotes = _unique(parser.blockquotes, limit=4)
    inline_quotes = [
        item for item in headings + paragraphs + bullets
        if item.startswith(("“", '"')) and item.endswith(("”", '"')) and 20 <= len(item) <= 220
    ]
    questions = [
        item for item in headings + bullets + paragraphs
        if item.endswith("?") and 14 <= len(item) <= 140
    ]
    context: Dict[str, Any] = {
        "url": source_url,
        "title": title,
        "description": description,
        "headings": headings,
        "paragraphs": paragraphs,
        "bullets": bullets,
        "quotes": _unique(blockquotes + inline_quotes, limit=6),
        "hook": (questions[0] if questions else ""),
        "question": (questions[1] if len(questions) > 1 else ""),
    }
    context["guest_display"] = extract_guest_display_name(guest_name, context)
    return context


def context_source_notes(context: Dict[str, Any], *, limit: int = 3000) -> str:
    """Combine the meta description, takeaways and opening paragraphs for copywriting."""
    if not context:
        return ""
    parts: List[str] = []
    if context.get("hook"):
        parts.append(str(context["hook"]))
    if context.get("description"):
        parts.append(str(context["description"]))
    for item in (context.get("bullets") or [])[:4]:
        parts.append(str(item))
    for item in (context.get("paragraphs") or [])[:5]:
        parts.append(str(item))
    return clean_post_text("\n\n".join(dict.fromkeys(parts)), keep_paragraphs=False)[:limit]


def contains_any_name(text: Any, guest_name: Any) -> bool:
    """Check whether a guest's distinctive name tokens appear in text."""
    guest = plain_line(guest_name)
    if not guest:
        return False
    guest_words = [word.casefold() for word in re.findall(r"[A-Za-z]{3,}", guest)]
    if not guest_words:
        return False
    text_key = plain_line(text).casefold()
    if guest.casefold() in text_key:
        return True
    return all(word in text_key for word in guest_words[:2]) if len(guest_words) >= 2 else guest_words[0] in text_key


def strip_repeated_names(text: Any, guest_name: Any) -> str:
    """Keep the host name out and remove exact repeated guest-name sentences."""
    value = strip_host_names(text)
    if not value or not plain_line(guest_name):
        return value
    return value


def tidy_caption(text: Any) -> str:
    """Final punctuation/whitespace cleanup for generated captions."""
    value = clean_post_text(text, keep_paragraphs=True)
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    value = re.sub(r"\.{2,}", ".", value)
    value = re.sub(r"\s+([,.;:!?])", r"\1", value)
    value = re.sub(r"\s*—\s*", " — ", value)
    return value.strip()
