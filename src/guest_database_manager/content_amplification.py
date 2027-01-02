"""Safe, evidence-led content amplification opportunities.

The engine watches verified reach evidence, identifies episodes worth pushing,
and prepares platform-specific drafts with tracked links. It never publishes,
schedules, contacts a guest, or buys reach on its own.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from html import escape as html_escape
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from statistics import median
import textwrap
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from PIL import Image, ImageDraw
from io import BytesIO

from guest_database_manager.algorithm_playbook import preflight_package
from guest_database_manager.autonomous_publisher import preflight_post
from guest_database_manager.db_connection import connect_database
from guest_database_manager.experiment_registry import ExperimentRegistry
from guest_database_manager.episode_planner import build_episode_copy_assist
from guest_database_manager.podcast_insights import PodcastInsights
from guest_database_manager.media_packs import caption_limit, media_pack, media_pack_brief
from guest_database_manager.social_copy_quality import (
    clean_episode_title,
    context_source_notes,
    contains_any_name,
    display_guest_name,
    fetch_show_notes_context,
    is_name_only_title,
    strip_host_names,
    tidy_caption,
)
from guest_database_manager.publish_reliability import (
    MAX_PUBLISH_ATTEMPTS,
    classify_publish_error,
    fit_platform_text,
    is_retryable_failure,
    max_attempts_for_failure,
    next_retry_at,
)
from guest_database_manager.scheduling_intelligence import audience_timezone
from guest_database_manager.social_engagement import social_engagement_score
from guest_database_manager.social_funnel import canonical_spotify_episode_url
from guest_database_manager.social_artwork import (
    PLATFORM_SIZES,
    THEMES,
    carousel_slide_cache_token,
    carousel_specs,
    episode_artwork_upload_bytes,
    reflection_question,
    render_card_png,
    render_carousel_pngs,
    render_carousel_slide_png,
    select_theme,
)
from guest_database_manager.social_ai import (
    apply_ai_copy,
    copy_source_hash,
    generate_social_copy_with_ai,
    generated_artwork_path,
    get_cached_ai_copy,
    save_cached_ai_copy,
    social_copy_ai_enabled,
)
from guest_database_manager.social_text import clean_post_text, plain_line, refresh_public_links


def _text(value: Any) -> str:
    return str(value or "").strip()


_CATEGORY_FALLBACK_BODIES = (
    ("healing", "An honest conversation about healing, boundaries and beginning again."),
    ("health", "A grounded conversation about caring for your body, mind and energy."),
    ("wellbeing", "A grounded conversation about caring for your body, mind and energy."),
    ("personal development", "A grounded conversation about growth, confidence and the small choices that change how we show up."),
    ("spirit", "A thoughtful conversation about faith, doubt and what it means to belong."),
    ("faith", "A thoughtful conversation about faith, doubt and what it means to belong."),
    ("relationship", "A thoughtful conversation about love, connection and showing up for each other."),
    ("love", "A thoughtful conversation about love, connection and showing up for each other."),
    ("leader", "A practical conversation about leading with clarity, courage and care."),
    ("business", "A candid conversation about building something meaningful without losing yourself."),
    ("entrepreneur", "A candid conversation about building something meaningful without losing yourself."),
    ("purpose", "A thoughtful conversation about purpose, courage and the choices that shape a life."),
    ("resilience", "A grounded conversation about resilience, recovery and beginning again."),
)


def _category_fallback_body(category: str) -> str:
    key = plain_line(category).casefold()
    for needle, sentence in _CATEGORY_FALLBACK_BODIES:
        if needle in key:
            return sentence
    return "A thoughtful conversation about the moments that shape how we live and relate to one another."


def _truncate_words(text: Any, limit: int) -> str:
    value = plain_line(text)
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    cut = value[: max(1, limit - 1)].rsplit(" ", 1)[0].rstrip(" ,;:-–—")
    cut = cut or value[: max(1, limit - 1)].rstrip()
    return f"{cut}…" if cut else value[:limit]


def _fit_sentence_to_limit(text: Any, limit: int) -> str:
    """Keep complete sentences/clauses when trimming copy to an available budget."""
    value = plain_line(text)
    if limit <= 0 or not value:
        return ""
    if len(value) <= limit:
        return value
    first = _raw_sentences(value)[0].strip() if _raw_sentences(value) else value
    if len(first) <= limit:
        return first
    for separator in ("; ", " — ", ", and ", " and ", ", "):
        index = first.rfind(separator, 0, limit)
        if index >= 24:
            cut = first[:index].rstrip(" ,;:-–—")
            if cut and not re.search(r"[.!?]$", cut):
                cut += "."
            if len(cut) <= limit:
                return cut
    return _truncate_words(first, limit)


def _pack_caption(
    *,
    head: str = "",
    body: str = "",
    credit: str = "",
    cta: str = "",
    tags: str = "",
    limit: int = 0,
    separator: str = "\n\n",
) -> str:
    """Join caption sections and trim flexible middle sections to fit a limit."""
    order = ("head", "body", "credit", "cta", "tags")
    values = {"head": head, "body": body, "credit": credit, "cta": cta, "tags": tags}

    def joined(current: Dict[str, str]) -> str:
        return separator.join(
            current[key].strip() for key in order if current.get(key, "").strip()
        ).strip()

    text = joined(values)
    if limit <= 0 or len(text) <= limit:
        return text
    for key in ("body", "credit", "head"):
        if len(text) <= limit:
            break
        if not values[key].strip():
            continue
        without = dict(values)
        without[key] = ""
        occupied = len(joined(without))
        available = limit - occupied - len(separator)
        if available >= 24:
            if key == "body":
                values[key] = _fit_sentence_to_limit(values[key], available)
            else:
                values[key] = _truncate_words(values[key], available)
        else:
            values[key] = ""
        text = joined(values)
    if len(text) > limit:
        text = _truncate_words(text, limit)
    return text


def _retry_locked(operation: Callable[[], Any], *, attempts: int = 4) -> Any:
    """Retry a short SQLite write when another worker briefly holds the write lock."""
    for attempt in range(attempts):
        try:
            return operation()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == attempts - 1:
                raise
            time.sleep(0.4 * (attempt + 1))
    return None





_BOILERPLATE_BLOCK_RE = re.compile(
    r"^(?:in this episode\s*:?|connect with\b|chapters\b|thank you for joining\b|"
    r"confessions\b.*available|let us stay connected\b|more inspiring episodes\b|"
    r"subscribe\b|follow\b|links?\s*:?|website\b|sponsor\b|watch next\b|timestamps\b)",
    re.IGNORECASE,
)
_BOILERPLATE_SENTENCE_RE = re.compile(
    r"(?:https?://|www\.|linktr\.ee|subscribe on any platform|leave a review|"
    r"in this episode of|tune in to|connect with\b|chapters\b|thank you for joining|"
    r"confessions is now available|let us stay connected|more inspiring episodes|"
    r"follow (?:us|mirror talk)|not medical advice|instagram:|facebook:|twitter:|linkedin:|youtube:|tiktok:|spotify:|apple podcasts)",
    re.IGNORECASE,
)
_LI_ITEM_RE = re.compile(r"<li[^>]*>(.*?)</li>", re.IGNORECASE | re.DOTALL)
_TIMESTAMP_RE = re.compile(r"^\s*\d{1,2}:\d{2}")

FALLBACK_KEY_POINTS = (
    "Every conversation is an invitation to see yourself—and your story—a little more clearly.",
    "Small, honest steps can open the door to meaningful change.",
    "You are not alone in what you are carrying; support can be a turning point.",
    "Curiosity and kindness can turn a difficult season into a place to begin again.",
    "Progress matters far more than perfection—keep moving at your own pace.",
)


def _clean_episode_title(title: str, guest_raw: str) -> str:
    """Remove names, suffixes, show branding and name-only shells from a title."""
    return clean_episode_title(title, guest_raw)


def _split_cover_title(title: str) -> tuple[str, str]:
    """Split a long title into a punchy cover hook and a short subtitle."""
    value = plain_line(title)
    for sep in (":", "? ", " — ", " – ", " - "):
        index = value.find(sep)
        if index < 0:
            continue
        if sep == "? ":
            left, right = value[: index + 1].strip(), value[index + 2 :].strip()
        elif sep == ":":
            left, right = value[:index].strip(), value[index + 1 :].strip()
        else:
            left, right = value[:index].strip(), value[index + len(sep) :].strip()
        if len(left) >= 8 and len(right) >= 10:
            return left, right
    if len(value) > 46:
        for sep in (" about ", " to ", " that ", " because "):
            index = value.casefold().find(sep)
            if index < 0:
                continue
            left = value[:index].strip()
            right = value[index + len(sep):].strip()
            if len(left) >= 18 and len(right) >= 8:
                return left, right
    return value, ""


def _raw_sentences(text: str) -> list[str]:
    protected = plain_line(text)
    protected = re.sub(r"\b([A-Z])\.(?=\s+[A-Z])", lambda match: match.group(1) + "§", protected)
    protected = re.sub(
        r"\b(Dr|Mr|Mrs|Ms|Prof|St|vs|etc|Jr|Sr|No)\.",
        lambda match: match.group(1) + "§",
        protected,
        flags=re.IGNORECASE,
    )
    pattern = r"""(?<=[.!?])\s+(?=[A-Z0-9'‘“"£$])"""
    return [
        re.sub(r"\s+", " ", raw.replace("§", ".")).strip()
        for raw in re.split(pattern, protected)
        if raw.strip()
    ]


def _split_sentences(text: str) -> list[str]:
    """Split plain text into complete sentences without cutting initials/abbreviations."""
    sentences: list[str] = []
    for sentence in _raw_sentences(text):
        if len(sentence) < 24 or len(sentence) > 380:
            continue
        if not re.search(r"[A-Za-z]{3}", sentence):
            continue
        if sentence.endswith(":"):
            continue
        if _BOILERPLATE_SENTENCE_RE.search(sentence):
            continue
        sentences.append(sentence)
    return sentences


def _editorial_sentences(raw_description: Any) -> list[str]:
    """Extract editorial sentences from show notes, dropping boilerplate sections."""
    cleaned = clean_post_text(raw_description, keep_paragraphs=True)
    if not cleaned:
        return []
    blocks = [block.strip() for block in re.split(r"\n\s*\n+", cleaned) if block.strip()]
    sentences: list[str] = []
    for block in blocks:
        if (
            _BOILERPLATE_BLOCK_RE.match(block)
            or block.rstrip().endswith(":")
            or block.startswith(("•", "- ", "* "))
        ):
            continue
        for sentence in _split_sentences(block.replace("\n", " ")):
            if sentence not in sentences:
                sentences.append(sentence)
    return sentences


def _trim_story_chars(sentences: list[str], max_chars: int = 310) -> str:
    chosen: list[str] = []
    total = 0
    for sentence in sentences:
        if not chosen:
            if len(sentence) <= max_chars:
                chosen.append(sentence)
                total = len(sentence)
            else:
                cut = sentence[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–—")
                chosen.append(cut)
                break
        elif total + 1 + len(sentence) <= max_chars:
            chosen.append(sentence)
            total += 1 + len(sentence)
        else:
            break
    return " ".join(chosen).strip()


def _polish_sentence(sentence: str) -> str:
    value = re.sub(r"\s+", " ", sentence).strip()
    value = value.replace(" — ", "—").replace(" - ", "—")
    return value


def _polish_key_point(sentence: str) -> str:
    value = _polish_sentence(sentence)
    value = re.sub(
        r"^(?:In this conversation,\s*|In this episode,\s*|During this conversation,\s*)",
        "", value, flags=re.I,
    )
    value = re.sub(r"^We also discuss\s+", "We also explore ", value, flags=re.I)
    value = re.sub(r"^But\s+(?=[A-Za-z])", "", value)
    if value[:1].islower():
        value = value[0].upper() + value[1:]
    if not re.search(r"""[.!?][”"']?$""", value):
        value += "."
    if len(value) > 235:
        cut = value[:232]
        for sep in ("; ", "—", ", and why ", ", and "):
            pos = cut.rfind(sep)
            if pos >= 80:
                cut = cut[:pos]
                break
        else:
            cut = cut.rsplit(" ", 1)[0]
        value = cut.rstrip(" ,;:-–—") + "."
    return value


def _polish_bullet(text: str) -> str:
    value = plain_line(text)
    match = re.match(r"^(how|why|what|when|where)\s+(?:to\s+)?(.+)$", value, re.IGNORECASE)
    if match:
        lead, rest = match.group(1).lower(), match.group(2).strip()
        if lead == "what" and rest.casefold().startswith("it "):
            value = "Discover what " + rest
        else:
            value = rest
    elif re.match(r"^understanding\s+", value, re.IGNORECASE):
        value = re.sub(r"^understanding\s+", "Understand ", value, flags=re.IGNORECASE)
    elif re.match(r"^finding\s+", value, re.IGNORECASE):
        value = re.sub(r"^finding\s+", "Find ", value, flags=re.IGNORECASE)
    if value[:1].islower():
        value = value[0].upper() + value[1:]
    if not re.search(r"[.!?]$", value):
        value += "."
    return value


def _bullet_points(raw_description: Any) -> list[str]:
    items: list[str] = []
    for raw in _LI_ITEM_RE.findall(str(raw_description or "")):
        text = plain_line(raw)
        if len(text) < 18 or len(text) > 190:
            continue
        if _TIMESTAMP_RE.match(text) or text.endswith(":"):
            continue
        if _BOILERPLATE_SENTENCE_RE.search(text) or re.search(r"https?://|www\.", text):
            continue
        items.append(text)
    return items


def _insight_score(sentence: str) -> int:
    key = sentence.casefold()
    score = 0
    for word in (
        "why ", "because", "cannot", "can ", "matters", "important", "reminds", "invites",
        "purpose", "meaning", "confidence", "success", "heal", "hope", "love", "learn",
        "progress", "perfection", "journey", "freedom", "peace", "faith", "truth", "worth",
        "support", "family", "morning", "routine", "reflects", "helped", "help", "practical",
        "next step", "begin again", "curiosity", "fitness", "strength", "courage", "kindness",
        "connection", "change", "growth", "step", "share", "explore", "explores", "finding",
    ):
        if word in key:
            score += 2
    if sentence.endswith("?"):
        score += 1
    if re.search(r"(?i)\bnot medical advice\b|coaching views|disclaimer|sponsored", sentence):
        score -= 8
    if re.match(r"^[A-Z][a-z]+ [A-Z][a-z]+,\s+(?:known as|host of|author of|founder)", sentence):
        score -= 2
    if re.search(r"(?i)\bjoins (?:us|mirror talk)\b|\bsits down with\b", sentence):
        score -= 4
    if key.startswith(("together, we explore",)):
        score += 1
    return score


def _key_points(
    editorial: list[str],
    raw_description: Any,
    copy_assist: Dict[str, Any],
    *,
    title: str,
    guest_raw: str,
    needed: int = 3,
    priority_sentences: Optional[list[str]] = None,
) -> list[str]:
    """Return up to ``needed`` distinct, complete key ideas for carousel slides."""
    candidates: list[tuple[int, int, str]] = []

    def add(value: str, order: int, bonus: int = 0) -> None:
        text = _polish_key_point(value)
        if len(text) < 26 or len(text) > 245:
            return
        key = text.casefold()
        if key == title.casefold() or key in title.casefold() and len(key) > len(title) * 0.8:
            return
        if any(existing[2].casefold() == key for existing in candidates):
            return
        candidates.append((_insight_score(text) + bonus, order, text))

    next_order = 0
    for sentence in priority_sentences or []:
        add(sentence, next_order, bonus=8)
        next_order += 1
    for sentence in editorial:
        add(sentence, next_order)
        next_order += 1
    for bullet in _bullet_points(raw_description):
        add(_polish_bullet(bullet), next_order, bonus=4)
        next_order += 1
    if len(candidates) < needed:
        for field in ("summary", "social_caption"):
            for sentence in _split_sentences(plain_line(copy_assist.get(field))):
                cleaned = re.sub(r"^new on mirror talk:\s*", "", sentence, flags=re.IGNORECASE)
                cleaned = re.sub(rf"^{re.escape(guest_raw)}\s+joins us\s+(to\s+)?", "", cleaned, flags=re.IGNORECASE)
                cleaned = re.sub(r"^This week on Mirror Talk,\s*", "", cleaned, flags=re.IGNORECASE)
                add(cleaned, next_order)
                next_order += 1
    ranked = sorted(candidates, key=lambda item: (-item[0], item[1]))
    chosen = sorted(ranked[:needed], key=lambda item: item[1])
    points = [item[2] for item in chosen]
    for fallback in FALLBACK_KEY_POINTS:
        if len(points) >= needed:
            break
        if fallback.casefold() not in {point.casefold() for point in points}:
            points.append(fallback)
    return points[:needed]

def _tracked_link(url: str, *, platform: str, episode_id: int) -> str:
    """Add first-party UTM parameters without changing the destination."""
    base = _text(url)
    if not base:
        return ""
    try:
        parts = urlsplit(base)
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({
        "utm_source": platform,
        "utm_medium": "social",
        "utm_campaign": f"amplify_episode_{episode_id}",
        "utm_content": "reach_engine",
    })
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _redirect_link(base_url: str, *, episode_id: int, platform: str) -> str:
    """Return a first-party redirect that logs the click before forwarding."""
    base = _text(base_url).rstrip("/")
    if not base:
        return ""
    query = urlencode({
        "episode": episode_id,
        "platform": platform,
        "campaign": f"amplify_episode_{episode_id}",
        "landing": "1",
    })
    return f"{base}/r/amplify?{query}"


EXPERIMENT_COPY_ARMS = ("editorial", "curiosity")
EXPERIMENT_ART_ARMS = ("framed", "immersive")
EXPERIMENT_TIMING_ARMS = ("evening", "morning")
EXPERIMENT_CTA_ARMS = ("listen_only", "subscribe_alerts")
BUNDLE_QUOTA_ENV = "MIRROR_TALK_BUNDLE_MONTHLY_LIMIT"
BUNDLE_RESERVED_ENV = "MIRROR_TALK_BUNDLE_RESERVED_PLATFORMS"
TIMING_EXPERIMENT_ENV = "MIRROR_TALK_SOCIAL_TIMING_EXPERIMENT_ENABLED"
EDITORIAL_MODE_ENV = "MIRROR_TALK_AMPLIFICATION_EDITORIAL_MODE"
EDITORIAL_MAX_DAILY_POSTS_ENV = "MIRROR_TALK_AMPLIFICATION_MAX_DAILY_POSTS"
EDITORIAL_PLATFORM_DAILY_CAP_ENV = "MIRROR_TALK_AMPLIFICATION_MAX_PER_PLATFORM_PER_DAY"
EDITORIAL_START_DATE_ENV = "MIRROR_TALK_AMPLIFICATION_EDITORIAL_START_DATE"
CONTENT_FORMATS = ("carousel", "single_image", "short_clip", "text_starter", "text_cta", "gallery", "article")
TEXT_CONTENT_FORMATS = frozenset({"text_starter", "text_cta"})
PLATFORM_CONTENT_FORMATS: Dict[str, tuple[str, ...]] = {
    "instagram": ("carousel",),
    "facebook": ("carousel", "text_starter", "text_cta"),
    "threads": ("carousel", "text_starter", "text_cta"),
    "linkedin": ("single_image", "text_starter", "text_cta"),
    "x": ("single_image", "text_starter", "text_cta"),
    "bluesky": ("carousel", "text_starter", "text_cta"),
    "tiktok": ("short_clip",),
    "youtube": ("short_clip",),
    "pinterest": ("single_image",),
    "tumblr": ("carousel",),
    "mastodon": ("carousel", "text_starter", "text_cta"),
    "reddit": ("single_image",),
    "medium": ("article",),
    "substack": ("article",),
    "flipboard": ("single_image",),
    "telegram": ("carousel", "text_starter", "text_cta"),
    "discord": ("single_image", "text_starter", "text_cta"),
    "wordpress": ("gallery",),
}
EDITORIAL_PLATFORM_WEEKLY_CAPS: Dict[str, int] = {
    "instagram": 3, "facebook": 3, "threads": 4, "linkedin": 3, "x": 4,
    "bluesky": 3, "tiktok": 3, "youtube": 3, "pinterest": 2, "tumblr": 3,
    "mastodon": 3, "reddit": 2, "medium": 1, "substack": 1, "flipboard": 2,
    "telegram": 3, "discord": 3, "wordpress": 2,
}
EDITORIAL_DEFAULT_MAX_DAILY_POSTS = 6
EDITORIAL_DEFAULT_PLATFORM_DAILY_CAP = 1
EDITORIAL_UTC_SLOT_HOURS = (9, 11, 13, 15, 17, 19, 21, 23)
EDITORIAL_CATEGORY_ORDER = (
    "carousel", "text_starter", "text_cta", "short_clip", "single_image", "long_form",
)
EDITORIAL_PLATFORM_GROUPS: Dict[str, tuple[str, ...]] = {
    "carousel": ("instagram", "facebook", "threads", "tumblr", "bluesky", "mastodon", "telegram"),
    "short_clip": ("tiktok", "youtube"),
    "text_starter": ("threads", "bluesky", "x", "linkedin", "facebook", "mastodon", "telegram", "discord"),
    "text_cta": ("x", "threads", "bluesky", "linkedin", "facebook", "mastodon", "telegram", "discord"),
    "single_image": ("linkedin", "pinterest", "reddit", "flipboard", "discord"),
    "long_form": ("wordpress", "medium", "substack"),
}


def _with_cta_arm(url: str, cta_arm: str) -> str:
    """Attach the CTA experiment arm to first-party redirect links."""
    base = _text(url)
    arm = plain_line(cta_arm).lower()
    if not base or arm not in EXPERIMENT_CTA_ARMS:
        return base
    try:
        parts = urlsplit(base)
    except ValueError:
        return base
    if not parts.scheme or not parts.netloc:
        return base
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["cta_arm"] = arm
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


class ContentAmplification:
    """Read-only opportunity scoring and human-approved promotion drafts."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        reach_proof_factory: Optional[Callable[[], Dict[str, Any]]] = None,
    ):
        self.db_path = str(db_path)
        self.insights = PodcastInsights(db_path)
        self.reach_proof_factory = reach_proof_factory

    def _reach_proof(self) -> Dict[str, Any]:
        if not self.reach_proof_factory:
            return {}
        try:
            proof = self.reach_proof_factory() or {}
        except Exception:
            return {}
        return proof if isinstance(proof, dict) else {}

    def _episode_records(self, episode_ids: list[int]) -> Dict[int, Dict[str, Any]]:
        if not episode_ids:
            return {}
        placeholders = ",".join("?" for _ in episode_ids)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                f"""SELECT id, guest_name, guest_email, topic, category, episode_title,
                           published_title, working_title, public_episode_url, show_notes_url,
                           release_date, release_status, transcript_text, published_description,
                           rss_artwork_url, audio_enclosure_url, rss_duration_seconds
                    FROM episodes WHERE id IN ({placeholders})""",
                episode_ids,
            ).fetchall()
        return {int(row["id"]): dict(row) for row in rows}

    def episode_record(self, episode_id: int) -> Optional[Dict[str, Any]]:
        return self._episode_records([int(episode_id)]).get(int(episode_id))

    def public_episode_record(self, episode_id: int) -> Optional[Dict[str, Any]]:
        """Episode record with any missing RSS artwork/audio filled from the feed cache."""
        record = self.episode_record(episode_id)
        if not record:
            return None
        if (
            record.get("audio_enclosure_url")
            and record.get("rss_artwork_url")
            and record.get("published_description")
        ):
            return record
        link = _text(record.get("public_episode_url")) or _text(record.get("show_notes_url"))
        if not link:
            return record
        try:
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    """SELECT enclosure_url, artwork_url, description, duration_seconds
                       FROM rss_feed_items WHERE link = ? LIMIT 1""",
                    (link,),
                ).fetchone()
        except sqlite3.Error:
            row = None
        if not row:
            return record
        if not record.get("audio_enclosure_url") and row["enclosure_url"]:
            record["audio_enclosure_url"] = str(row["enclosure_url"])
        if not record.get("rss_artwork_url") and row["artwork_url"]:
            record["rss_artwork_url"] = str(row["artwork_url"])
        if not record.get("published_description") and row["description"]:
            record["published_description"] = str(row["description"])
        if not record.get("rss_duration_seconds") and row["duration_seconds"]:
            record["rss_duration_seconds"] = row["duration_seconds"]
        return record

    PAGE_CONTEXT_TTL_SECONDS = 7 * 24 * 60 * 60
    PAGE_CONTEXT_ERROR_TTL_SECONDS = 2 * 60 * 60

    def _episode_page_context(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Return cached editorial context parsed from the published episode page."""
        source_url = _text(record.get("show_notes_url") or record.get("public_episode_url"))
        if not source_url.startswith(("http://", "https://")):
            return {}
        try:
            episode_id = int(record.get("id") or 0)
        except (TypeError, ValueError):
            episode_id = 0
        now = time.time()
        if episode_id:
            try:
                with connect_database(self.db_path) as conn:
                    row = conn.execute(
                        """SELECT source_url, context_json, fetched_at
                           FROM episode_page_context WHERE episode_id = ?""",
                        (episode_id,),
                    ).fetchone()
            except sqlite3.Error:
                row = None
            if row and str(row[0]) == source_url:
                try:
                    cached = json.loads(str(row[1]) or "{}")
                    age = now - float(row[2] or 0)
                    ttl = self.PAGE_CONTEXT_TTL_SECONDS if cached else self.PAGE_CONTEXT_ERROR_TTL_SECONDS
                    if age < ttl:
                        return cached if isinstance(cached, dict) else {}
                except (TypeError, ValueError):
                    pass
        context = fetch_show_notes_context(source_url, guest_name=record.get("guest_name"))
        if not isinstance(context, dict):
            context = {}
        if episode_id:
            try:
                with connect_database(self.db_path) as conn:
                    conn.execute(
                        """INSERT INTO episode_page_context
                           (episode_id, source_url, context_json, fetched_at)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(episode_id) DO UPDATE SET
                             source_url=excluded.source_url,
                             context_json=excluded.context_json,
                             fetched_at=excluded.fetched_at""",
                        (
                            episode_id,
                            source_url,
                            json.dumps(context, ensure_ascii=False),
                            now,
                        ),
                    )
                    conn.commit()
            except sqlite3.Error:
                pass
        return context

    @staticmethod
    def _needs_page_context(record: Dict[str, Any], guest_raw: str) -> bool:
        source_url = _text(record.get("show_notes_url") or record.get("public_episode_url"))
        if not source_url:
            return False
        cleaned_title = ContentAmplification._preferred_episode_title(record, guest_raw)
        description = clean_post_text(record.get("published_description"))
        return (
            not cleaned_title
            or is_name_only_title(record.get("episode_title") or "", guest_raw)
            or len(description) < 70
        )

    @staticmethod
    def _preferred_episode_title(record: Dict[str, Any], guest_raw: str) -> str:
        for field in ("published_title", "episode_title", "working_title"):
            cleaned = clean_episode_title(record.get(field) or "", guest_raw)
            if cleaned and not is_name_only_title(cleaned, guest_raw):
                return cleaned
        return ""

    def _enrich_record(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Add published-page context to sparse episode records for copywriting."""
        enriched = dict(record or {})
        guest_raw = plain_line(enriched.get("guest_name"))
        if guest_raw and not plain_line(enriched.get("guest_display_name")):
            enriched["guest_display_name"] = display_guest_name(guest_raw)
        context: Dict[str, Any] = {}
        cached_context = enriched.get("page_context")
        if isinstance(cached_context, dict) and cached_context:
            context = dict(cached_context)
        elif self._needs_page_context(enriched, guest_raw):
            context = self._episode_page_context(enriched)
        if not context:
            return enriched
        page_title = _text(context.get("title"))
        description = clean_post_text(enriched.get("published_description"))
        current_title = self._preferred_episode_title(enriched, guest_raw)
        raw_episode_title = _text(enriched.get("episode_title"))
        if page_title and (
            not current_title
            or is_name_only_title(raw_episode_title, guest_raw)
            or len(description) < 70
        ):
            enriched["episode_title"] = page_title
            enriched["published_title"] = page_title
        if len(description) < 70:
            combined = context_source_notes(context, limit=3000)
            if combined:
                enriched["published_description"] = combined
        if context.get("guest_display"):
            enriched["guest_display_name"] = display_guest_name(context["guest_display"])
        if context.get("hook"):
            enriched["copy_hook"] = _text(context["hook"])
        if context.get("question"):
            enriched["copy_question"] = _text(context["question"])
        enriched["page_context"] = context
        return enriched

    @staticmethod
    def episode_destination(record: Dict[str, Any]) -> str:
        return (
            _text(record.get("public_episode_url"))
            or _text(record.get("show_notes_url"))
            or "https://mirrortalkpodcast.com/listen/"
        )

    def canonical_episode_destination(self, record: Dict[str, Any]) -> str:
        """Return the final listen URL, skipping Spotify's legacy redirector pages."""
        destination = self.episode_destination(record)
        canonical = canonical_spotify_episode_url(destination)
        if canonical:
            episode_id = int(record.get("id") or 0)
            if episode_id and canonical != _text(record.get("public_episode_url")):
                try:
                    with connect_database(self.db_path) as conn:
                        conn.execute(
                            "UPDATE episodes SET public_episode_url = ? WHERE id = ?",
                            (canonical, episode_id),
                        )
                        conn.execute(
                            "UPDATE rss_feed_items SET link = ? WHERE link = ?",
                            (canonical, destination),
                        )
                        conn.commit()
                except sqlite3.Error:
                    pass
            return canonical
        return destination

    def record_click(
        self,
        *,
        episode_id: int,
        platform: str,
        campaign: str,
        destination: str,
        referrer: str = "",
        visitor_hash: str = "",
        is_bot: bool = False,
        is_unique: Optional[bool] = None,
    ) -> None:
        """Persist one first-party amplification click without storing personal data."""
        episode = int(episode_id)
        platform = _text(platform)[:40]
        campaign = _text(campaign)[:120]
        visitor = _text(visitor_hash)[:64]
        with connect_database(self.db_path) as conn:
            if is_unique is None:
                if is_bot or not visitor:
                    unique = not is_bot
                else:
                    duplicate = conn.execute(
                        """SELECT 1 FROM amplification_clicks
                           WHERE episode_id = ? AND platform = ? AND campaign = ?
                             AND visitor_hash = ? AND is_bot = 0 AND is_unique = 1 LIMIT 1""",
                        (episode, platform, campaign, visitor),
                    ).fetchone()
                    unique = duplicate is None
            else:
                unique = bool(is_unique) and not is_bot
            conn.execute(
                """INSERT INTO amplification_clicks
                   (episode_id, platform, campaign, destination, referrer,
                    visitor_hash, is_bot, is_unique)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    episode, platform, campaign, _text(destination)[:2000],
                    _text(referrer)[:500], visitor, 1 if is_bot else 0,
                    1 if unique else 0,
                ),
            )
            if not is_bot:
                conn.execute(
                    """INSERT INTO funnel_events
                       (event_type, episode_id, platform, campaign, target, visitor_hash,
                        is_bot, is_unique, metadata_json)
                       VALUES ('click', ?, ?, ?, 'landing', ?, 0, ?, ?)""",
                    (
                        episode, platform, campaign, visitor, 1 if unique else 0,
                        '{"referrer_present": %s}' % ("true" if _text(referrer) else "false"),
                    ),
                )
            conn.commit()

    def performance(self) -> Dict[str, Any]:
        """Return first-party click attribution by platform and campaign."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                """SELECT platform, campaign, episode_id, COUNT(*) AS clicks,
                          MAX(clicked_at) AS last_click_at
                   FROM amplification_clicks
                   WHERE is_bot = 0 AND is_unique = 1
                   GROUP BY platform, campaign, episode_id
                   ORDER BY clicks DESC, platform"""
            ).fetchall()]
            totals = [dict(row) for row in conn.execute(
                """SELECT platform, COUNT(*) AS clicks
                   FROM amplification_clicks
                   WHERE is_bot = 0 AND is_unique = 1
                   GROUP BY platform ORDER BY clicks DESC"""
            ).fetchall()]
            raw = conn.execute("SELECT COUNT(*) FROM amplification_clicks").fetchone()[0]
            bot = conn.execute("SELECT COUNT(*) FROM amplification_clicks WHERE is_bot = 1").fetchone()[0]
            duplicate = conn.execute(
                "SELECT COUNT(*) FROM amplification_clicks WHERE is_bot = 0 AND is_unique = 0"
            ).fetchone()[0]
        by_episode: Dict[int, Dict[str, int]] = {}
        for row in rows:
            episode_id = int(row["episode_id"])
            by_episode.setdefault(episode_id, {})[str(row["platform"])] = int(row["clicks"])
        return {
            "by_platform": totals,
            "by_episode": by_episode,
            "rows": rows,
            "total_clicks": sum(int(row["clicks"]) for row in totals),
            "raw_total_clicks": int(raw),
            "bot_clicks_filtered": int(bot),
            "duplicate_clicks_filtered": int(duplicate),
        }

    CARD_SIZES = PLATFORM_SIZES
    FONT_DIR = Path(__file__).resolve().parent / "static" / "fonts"
    SERIES_LABELS = {
        "confessions series", "mirror talk", "mirror talk soulful conversations",
    }
    PALETTE = {
        "ink": (13, 11, 17),
        "ink_warm": (38, 18, 24),
        "orange": (255, 100, 34),
        "orange_soft": (255, 132, 82),
        "peach": (255, 216, 199),
        "cream": (255, 248, 239),
        "muted": (201, 187, 176),
        "gold": (233, 189, 101),
    }

    @classmethod
    def _is_series_guest(cls, guest_raw: str) -> bool:
        guest_key = " ".join(re.sub(r"[^a-z0-9 ]+", " ", guest_raw.casefold()).split())
        return guest_key in cls.SERIES_LABELS

    @staticmethod
    def _normalize_platform(platform: str) -> str:
        normalized = plain_line(platform).lower() or "instagram"
        return normalized if normalized in PLATFORM_SIZES else "instagram"

    def _artwork_copy(
        self, record: Dict[str, Any], copy_assist: Optional[Dict[str, Any]] = None,
        experiment: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Plain, grounded, non-repeating copy for the illustrated carousel."""
        record = self._enrich_record(record)
        experiment = experiment or {}
        copy_arm = plain_line(experiment.get("copy_arm")).lower()
        if copy_arm not in EXPERIMENT_COPY_ARMS:
            copy_arm = "editorial"
        art_arm = plain_line(experiment.get("art_arm")).lower()
        if art_arm not in EXPERIMENT_ART_ARMS:
            art_arm = "framed"
        raw_title = plain_line(
            _text(record.get("published_title"))
            or _text(record.get("working_title"))
            or _text(record.get("episode_title"))
        ) or ""
        guest_raw = plain_line(record.get("guest_name"))
        guest_display = plain_line(record.get("guest_display_name")) or display_guest_name(guest_raw)
        is_series = self._is_series_guest(guest_raw or guest_display)
        guest = "" if is_series else guest_display
        category = plain_line(record.get("category"))
        title = clean_episode_title(raw_title, guest_raw) or self._preferred_episode_title(record, guest_raw)
        if not title:
            title = f"Conversations on {category}" if category else "Mirror Talk"
        cover_hook, cover_subtitle = _split_cover_title(title)
        topic = plain_line(record.get("topic"))
        editorial = _editorial_sentences(record.get("published_description"))
        if not editorial and topic and topic.casefold() != title.casefold():
            topic_clean = clean_episode_title(topic, guest_raw)
            editorial = _split_sentences(topic_clean) if topic_clean else []

        release_text = str(record.get("release_date") or "")[:10]
        try:
            release_day = datetime.fromisoformat(release_text).date()
        except ValueError:
            release_day = None
        recent = bool(release_day and (datetime.now(timezone.utc).date() - release_day).days <= 21)
        edition_label = "NEW EPISODE" if recent else "FROM THE ARCHIVE"
        if copy_assist is None:
            copy_assist = build_episode_copy_assist({
                **record,
                "title": title,
                "episode_title": title,
                "guest_name": guest_raw,
                "category": category,
                "transcript_text": _text(record.get("transcript_text")),
            })
        summary = plain_line(copy_assist.get("summary"))
        social = plain_line(copy_assist.get("social_caption"))
        raw_quote = plain_line(copy_assist.get("quote_pull"))
        page_context = record.get("page_context") if isinstance(record.get("page_context"), dict) else {}
        context_bullets = [
            plain_line(item) for item in (page_context.get("bullets") or [])
            if plain_line(item)
        ][:4]
        hook_value = plain_line(record.get("copy_hook"))
        if hook_value:
            cleaned_editorial = []
            for sentence in editorial:
                value = strip_host_names(sentence)
                if value.casefold() == hook_value.casefold():
                    continue
                value = re.sub(r"\bjoins Mirror Talk to share\b", "shares", value, flags=re.IGNORECASE)
                value = re.sub(r"\bjoins us to explore\b", "explores", value, flags=re.IGNORECASE)
                if guest_raw and guest_display:
                    value = re.sub(
                        rf"\b{re.escape(guest_raw)}\b",
                        guest_display,
                        value,
                        flags=re.IGNORECASE,
                    )
                cleaned_editorial.append(_polish_sentence(value))
            story = _trim_story_chars(cleaned_editorial or editorial, 310)
        else:
            story = _trim_story_chars(editorial, 310)
        if not story:
            for candidate in (social, summary):
                if not candidate:
                    continue
                cleaned = re.sub(r"^new on mirror talk:\s*", "", candidate, flags=re.I)
                cleaned = re.sub(rf"^{re.escape(guest_raw)}\s+joins us\s+(to\s+)?", "", cleaned, flags=re.I)
                cleaned = cleaned.replace("Confessions Series joins us to ", "This Confessions Series episode explores ")
                cleaned = cleaned.replace(raw_title, "").replace(title, "").strip(" .;:")
                cleaned = re.sub(r"\bexplores explore\b", "explores", cleaned)
                cleaned = " ".join(cleaned.split()).strip()
                if len(cleaned.split()) >= 6:
                    story = _polish_sentence(cleaned)
                    break
        if not story:
            story = _category_fallback_body(category)
        story = _polish_sentence(story)

        # A complete, polished transcript or published-page quote is a strong
        # supporting line for the SVG card; carousel slides use one key idea each.
        quote_is_verbatim = False
        quote_text = ""
        quote_candidates = [raw_quote] if raw_quote else []
        quote_candidates.extend(page_context.get("quotes") or [])
        for candidate_source in quote_candidates:
            if not candidate_source:
                continue
            candidate = _polish_sentence(str(candidate_source)).strip().strip("“”\"'")
            words = candidate.split()
            if (
                re.search(r"""[.!?][”"']?$""", candidate)
                and 6 <= len(words) <= 34
                and 30 <= len(candidate) <= 210
                and not _BOILERPLATE_SENTENCE_RE.search(candidate)
            ):
                quote_text = candidate
                quote_is_verbatim = True
                break
        key_points = _key_points(
            editorial, record.get("published_description"), copy_assist,
            title=title, guest_raw=guest_raw, needed=3,
            priority_sentences=context_bullets,
        )
        if not quote_text:
            quote_text = next(
                (point for point in key_points if point.casefold() not in story.casefold()),
                key_points[0],
            )
        page_question = plain_line(record.get("copy_question"))
        reflection = page_question or reflection_question(
            category, " ".join([title, topic, category, story] + key_points)
        )
        episode_id = int(record.get("id") or 0)
        raw_description = record.get("published_description")
        source_notes = " ".join(editorial + _bullet_points(raw_description)).strip()
        if not source_notes:
            source_notes = clean_post_text(raw_description, keep_paragraphs=False) or " ".join(
                part for part in (summary, social, story) if part
            )
        source_notes = source_notes[:3000]
        artwork_url = _text(record.get("rss_artwork_url"))
        if not artwork_url and episode_id:
            generated_path = generated_artwork_path(episode_id)
            if generated_path is not None:
                artwork_url = generated_path.resolve().as_uri()
        base_copy = {
            "episode_id": episode_id,
            "title": title,
            "cover_hook": cover_hook,
            "cover_subtitle": cover_subtitle,
            "guest": guest,
            "category": category,
            "description": story,
            "story_text": story,
            "key_points": tuple(key_points),
            "quote": quote_text[:260],
            "quote_is_verbatim": quote_is_verbatim,
            "body": story,
            "summary": summary[:360],
            "edition_label": edition_label,
            "is_series": is_series,
            "reflection_question": reflection,
            "release_date": release_text,
            "artwork_url": artwork_url,
            "copy_arm": copy_arm,
            "art_arm": art_arm,
        }
        used_ai_copy = False
        if episode_id and social_copy_ai_enabled():
            source_hash = copy_source_hash(base_copy, source_notes)
            variant_key = "curiosity" if copy_arm == "curiosity" else ""
            ai_copy = get_cached_ai_copy(
                self.db_path, episode_id, source_hash, variant_key=variant_key
            )
            if ai_copy is None:
                ai_copy = generate_social_copy_with_ai(
                    title=title,
                    guest=guest or guest_raw,
                    category=category,
                    source_notes=source_notes,
                    base_copy=base_copy,
                    copy_arm=copy_arm,
                )
                if ai_copy is not None:
                    save_cached_ai_copy(
                        self.db_path, episode_id, source_hash, ai_copy, variant_key=variant_key
                    )
            if ai_copy is not None:
                base_copy = apply_ai_copy(base_copy, ai_copy)
                used_ai_copy = True
        if copy_arm == "curiosity" and not used_ai_copy:
            question = plain_line(base_copy.get("reflection_question"))
            if question and len(question.split()) <= 14:
                base_copy["cover_hook"] = question
        return base_copy

    def quote_card_png(
        self, episode_id: int, platform: str = "instagram",
        experiment: Optional[Dict[str, Any]] = None,
    ) -> bytes:
        """Build an illustrated, platform-sized episode card for social publishing."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        copy = self._artwork_copy(record, experiment=experiment)
        return render_card_png(copy, self._normalize_platform(platform))

    def carousel_pngs(
        self, episode_id: int, platform: str = "instagram",
        experiment: Optional[Dict[str, Any]] = None,
    ) -> list[Dict[str, Any]]:
        """Render the complete multi-image carousel for one platform."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        copy = self._artwork_copy(record, experiment=experiment)
        return render_carousel_pngs(copy, self._normalize_platform(platform))

    def _carousel_cache_dir(self) -> Path:
        configured = os.environ.get("MIRROR_TALK_SOCIAL_MEDIA_DIR", "").strip()
        root = Path(configured) if configured else Path(self.db_path).parent / "social_media"
        return root / "carousel_cache"

    def carousel_slide_bytes(
        self, episode_id: int, platform: str = "instagram", index: int = 0, *,
        experiment: Optional[Dict[str, Any]] = None, jpeg: bool = False,
    ) -> bytes:
        """Render (and disk-cache) one carousel slide for a public media fetch.

        Meta's image crawler abandons slow URLs, so slide requests must never
        render the whole carousel from scratch. The rendered bytes are cached
        under a content-addressed key on the app volume.
        """
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        normalized = self._normalize_platform(platform)
        copy = self._artwork_copy(record, experiment=experiment)
        slide_index = int(index)
        token = carousel_slide_cache_token(copy, normalized, slide_index)
        extension = "jpg" if jpeg else "png"
        cache_dir = self._carousel_cache_dir()
        cache_path = cache_dir / f"{token}.{extension}"
        try:
            if cache_path.is_file() and cache_path.stat().st_size > 0:
                return cache_path.read_bytes()
        except OSError:
            pass
        slide = render_carousel_slide_png(copy, normalized, slide_index)
        png = slide["png"]
        if jpeg:
            image = Image.open(BytesIO(png)).convert("RGB")
            output = BytesIO()
            image.save(output, format="JPEG", quality=92, optimize=True)
            payload = output.getvalue()
        else:
            payload = png
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            temporary = cache_dir / f".{cache_path.name}.{os.getpid()}.{secrets.token_hex(4)}.part"
            temporary.write_bytes(payload)
            temporary.replace(cache_path)
            cutoff = time.time() - 30 * 24 * 3600
            for old in cache_dir.glob("*.*"):
                try:
                    if old.stat().st_mtime < cutoff:
                        old.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            pass
        return payload

    def prime_carousel_slides(
        self, episode_id: int, platform: str, slides: list[Dict[str, Any]], *,
        experiment: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Write already-rendered slides to the media cache as fast JPEGs."""
        record = self.episode_record(episode_id)
        if not record:
            return 0
        normalized = self._normalize_platform(platform)
        copy = self._artwork_copy(record, experiment=experiment)
        cache_dir = self._carousel_cache_dir()
        written = 0
        for slide in slides or []:
            try:
                index = int(slide.get("index", 0))
                png = slide.get("png") or b""
                if not png:
                    continue
                token = carousel_slide_cache_token(copy, normalized, index)
                image = Image.open(BytesIO(png)).convert("RGB")
                output = BytesIO()
                image.save(output, format="JPEG", quality=92, optimize=True)
                cache_dir.mkdir(parents=True, exist_ok=True)
                target = cache_dir / f"{token}.jpg"
                temporary = cache_dir / f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.part"
                temporary.write_bytes(output.getvalue())
                temporary.replace(target)
                written += 1
            except Exception:
                continue
        return written

    def prewarm_carousel_slides(
        self, episode_id: int, platform: str = "instagram", *,
        experiment: Optional[Dict[str, Any]] = None, jpeg: bool = False,
    ) -> int:
        """Write every slide for an episode to the fast media cache before publishing."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        normalized = self._normalize_platform(platform)
        copy = self._artwork_copy(record, experiment=experiment)
        count = 0
        for spec in carousel_specs(copy, normalized):
            self.carousel_slide_bytes(
                episode_id, normalized, int(spec["index"]),
                experiment=experiment, jpeg=jpeg,
            )
            count += 1
        return count

    def episode_cover_art_bytes(self, episode_id: int) -> bytes:
        """Return the original episode cover art when a trusted RSS image is available."""
        record = self.episode_record(episode_id)
        if not record:
            return b""
        record = self._enrich_record(record)
        return episode_artwork_upload_bytes(_text(record.get("rss_artwork_url")))

    def publish_slides(
        self, episode_id: int, platform: str = "instagram",
        experiment: Optional[Dict[str, Any]] = None,
    ) -> list[Dict[str, Any]]:
        """Slides to actually upload: LinkedIn gets a clean single cover card."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        normalized = self._normalize_platform(platform)
        copy = self._artwork_copy(record, experiment=experiment)
        profile = media_pack(normalized)
        if int(profile["slide_count"]) == 1:
            png = render_card_png(copy, normalized)
            title = plain_line(copy.get("title")) or "Mirror Talk"
            guest = plain_line(copy.get("guest"))
            alt = (
                f"{profile['label']} artwork for {title}"
                + (f" with {guest}" if guest else "")
                + "."
            )
            return [{
                "index": 0,
                "total": 1,
                "kind": "cover",
                "label": profile["cta_label"],
                "alt_text": alt,
                "png": png,
            }]
        return render_carousel_pngs(copy, normalized)

    def carousel_manifest(
        self, episode_id: int, platform: str = "instagram",
        experiment: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Return slide metadata and authenticated image paths without rendering PNGs."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        normalized = self._normalize_platform(platform)
        copy = self._artwork_copy(record, experiment=experiment)
        specs = carousel_specs(copy, normalized)
        slides = []
        for spec in specs:
            index = int(spec["index"])
            slides.append({
                "index": index,
                "total": int(spec["total"]),
                "kind": spec["kind"],
                "label": spec["label"],
                "alt_text": spec["alt_text"],
                "image_path": f"/api/amplification/{int(episode_id)}/carousel/{index}.png?platform={normalized}",
            })
        return {
            "episode_id": int(episode_id),
            "platform": normalized,
            "media_pack": media_pack_brief(normalized),
            "slide_count": len(slides),
            "slides": slides,
        }

    @staticmethod
    def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
        words = plain_line(text).split()
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            box = draw.textbbox((0, 0), candidate, font=font)
            if box[2] <= max_width or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines

    @staticmethod
    def _hex(color: tuple) -> str:
        return "#{:02x}{:02x}{:02x}".format(int(color[0]), int(color[1]), int(color[2]))

    def quote_card_svg(self, episode_id: int) -> str:
        """Build an illustrated, on-brand editorial quote card SVG from episode metadata."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        copy = self._artwork_copy(record)
        title = copy["title"]
        guest_raw = plain_line(record.get("guest_name"))
        guest = copy["guest"]
        description = copy["description"]
        category = copy["category"]
        label = category.upper() if category else (guest_raw.upper() if copy["is_series"] else "NEW CONVERSATION")
        edition_label = copy["edition_label"]
        theme = THEMES[select_theme(category)]
        sky_top = self._hex(theme["sky"][0][1])
        sky_mid = self._hex(theme["sky"][2][1])
        sky_low = self._hex(theme["sky"][4][1])
        sky_horizon = self._hex(theme["sky"][-1][1])
        glow = self._hex(theme["glow"])
        sun = self._hex(theme["sun"])
        ridge_far = self._hex(theme["ridge_far"])
        ridge_near = self._hex(theme["ridge_near"])
        ridge_front = self._hex(theme["ridge_front"])
        water_top = self._hex(theme["water_top"])
        water_bottom = self._hex(theme["water_bottom"])
        accent = self._hex(theme["accent"])
        # Deterministic decorative geometry without importing random state.
        seed = sum(ord(ch) for ch in (title + guest_raw)) or 7
        stars = []
        for index in range(46):
            x = (index * 197 + seed * 37) % 1040 + 20
            y = (index * 83 + seed * 11) % 360 + 20
            radius = 1.1 + ((index * 7 + seed) % 3) * 0.5
            opacity = 0.25 + ((index * 13 + seed) % 40) / 100
            stars.append(f'<circle cx="{x}" cy="{y}" r="{radius:.1f}" fill="#fff0dc" fill-opacity="{opacity:.2f}"/>')
        title_lines = textwrap.wrap(title, width=22)[:4]
        title_markup = "".join(
            f'<tspan x="112" dy="{0 if index == 0 else 78}">{html_escape(line)}</tspan>'
            for index, line in enumerate(title_lines)
        )
        guest_line = "A Mirror Talk series" if copy["is_series"] else (f"with {guest}" if guest else "")
        desc_lines = textwrap.wrap(description, width=46)[:3] if description else []
        desc_markup = "".join(
            f'<tspan x="112" dy="{0 if index == 0 else 38}">{html_escape(line)}</tspan>'
            for index, line in enumerate(desc_lines)
        )
        logo_path = Path(__file__).resolve().parent / "static" / "mirror-talk-logo.png"
        logo_href = ""
        if logo_path.exists():
            try:
                import base64

                logo_href = "data:image/png;base64," + base64.b64encode(logo_path.read_bytes()).decode("ascii")
            except Exception:
                logo_href = ""
        logo_markup = (
            f'<image x="112" y="84" width="86" height="86" href="{logo_href}" clip-path="url(#logoClip)"/>'
            if logo_href else ""
        )
        ridge_a = "M0 860 L120 800 L240 836 L360 778 L500 842 L640 802 L780 848 L920 790 L1080 840 L1080 920 L0 920 Z"
        ridge_b = "M0 884 L170 842 L310 876 L470 832 L640 878 L820 844 L980 880 L1080 858 L1080 930 L0 930 Z"
        wave_bars = []
        for index in range(26):
            amp = 10 + int(22 * abs((index % 7) - 3) / 3) + (6 if index % 3 == 0 else 0)
            x = 112 + index * 10
            wave_bars.append(f'<rect x="{x}" y="{1154 - amp}" width="5" height="{amp * 2}" rx="2.5" fill="{accent}"/>')
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1350" viewBox="0 0 1080 1350" role="img" aria-label="Mirror Talk episode card for {html_escape(title)}">
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="{sky_top}"/>
      <stop offset="0.38" stop-color="{sky_mid}"/>
      <stop offset="0.62" stop-color="{sky_low}"/>
      <stop offset="0.72" stop-color="{sky_horizon}"/>
    </linearGradient>
    <radialGradient id="sunGlow" cx="0.7" cy="0.33" r="0.45">
      <stop offset="0" stop-color="{glow}" stop-opacity="0.85"/>
      <stop offset="0.4" stop-color="{glow}" stop-opacity="0.28"/>
      <stop offset="1" stop-color="{glow}" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="water" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="{water_top}"/>
      <stop offset="1" stop-color="{water_bottom}"/>
    </linearGradient>
    <linearGradient id="scrim" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0.24" stop-color="#090710" stop-opacity="0"/>
      <stop offset="0.36" stop-color="#090710" stop-opacity="0.72"/>
      <stop offset="0.52" stop-color="#090710" stop-opacity="0.9"/>
      <stop offset="1" stop-color="#090710" stop-opacity="0.92"/>
    </linearGradient>
    <clipPath id="logoClip"><circle cx="155" cy="127" r="43"/></clipPath>
  </defs>
  <rect width="1080" height="1350" fill="url(#sky)"/>
  {''.join(stars)}
  <rect width="1080" height="1000" fill="url(#sunGlow)"/>
  <circle cx="750" cy="330" r="92" fill="{sun}"/>
  <path d="{ridge_a}" fill="{ridge_far}" opacity="0.82"/>
  <path d="{ridge_b}" fill="{ridge_near}" opacity="0.95"/>
  <rect x="0" y="880" width="1080" height="470" fill="url(#water)"/>
  <g fill="{sun}" opacity="0.5">
    <rect x="650" y="914" width="200" height="5" rx="2.5"/><rect x="615" y="940" width="270" height="6" rx="3"/>
    <rect x="578" y="972" width="344" height="7" rx="3.5"/><rect x="540" y="1010" width="420" height="8" rx="4"/>
    <rect x="500" y="1054" width="500" height="9" rx="4.5"/><rect x="460" y="1104" width="580" height="10" rx="5"/>
  </g>
  <path d="M0 1330 Q180 1280 340 1316 T700 1324 T1080 1300 L1080 1350 L0 1350 Z" fill="{ridge_front}"/>
  <rect width="1080" height="1350" fill="url(#scrim)"/>
  <rect x="24" y="24" width="1032" height="1302" rx="22" fill="none" stroke="#fff0dc" stroke-opacity="0.13" stroke-width="2"/>
  {logo_markup}
  <text x="216" y="122" fill="#fff8ef" font-family="Lato, Helvetica, Arial, sans-serif" font-size="32" font-weight="900" letter-spacing="1.5">MIRROR TALK</text>
  <text x="216" y="152" fill="#cebeb2" font-family="Lato, Helvetica, Arial, sans-serif" font-size="13" font-weight="700" letter-spacing="2.8">SOULFUL CONVERSATIONS</text>
  <rect x="784" y="92" width="184" height="50" rx="25" fill="#0c0912" fill-opacity="0.45" stroke="{accent}" stroke-width="2"/>
  <text x="876" y="124" text-anchor="middle" fill="#ffdcc8" font-family="Lato, Helvetica, Arial, sans-serif" font-size="15" font-weight="700" letter-spacing="1.2">{html_escape(edition_label)}</text>
  <text x="112" y="454" fill="{accent}" font-family="Lato, Helvetica, Arial, sans-serif" font-size="21" font-weight="700" letter-spacing="3">{html_escape(label[:54])}</text>
  <text x="112" y="552" fill="#fff8ef" font-family="'Libre Baskerville', Georgia, serif" font-size="68" font-weight="700">{title_markup}</text>
  <line x1="112" y1="898" x2="200" y2="898" stroke="#f0c67c" stroke-width="4"/>
  <text x="112" y="950" fill="#ffdcc8" font-family="Lato, Helvetica, Arial, sans-serif" font-size="31" font-weight="700">{html_escape(guest_line)}</text>
  <text x="112" y="1006" fill="#ebded4" font-family="'Libre Baskerville', Georgia, serif" font-size="28">{desc_markup}</text>
  <g>{''.join(wave_bars)}</g>
  <text x="112" y="1198" fill="{accent}" font-family="Lato, Helvetica, Arial, sans-serif" font-size="17" font-weight="700" letter-spacing="1.8">LISTEN WHEREVER YOU GET YOUR PODCASTS</text>
  <text x="112" y="1242" fill="#fff8ef" font-family="Lato, Helvetica, Arial, sans-serif" font-size="30" font-weight="700">mirrortalkpodcast.com</text>
</svg>"""

    @staticmethod
    def publishing_webhook_configured() -> bool:
        return bool(os.environ.get("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", "").strip())

    @staticmethod
    def bundle_social_configured() -> bool:
        enabled = os.environ.get("MIRROR_TALK_BUNDLE_SOCIAL_ENABLED", "true").strip().lower()
        if enabled in {"0", "false", "no", "off", "disabled"}:
            return False
        return bool(
            os.environ.get("BUNDLE_SOCIAL_API_KEY", "").strip()
            and os.environ.get("BUNDLE_SOCIAL_TEAM_ID", "").strip()
        )

    @staticmethod
    def autopublish_settings() -> Dict[str, Any]:
        enabled = os.environ.get(
            "MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "false"
        ).strip().lower() == "true"
        raw_platforms = os.environ.get(
            "MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS",
            "linkedin,x,instagram,facebook,threads,bluesky,pinterest,tumblr",
        )
        platforms = [
            item.strip().lower()
            for item in raw_platforms.split(",")
            if item.strip().lower() in {
                "linkedin", "x", "instagram", "facebook", "threads", "bluesky",
                "youtube", "tiktok", "reddit", "newsletter", "wordpress",
                "pinterest", "tumblr", "mastodon", "medium", "substack",
                "flipboard", "telegram", "discord",
            }
        ]
        # WordPress promo posts are enabled by default. Jetpack Publicize is
        # disabled per post in WordPressPublisher, so Jetpack no longer
        # cross-posts duplicates to social networks; this flag remains an
        # explicit operator kill switch.
        wordpress_promo_enabled = os.environ.get(
            "MIRROR_TALK_AMPLIFICATION_ENABLE_WORDPRESS_PROMO", "true"
        ).strip().lower() not in {"0", "false", "no", "off"}
        if not wordpress_promo_enabled:
            platforms = [item for item in platforms if item != "wordpress"]
        try:
            min_score = int(float(os.environ.get("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_MIN_SCORE", "85")))
        except (TypeError, ValueError):
            min_score = 85
        try:
            daily_limit = int(float(os.environ.get("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_DAILY_LIMIT", "1")))
        except (TypeError, ValueError):
            daily_limit = 1
        pack_mode = os.environ.get(
            "MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PACK_MODE", "true"
        ).strip().lower() not in {"false", "0", "no", "off"}
        try:
            cooldown_days = int(float(os.environ.get("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_COOLDOWN_DAYS", "30")))
        except (TypeError, ValueError):
            cooldown_days = 30
        try:
            max_daily_posts = int(float(os.environ.get(
                EDITORIAL_MAX_DAILY_POSTS_ENV, str(EDITORIAL_DEFAULT_MAX_DAILY_POSTS)
            )))
        except (TypeError, ValueError):
            max_daily_posts = EDITORIAL_DEFAULT_MAX_DAILY_POSTS
        try:
            platform_daily_cap = int(float(os.environ.get(
                EDITORIAL_PLATFORM_DAILY_CAP_ENV, str(EDITORIAL_DEFAULT_PLATFORM_DAILY_CAP)
            )))
        except (TypeError, ValueError):
            platform_daily_cap = EDITORIAL_DEFAULT_PLATFORM_DAILY_CAP
        editorial_enabled = os.environ.get(EDITORIAL_MODE_ENV, "true").strip().lower() not in {
            "0", "false", "no", "off", "disabled",
        }
        weekly_caps = {
            platform: ContentAmplification._editorial_weekly_cap(platform)
            for platform in PLATFORM_CONTENT_FORMATS
        }
        webhook_configured = ContentAmplification.publishing_webhook_configured()
        bundle_configured = ContentAmplification.bundle_social_configured()
        return {
            "enabled": enabled,
            "allowed_platforms": platforms,
            "min_score": max(0, min(100, min_score)),
            "daily_limit": max(1, min(10, daily_limit)),
            "pack_mode": pack_mode,
            "cooldown_days": max(1, min(365, cooldown_days)),
            "editorial_mode": editorial_enabled,
            "max_daily_posts": max(1, min(30, max_daily_posts)),
            "max_per_platform_per_day": max(1, min(5, platform_daily_cap)),
            "weekly_caps": weekly_caps,
            "webhook_configured": webhook_configured,
            "bundle_social_configured": bundle_configured,
            "publishing_configured": webhook_configured or bundle_configured,
        }

    @staticmethod
    def _editorial_weekly_cap(platform: str) -> int:
        key = plain_line(platform).lower()
        raw = os.environ.get(
            f"MIRROR_TALK_AMPLIFICATION_WEEKLY_CAP_{key.upper()}",
            str(EDITORIAL_PLATFORM_WEEKLY_CAPS.get(key, 3)),
        )
        try:
            return max(1, min(14, int(float(raw))))
        except (TypeError, ValueError):
            return int(EDITORIAL_PLATFORM_WEEKLY_CAPS.get(key, 3))

    @staticmethod
    def _timing_experiment_enabled() -> bool:
        return os.environ.get(TIMING_EXPERIMENT_ENV, "false").strip().lower() in {
            "1", "true", "yes", "on",
        }

    def _preferred_arm(self, name: str) -> str:
        try:
            with connect_database(self.db_path) as conn:
                row = conn.execute(
                    "SELECT settings_json FROM growth_loops WHERE name = 'social_timing'"
                ).fetchone()
            if row and row[0]:
                payload = __import__("json").loads(str(row[0]))
                preferred = (payload or {}).get("preferred_arms") or {}
                return plain_line(preferred.get(name))
        except Exception:
            return ""
        return ""

    def _choose_arm(self, name: str, arms: tuple[str, ...], episode_id: int, day: str) -> str:
        digest = int(
            hashlib.sha256(f"{name}:{episode_id}:{day}".encode("utf-8")).hexdigest()[:8], 16
        )
        exploration_pct = 15
        try:
            with connect_database(self.db_path) as conn:
                row = conn.execute(
                    "SELECT exploration_rate FROM growth_loops WHERE name='social_timing'"
                ).fetchone()
            if row and row[0] is not None:
                exploration_pct = max(0, min(100, int(round(float(row[0]) * 100))))
        except Exception:
            exploration_pct = 15
        preferred = self._preferred_arm(name)
        if preferred in arms and digest % 100 < 100 - exploration_pct:
            return preferred
        return arms[digest % len(arms)]

    def assign_experiment_arms(
        self, episode_id: int, cycle_date: Optional[str] = None,
        *, timing_experiment: Optional[bool] = None, conn: Any = None,
    ) -> Dict[str, str]:
        day = cycle_date or datetime.now(timezone.utc).date().isoformat()
        timing_enabled = (
            self._timing_experiment_enabled() if timing_experiment is None
            else bool(timing_experiment)
        )
        registry = ExperimentRegistry(self.db_path)
        copy_arm = registry.assign("social:copy_arm", "episode", int(episode_id), EXPERIMENT_COPY_ARMS, conn=conn)["arm"]
        art_arm = registry.assign("social:art_arm", "episode", int(episode_id), EXPERIMENT_ART_ARMS, conn=conn)["arm"]
        timing_arm = (
            registry.assign("social:timing_arm", "episode", int(episode_id), EXPERIMENT_TIMING_ARMS, conn=conn)["arm"]
            if timing_enabled else "immediate"
        )
        cta_arm = registry.assign("social:cta_arm", "episode", int(episode_id), EXPERIMENT_CTA_ARMS, conn=conn)["arm"]
        return {
            "copy_arm": copy_arm,
            "art_arm": art_arm,
            "timing_arm": timing_arm,
            "cta_arm": cta_arm,
            "experiment_arm": f"copy:{copy_arm}|art:{art_arm}|timing:{timing_arm}|cta:{cta_arm}",
            "assignment_day": day,
        }

    @staticmethod
    def bundle_monthly_limit() -> int:
        try:
            value = int(float(os.environ.get(BUNDLE_QUOTA_ENV, "20")))
        except (TypeError, ValueError):
            value = 20
        return max(1, min(10000, value))

    @staticmethod
    def bundle_reserved_platforms() -> set[str]:
        raw = os.environ.get(BUNDLE_RESERVED_ENV, "")
        names = {
            item.strip().lower() for item in raw.split(",") if item.strip()
        }
        if "all" in names or "*" in names:
            return {"all"}
        return names

    @staticmethod
    def is_bundle_quota_error(error: Any) -> bool:
        message = str(error or "").lower()
        return any(token in message for token in (
            "monthly post limit", "monthly limit reached", "limit for this month",
            "post limit reached for this month", "quota exceeded",
        ))

    def bundle_quota_status(self) -> Dict[str, Any]:
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        limit_value = self.bundle_monthly_limit()
        stored_used = 0
        exhausted_at = None
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                "SELECT used, limit_value, exhausted_at FROM bundle_quota_usage WHERE month = ?",
                (month,),
            ).fetchone()
            if row:
                stored_used = int(row[0] or 0)
                limit_value = int(row[1] or limit_value)
                exhausted_at = row[2]
            try:
                sent_amp = conn.execute(
                    """SELECT COUNT(*) FROM amplification_posts
                       WHERE provider = 'bundle.social' AND status = 'sent'
                         AND strftime('%Y-%m', sent_at) = ?""",
                    (month,),
                ).fetchone()[0]
            except sqlite3.Error:
                sent_amp = 0
            try:
                sent_clips = conn.execute(
                    """SELECT COUNT(*) FROM social_clip_posts
                       WHERE provider = 'bundle.social' AND status = 'posted'
                         AND strftime('%Y-%m', sent_at) = ?""",
                    (month,),
                ).fetchone()[0]
            except sqlite3.Error:
                sent_clips = 0
            try:
                prior_quota_error = conn.execute(
                    """SELECT MAX(created_at) FROM amplification_posts
                       WHERE strftime('%Y-%m', created_at) = ?
                         AND lower(last_error) LIKE '%monthly post limit%'""",
                    (month,),
                ).fetchone()[0]
            except sqlite3.Error:
                prior_quota_error = None
        used = max(int(stored_used), int(sent_amp or 0) + int(sent_clips or 0))
        if prior_quota_error:
            used = max(used, limit_value)
            exhausted_at = exhausted_at or prior_quota_error
        remaining = max(0, limit_value - used)
        return {
            "month": month,
            "used": used,
            "limit": limit_value,
            "remaining": remaining,
            "reserved_platforms": sorted(
                arm for arm in self.bundle_reserved_platforms() if arm != "all"
            ),
            "exhausted": remaining <= 0 or bool(exhausted_at),
            "exhausted_at": exhausted_at,
        }

    def record_bundle_usage(self, count: int = 1) -> Dict[str, Any]:
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        used = max(0, int(count))
        limit_value = self.bundle_monthly_limit()
        with connect_database(self.db_path) as conn:
            conn.execute(
                """INSERT INTO bundle_quota_usage (month, used, limit_value, updated_at)
                   VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(month) DO UPDATE SET
                     used = bundle_quota_usage.used + excluded.used,
                     limit_value = excluded.limit_value,
                     updated_at = CURRENT_TIMESTAMP""",
                (month, used, limit_value),
            )
            conn.commit()
        return self.bundle_quota_status()

    def record_bundle_exhausted(self, error: str) -> Dict[str, Any]:
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        match = re.search(r"limit(?: for this month)? is (\d+)\s+posts?", str(error), re.I)
        limit_value = int(match.group(1)) if match else self.bundle_monthly_limit()
        limit_value = max(1, min(10000, limit_value))
        with connect_database(self.db_path) as conn:
            conn.execute(
                """INSERT INTO bundle_quota_usage
                   (month, used, limit_value, exhausted_at, last_error, updated_at)
                   VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(month) DO UPDATE SET
                     used = MAX(bundle_quota_usage.used, excluded.used),
                     limit_value = excluded.limit_value,
                     exhausted_at = COALESCE(bundle_quota_usage.exhausted_at, CURRENT_TIMESTAMP),
                     last_error = excluded.last_error,
                     updated_at = CURRENT_TIMESTAMP""",
                (month, limit_value, limit_value, str(error)[:500]),
            )
            conn.commit()
        return self.bundle_quota_status()

    def bundle_platform_allowed(
        self, platform: str, *, direct_available: bool = False,
    ) -> tuple[bool, str]:
        if direct_available:
            return True, ""
        platform = plain_line(platform).lower()
        status = self.bundle_quota_status()
        reserved = self.bundle_reserved_platforms()
        if reserved and platform not in reserved and "all" not in reserved:
            return False, (
                f"Bundle.social monthly quota is reserved for {', '.join(sorted(reserved))}. "
                f"Connect {platform} directly to publish it without Bundle.social."
            )
        if status["remaining"] <= 0:
            return False, (
                f"Bundle.social monthly post limit reached ({status['limit']} posts for {status['month']}); "
                "queued posts are held instead of retrying until the next monthly reset."
            )
        return True, ""

    def format_platform_performance(self, *, conn: Any = None) -> Dict[str, Any]:
        """Return measured format/platform multipliers for editorial selection.

        Uses one latest valid engagement snapshot per published post so daily
        captures never pseudo-replicate. Platforms or formats with fewer than
        three measured posts stay neutral until real evidence exists.
        """
        def load(connection: Any) -> Dict[str, Any]:
            rows = connection.execute(
                """SELECT s.amplification_post_id AS post_id, s.platform, s.captured_date,
                          s.captured_at, s.impressions, s.views, s.likes, s.comments,
                          s.shares, s.saves, s.error_code,
                          COALESCE(p.format, '') AS format
                   FROM social_post_engagement s
                   JOIN amplification_posts p ON p.id = s.amplification_post_id
                   WHERE p.sent_at IS NOT NULL
                     AND COALESCE(s.error_code, '') = ''
                     AND s.captured_date >= date('now', '-60 day')
                   ORDER BY s.captured_date ASC, s.captured_at ASC"""
            ).fetchall()
            latest: Dict[int, Dict[str, Any]] = {}
            for row in rows:
                post_id = int(row["post_id"])
                metrics = {}
                for key in ("impressions", "views", "likes", "comments", "shares", "saves"):
                    value = row[key]
                    if value is not None:
                        try:
                            metrics[key] = max(0, int(value))
                        except (TypeError, ValueError):
                            continue
                if not metrics:
                    continue
                latest[post_id] = {
                    "platform": plain_line(row["platform"]).lower(),
                    "format": plain_line(row["format"]).lower(),
                    "score": float(social_engagement_score(metrics)),
                }
            platform_scores: Dict[str, list[float]] = {}
            format_scores: Dict[str, list[float]] = {}
            platform_format_scores: Dict[tuple[str, str], list[float]] = {}
            for item in latest.values():
                platform = item["platform"]
                content_format = item["format"]
                if not platform:
                    continue
                score = item["score"]
                platform_scores.setdefault(platform, []).append(score)
                if content_format:
                    format_scores.setdefault(content_format, []).append(score)
                    platform_format_scores.setdefault((platform, content_format), []).append(score)
            all_scores = [score for scores in platform_scores.values() for score in scores]
            baseline = sum(all_scores) / len(all_scores) if all_scores else 0.0

            def ratio_weight(average: float, reference: float, *, spread: float, low: float, high: float) -> float:
                if reference <= 0 or average <= 0:
                    return 1.0
                ratio = average / reference
                return round(max(low, min(high, 1.0 + spread * (ratio - 1.0))), 3)

            platform_weights: Dict[str, float] = {}
            platform_samples: Dict[str, int] = {}
            for platform, scores in platform_scores.items():
                platform_samples[platform] = len(scores)
                if len(scores) >= 3:
                    platform_weights[platform] = ratio_weight(
                        sum(scores) / len(scores), baseline, spread=0.35, low=0.80, high=1.25,
                    )
                else:
                    platform_weights[platform] = 1.0
            global_format_weights: Dict[str, float] = {}
            format_samples: Dict[str, int] = {}
            for content_format, scores in format_scores.items():
                format_samples[content_format] = len(scores)
                if len(scores) >= 3:
                    global_format_weights[content_format] = ratio_weight(
                        sum(scores) / len(scores), baseline, spread=0.35, low=0.80, high=1.25,
                    )
                else:
                    global_format_weights[content_format] = 1.0
            platform_format_weights: Dict[str, Dict[str, float]] = {}
            for (platform, content_format), scores in platform_format_scores.items():
                platform_average = (
                    sum(platform_scores.get(platform) or []) / len(platform_scores.get(platform) or [])
                    if platform_scores.get(platform) else baseline
                )
                weight = 1.0
                if len(scores) >= 3:
                    weight = ratio_weight(
                        sum(scores) / len(scores), platform_average,
                        spread=0.40, low=0.80, high=1.30,
                    )
                platform_format_weights.setdefault(platform, {})[content_format] = weight
            return {
                "platform_weights": platform_weights,
                "global_format_weights": global_format_weights,
                "platform_format_weights": platform_format_weights,
                "samples": {
                    "platforms": platform_samples,
                    "formats": format_samples,
                    "platform_formats": {
                        f"{platform}:{content_format}": len(scores)
                        for (platform, content_format), scores in platform_format_scores.items()
                    },
                },
                "measured_posts": len(latest),
            }

        if conn is None:
            with connect_database(self.db_path) as connection:
                connection.row_factory = sqlite3.Row
                return load(connection)
        return load(conn)

    @staticmethod
    def _editorial_now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _editorial_rotate(items: tuple[str, ...], offset: int) -> list[str]:
        if not items:
            return []
        start = int(offset) % len(items)
        return list(items[start:]) + list(items[:start])

    def _queue_editorial_auto_publish(
        self,
        opportunities: list[dict[str, Any]],
        *,
        allowed_platforms: list[str],
        min_score: int = 85,
        daily_limit: int = 1,
        cooldown_days: int = 30,
        timing_experiment: Optional[bool] = None,
    ) -> Dict[str, int]:
        """Queue one small, mixed-format daily editorial pack with cadence caps.

        Each selected platform gets at most one carefully chosen format for the
        episode: carousel, short clip, plain-text conversation starter, text
        starter with a CTA/link, single image, or long-form companion. Per-platform
        daily/weekly caps and a global daily cap keep every channel from turning
        into a repetitive daily broadcast.
        """
        allowed = [
            platform for platform in allowed_platforms
            if platform in PLATFORM_CONTENT_FORMATS
        ]
        if not allowed:
            return {"queued": 0, "skipped": 0}
        settings = self.autopublish_settings()
        max_daily_posts = int(settings.get("max_daily_posts") or EDITORIAL_DEFAULT_MAX_DAILY_POSTS)
        platform_daily_cap = int(
            settings.get("max_per_platform_per_day") or EDITORIAL_DEFAULT_PLATFORM_DAILY_CAP
        )
        weekly_caps = settings.get("weekly_caps") or {}
        now = self._editorial_now()
        today_date = now.date()
        today = today_date.isoformat()
        future_slots = [
            datetime(
                today_date.year, today_date.month, today_date.day, hour, 0, 0,
                tzinfo=timezone.utc,
            )
            for hour in EDITORIAL_UTC_SLOT_HOURS
        ]
        future_slots = [moment for moment in future_slots if moment > now + timedelta(minutes=2)]
        if not future_slots:
            return {"queued": 0, "skipped": 0}
        cutoff = (
            now - timedelta(days=max(1, int(cooldown_days)))
        ).strftime("%Y-%m-%d %H:%M:%S")
        week_start_date = today_date - timedelta(days=6)
        editorial_start = os.environ.get(EDITORIAL_START_DATE_ENV, "").strip()
        if editorial_start:
            try:
                parsed_start = datetime.fromisoformat(editorial_start).date()
                if parsed_start > week_start_date:
                    week_start_date = parsed_start
            except ValueError:
                pass
        week_start = week_start_date.isoformat()
        queued = 0
        skipped = 0
        exposures: list[tuple[str, int, str, int, str]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            started_today = {
                int(row[0]) for row in conn.execute(
                    """SELECT DISTINCT episode_id FROM amplification_posts
                       WHERE DATE(created_at) = ? AND status != 'cancelled'
                         AND campaign LIKE 'amplify_episode_%'""",
                    (today,),
                ).fetchall()
            }
            remaining_packs = max(0, int(daily_limit) - len(started_today))
            if remaining_packs <= 0:
                return {"queued": 0, "skipped": 0}
            existing_daily: Dict[tuple[str, str], int] = {}
            for row in conn.execute(
                """SELECT platform, DATE(COALESCE(scheduled_for, sent_at, created_at)) AS post_date,
                          COUNT(*) AS count
                   FROM amplification_posts
                   WHERE status != 'cancelled'
                     AND DATE(COALESCE(scheduled_for, sent_at, created_at)) >= ?
                   GROUP BY platform, post_date""",
                (week_start,),
            ).fetchall():
                key = (str(row["post_date"]), str(row["platform"] or "").lower())
                existing_daily[key] = existing_daily.get(key, 0) + int(row["count"] or 0)

            def day_total(date_key: str) -> int:
                return sum(count for (day, _platform), count in existing_daily.items() if day == date_key)

            def day_platform(date_key: str, platform: str) -> int:
                return existing_daily.get((date_key, platform), 0)

            def week_platform(date_key: str, platform: str) -> int:
                return sum(
                    count
                    for (day, item_platform), count in existing_daily.items()
                    if item_platform == platform
                    and week_start <= day <= date_key
                )

            recent_texts_by_platform: Dict[str, list[str]] = {}
            for row in conn.execute(
                """SELECT platform, text FROM amplification_posts
                   WHERE created_at >= ? AND status != 'cancelled'""",
                ((now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"),),
            ).fetchall():
                recent_texts_by_platform.setdefault(
                    str(row["platform"] or "").lower(), []
                ).append(str(row["text"] or ""))
            last_format_by_platform: Dict[str, str] = {}
            for row in conn.execute(
                """SELECT platform, format FROM amplification_posts
                   WHERE status != 'cancelled' AND COALESCE(format, '') != ''
                   ORDER BY COALESCE(scheduled_for, created_at) DESC, id DESC"""
            ).fetchall():
                platform_key = str(row["platform"] or "").lower()
                if platform_key not in last_format_by_platform:
                    last_format_by_platform[platform_key] = str(row["format"] or "").lower()
            performance = self.format_platform_performance(conn=conn)
            platform_weights = performance.get("platform_weights") or {}
            global_format_weights = performance.get("global_format_weights") or {}
            platform_format_weights = performance.get("platform_format_weights") or {}

            wordpress_recent: Dict[int, datetime] = {}
            for row in conn.execute(
                """SELECT episode_id, MAX(sent_at) AS last_sent FROM amplification_posts
                   WHERE platform = 'wordpress' AND status = 'sent' AND sent_at >= ?
                   GROUP BY episode_id""",
                ((now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"),),
            ).fetchall():
                try:
                    parsed = datetime.fromisoformat(
                        str(row["last_sent"] or "").replace("Z", "+00:00")
                    )
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    wordpress_recent[int(row["episode_id"])] = parsed.astimezone(timezone.utc)
                except (TypeError, ValueError):
                    continue

            candidates = [
                item for item in opportunities
                if int(item.get("score") or 0) >= int(min_score)
            ]
            existing: Dict[int, Dict[str, list[str]]] = {}
            existing_arms: Dict[int, Dict[str, str]] = {}
            for item in candidates:
                episode_id = int(item.get("episode_id") or 0)
                if not episode_id or episode_id in existing:
                    continue
                campaign = f"amplify_episode_{episode_id}"
                rows = conn.execute(
                    """SELECT platform, created_at, copy_arm, art_arm, timing_arm, cta_arm, experiment_arm
                       FROM amplification_posts
                       WHERE episode_id = ? AND campaign = ? AND status != 'cancelled'""",
                    (episode_id, campaign),
                ).fetchall()
                by_platform: Dict[str, list[str]] = {}
                arms: Dict[str, str] = {}
                for row in rows:
                    by_platform.setdefault(str(row["platform"]).lower(), []).append(
                        str(row["created_at"] or "")
                    )
                    if not arms and (
                        row["copy_arm"] or row["art_arm"] or row["timing_arm"]
                        or row["cta_arm"] or row["experiment_arm"]
                    ):
                        arms = {
                            "copy_arm": str(row["copy_arm"] or ""),
                            "art_arm": str(row["art_arm"] or ""),
                            "timing_arm": str(row["timing_arm"] or ""),
                            "cta_arm": str(row["cta_arm"] or ""),
                            "experiment_arm": str(row["experiment_arm"] or ""),
                        }
                existing[episode_id] = by_platform
                if arms:
                    existing_arms[episode_id] = arms

            timing_enabled = (
                self._timing_experiment_enabled() if timing_experiment is None
                else bool(timing_experiment)
            )

            def priority(item: dict[str, Any]) -> tuple:
                episode_id = int(item.get("episode_id") or 0)
                score = int(item.get("score") or 0)
                by_platform = existing.get(episode_id, {})
                if episode_id in started_today:
                    return (0, "", -score)
                if not by_platform:
                    return (1, "", -score)
                latest = max((max(values) for values in by_platform.values()), default="")
                return (2, latest, -score)

            for item in sorted(candidates, key=priority):
                if remaining_packs <= 0:
                    break
                episode_id = int(item.get("episode_id") or 0)
                if not episode_id:
                    continue
                campaign = f"amplify_episode_{episode_id}"
                by_platform = existing.get(episode_id, {})
                arms = existing_arms.get(episode_id)
                if not arms:
                    arms = self.assign_experiment_arms(
                        episode_id, today, timing_experiment=timing_enabled, conn=conn
                    )
                if not arms.get("cta_arm"):
                    arms["cta_arm"] = self._choose_arm(
                        "cta_arm", EXPERIMENT_CTA_ARMS, episode_id, today
                    )
                cta_arm = arms.get("cta_arm") or "listen_only"
                variants = item.get("cta_variants") or {}
                variant_texts = variants.get(cta_arm) if isinstance(variants.get(cta_arm), dict) else {}
                text_by_platform = item.get("drafts") or {}
                links = item.get("tracked_links") or {}
                raw_format_variants = item.get("format_variants") or {}
                if isinstance(raw_format_variants.get(cta_arm), dict):
                    format_variants = raw_format_variants.get(cta_arm) or {}
                else:
                    format_variants = raw_format_variants
                capacity = min(
                    max(0, max_daily_posts - day_total(today)),
                    len(future_slots),
                )
                if capacity <= 0:
                    break
                planned: list[dict[str, Any]] = []
                used_platforms: set[str] = set()
                category_shift = (today_date.toordinal() + episode_id) % len(EDITORIAL_CATEGORY_ORDER)
                category_order = (
                    list(EDITORIAL_CATEGORY_ORDER[category_shift:])
                    + list(EDITORIAL_CATEGORY_ORDER[:category_shift])
                )
                for attempt in range(len(category_order) * 2):
                    if len(planned) >= capacity:
                        break
                    category = category_order[attempt % len(category_order)]
                    group = EDITORIAL_PLATFORM_GROUPS.get(category, ())
                    rotated = self._editorial_rotate(
                        group,
                        today_date.toordinal() * 3 + episode_id + attempt * 5,
                    )
                    candidates_for_category: list[tuple[tuple[float, int], dict[str, Any]]] = []
                    for rotation_index, platform in enumerate(rotated):
                        if platform not in allowed or platform in used_platforms:
                            continue
                        formats = PLATFORM_CONTENT_FORMATS.get(platform, ())
                        content_format = (
                            next((name for name in ("gallery", "article") if name in formats), "")
                            if category == "long_form"
                            else (category if category in formats else "")
                        )
                        if not content_format:
                            continue
                        if (
                            len(formats) > 1
                            and last_format_by_platform.get(platform) == content_format
                        ):
                            continue
                        history = by_platform.get(platform, [])
                        if history and max(history) > cutoff:
                            continue
                        planned_platform = sum(1 for row in planned if row["platform"] == platform)
                        if day_platform(today, platform) + planned_platform >= platform_daily_cap:
                            continue
                        weekly_cap = int(
                            weekly_caps.get(
                                platform,
                                EDITORIAL_PLATFORM_WEEKLY_CAPS.get(platform, 3),
                            )
                        )
                        if week_platform(today, platform) + planned_platform >= weekly_cap:
                            continue
                        if content_format in TEXT_CONTENT_FORMATS:
                            text = _text((format_variants.get(content_format) or {}).get(platform))
                            tracked_link = (
                                "" if content_format == "text_starter"
                                else _with_cta_arm(_text(links.get(platform)), cta_arm)
                            )
                        else:
                            text = clean_post_text(
                                variant_texts.get(platform) or text_by_platform.get(platform)
                            )
                            tracked_link = _with_cta_arm(_text(links.get(platform)), cta_arm)
                        if not text:
                            continue
                        if content_format == "text_starter" and re.search(r"https?://", text):
                            continue
                        if content_format == "text_cta" and not re.search(r"https?://", text):
                            continue
                        preflight = preflight_post(
                            text=text,
                            link=tracked_link,
                            platform=platform,
                            recent_texts=recent_texts_by_platform.get(platform, []),
                        )
                        if not preflight["passed"]:
                            skipped += 1
                            continue
                        key = (
                            f"amplify:{episode_id}:{platform}:{campaign}"
                            if not history
                            else f"amplify:{episode_id}:{platform}:{campaign}:cycle:{today}"
                        )
                        weight = (
                            float(platform_weights.get(platform, 1.0))
                            * float(global_format_weights.get(content_format, 1.0))
                            * float(
                                (platform_format_weights.get(platform) or {}).get(
                                    content_format, 1.0
                                )
                            )
                        )
                        candidates_for_category.append((
                            (-round(weight, 4), rotation_index),
                            {
                                "platform": platform,
                                "format": content_format,
                                "text": text,
                                "tracked_link": tracked_link,
                                "idempotency_key": key,
                                "performance_weight": round(weight, 3),
                            },
                        ))
                    if candidates_for_category:
                        candidates_for_category.sort(key=lambda item: item[0])
                        chosen = candidates_for_category[0][1]
                        planned.append(chosen)
                        used_platforms.add(chosen["platform"])
                if not planned:
                    skipped += 1
                    continue

                if any(row["platform"] == "wordpress" for row in planned):
                    planned.sort(key=lambda row: 0 if row["platform"] == "wordpress" else 1)
                    first = future_slots[0]
                    after_wp = [
                        moment for moment in future_slots
                        if moment >= first + timedelta(hours=6)
                    ]
                    if len(after_wp) < len(planned) - 1:
                        planned = planned[: 1 + len(after_wp)]
                    times = [first] + after_wp[: len(planned) - 1]
                else:
                    times = future_slots[: len(planned)]
                    if len(times) < len(planned):
                        planned = planned[: len(times)]
                if episode_id in wordpress_recent:
                    earliest = wordpress_recent[episode_id] + timedelta(hours=6)
                    times = [max(moment, earliest) for moment in times]
                if not planned or not times:
                    continue

                created_here = 0
                for slot, moment in zip(planned, times):
                    platform = slot["platform"]
                    idempotency_key = slot["idempotency_key"]
                    conn.execute(
                        """UPDATE amplification_posts
                           SET idempotency_key = idempotency_key || ':cancelled:' || id
                           WHERE idempotency_key = ? AND status = 'cancelled'""",
                        (idempotency_key,),
                    )
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO amplification_posts
                           (episode_id, platform, campaign, text, tracked_link, idempotency_key,
                            status, scheduled_for, copy_arm, art_arm, timing_arm, cta_arm,
                            experiment_arm, format)
                           VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            episode_id, platform, campaign, slot["text"], slot["tracked_link"],
                            idempotency_key, moment.strftime("%Y-%m-%d %H:%M:%S"),
                            arms.get("copy_arm") or "", arms.get("art_arm") or "",
                            arms.get("timing_arm") or "", arms.get("cta_arm") or "",
                            arms.get("experiment_arm") or "", slot["format"],
                        ),
                    )
                    if cursor.rowcount:
                        created_here += 1
                        queued += 1
                        post_id = int(cursor.lastrowid or 0)
                        for lever, arm in (
                            ("copy_arm", arms.get("copy_arm") or ""),
                            ("art_arm", arms.get("art_arm") or ""),
                            ("cta_arm", arms.get("cta_arm") or ""),
                        ):
                            if arm:
                                exposures.append(
                                    (f"social:{lever}", episode_id, arm, post_id, platform)
                                )
                    else:
                        skipped += 1
                if created_here:
                    existing[episode_id] = by_platform
                    started_today.add(episode_id)
                    remaining_packs = max(0, remaining_packs - 1)
            conn.commit()
        registry = ExperimentRegistry(self.db_path)
        for experiment_key, episode_id, arm, post_id, platform in exposures:
            registry.record_exposure(
                experiment_key, "episode", episode_id, arm,
                {"post_id": post_id, "platform": platform},
            )
        return {"queued": queued, "skipped": skipped}

    def queue_auto_publish(
        self,
        opportunities: list[dict[str, Any]],
        *,
        allowed_platforms: list[str],
        min_score: int = 85,
        daily_limit: int = 2,
        pack_mode: bool = True,
        cooldown_days: int = 30,
        timing_experiment: Optional[bool] = None,
    ) -> Dict[str, int]:
        """Queue high-confidence drafts for the publishing worker, idempotently.

        In pack mode (default) ``daily_limit`` counts episode campaigns per day:
        each selected episode is queued to every allowed platform at once so a
        daily pack reaches all channels. Already-covered platforms are skipped,
        an episode started earlier today is completed even when the pack budget
        is used up, and an episode becomes eligible again after ``cooldown_days``.
        """
        allowed = [
            platform for platform in allowed_platforms
            if platform in {
                "linkedin", "x", "instagram", "facebook", "threads", "bluesky",
                "tiktok", "newsletter", "pinterest", "tumblr", "youtube", "wordpress",
                "mastodon", "reddit", "medium", "substack", "flipboard", "telegram",
                "discord",
            }
        ]
        if not allowed:
            return {"queued": 0, "skipped": 0}
        editorial_enabled = os.environ.get(EDITORIAL_MODE_ENV, "true").strip().lower() not in {
            "0", "false", "no", "off", "disabled",
        }
        if (
            pack_mode and editorial_enabled
            and any(
                isinstance(item.get("format_variants"), dict) and item.get("format_variants")
                for item in opportunities
            )
        ):
            return self._queue_editorial_auto_publish(
                opportunities,
                allowed_platforms=allowed,
                min_score=min_score,
                daily_limit=daily_limit,
                cooldown_days=cooldown_days,
                timing_experiment=timing_experiment,
            )
        if not pack_mode:
            return self._queue_auto_publish_legacy(
                opportunities, allowed_platforms=allowed, min_score=min_score, daily_limit=daily_limit
            )
        now = datetime.now(timezone.utc)
        today = now.date().isoformat()
        cutoff = (now - timedelta(days=max(1, int(cooldown_days)))).strftime("%Y-%m-%d %H:%M:%S")
        queued = 0
        skipped = 0
        exposures: list[tuple[str, int, str, int, str]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            started_today = {
                int(row[0]) for row in conn.execute(
                    """SELECT DISTINCT episode_id FROM amplification_posts
                       WHERE DATE(created_at) = DATE('now')
                         AND status != 'cancelled'
                         AND campaign LIKE 'amplify_episode_%'"""
                ).fetchall()
            }
            remaining_packs = max(0, int(daily_limit) - len(started_today))
            recent_texts_by_platform: Dict[str, list[str]] = {}
            for recent_row in conn.execute(
                """SELECT platform, text FROM amplification_posts
                   WHERE created_at >= datetime('now', '-30 days') AND status != 'cancelled'"""
            ).fetchall():
                recent_texts_by_platform.setdefault(str(recent_row[0] or "").lower(), []).append(str(recent_row[1] or ""))
            # If WordPress/Jetpack has just promoted the same episode, give it a
            # clear head start before other networks publish the same campaign.
            wordpress_recent: Dict[int, datetime] = {}
            for episode_row in conn.execute(
                """SELECT episode_id, MAX(sent_at) AS last_sent FROM amplification_posts
                   WHERE platform = 'wordpress' AND status = 'sent'
                     AND sent_at >= datetime('now', '-2 days') GROUP BY episode_id"""
            ).fetchall():
                try:
                    parsed_wp = datetime.fromisoformat(str(episode_row[1] or "").replace("Z", "+00:00"))
                    if parsed_wp.tzinfo is None:
                        parsed_wp = parsed_wp.replace(tzinfo=timezone.utc)
                    wordpress_recent[int(episode_row[0])] = parsed_wp.astimezone(timezone.utc)
                except (TypeError, ValueError):
                    continue
            candidates = [
                item for item in opportunities
                if int(item.get("score") or 0) >= int(min_score)
            ]
            existing: Dict[int, Dict[str, list[str]]] = {}
            existing_arms: Dict[int, Dict[str, str]] = {}
            for item in candidates:
                episode_id = int(item.get("episode_id") or 0)
                if not episode_id or episode_id in existing:
                    continue
                campaign = f"amplify_episode_{episode_id}"
                rows = conn.execute(
                    """SELECT platform, created_at, copy_arm, art_arm, timing_arm, cta_arm, experiment_arm
                       FROM amplification_posts
                       WHERE episode_id = ? AND campaign = ? AND status != 'cancelled'""",
                    (episode_id, campaign),
                ).fetchall()
                by_platform: Dict[str, list[str]] = {}
                arms: Dict[str, str] = {}
                for row in rows:
                    by_platform.setdefault(str(row["platform"]), []).append(str(row["created_at"] or ""))
                    if not arms and (row["copy_arm"] or row["art_arm"] or row["timing_arm"] or row["cta_arm"]):
                        arms = {
                            "copy_arm": str(row["copy_arm"] or ""),
                            "art_arm": str(row["art_arm"] or ""),
                            "timing_arm": str(row["timing_arm"] or ""),
                            "cta_arm": str(row["cta_arm"] or ""),
                            "experiment_arm": str(row["experiment_arm"] or ""),
                        }
                existing[episode_id] = by_platform
                if arms:
                    existing_arms[episode_id] = arms
            timing_enabled = (
                self._timing_experiment_enabled() if timing_experiment is None
                else bool(timing_experiment)
            )

            def priority(item: dict[str, Any]) -> tuple:
                episode_id = int(item.get("episode_id") or 0)
                score = int(item.get("score") or 0)
                by_platform = existing.get(episode_id, {})
                if episode_id in started_today:
                    return (0, "", -score)
                if not by_platform:
                    return (1, "", -score)
                latest = max((max(values) for values in by_platform.values()), default="")
                return (2, latest, -score)

            for item in sorted(candidates, key=priority):
                episode_id = int(item.get("episode_id") or 0)
                if not episode_id:
                    continue
                campaign = f"amplify_episode_{episode_id}"
                by_platform = existing.get(episode_id, {})
                arms = existing_arms.get(episode_id)
                if not arms:
                    arms = self.assign_experiment_arms(
                        episode_id, today, timing_experiment=timing_enabled, conn=conn
                    )
                if not arms.get("cta_arm"):
                    arms["cta_arm"] = self._choose_arm(
                        "cta_arm", EXPERIMENT_CTA_ARMS, episode_id, today
                    )
                cta_arm = arms.get("cta_arm") or "listen_only"
                variants = item.get("cta_variants") or {}
                variant_texts = variants.get(cta_arm) if isinstance(variants.get(cta_arm), dict) else {}
                text_by_platform = item.get("drafts") or {}
                links = item.get("tracked_links") or {}
                pending: list[tuple[str, str, str, str]] = []
                for platform in allowed:
                    text = clean_post_text(variant_texts.get(platform) or text_by_platform.get(platform))
                    if not text:
                        skipped += 1
                        continue
                    history = by_platform.get(platform, [])
                    if not history:
                        key = f"amplify:{episode_id}:{platform}:{campaign}"
                    elif max(history) <= cutoff:
                        key = f"amplify:{episode_id}:{platform}:{campaign}:cycle:{today}"
                    else:
                        continue
                    tracked_link = _with_cta_arm(_text(links.get(platform)), cta_arm)
                    preflight = preflight_post(
                        text=text,
                        link=tracked_link,
                        platform=platform,
                        recent_texts=recent_texts_by_platform.get(platform, []),
                    )
                    if not preflight["passed"]:
                        skipped += 1
                        continue
                    pending.append((platform, text, tracked_link, key))
                if not pending:
                    continue
                is_new_pack = episode_id not in started_today
                if is_new_pack and remaining_packs <= 0:
                    skipped += len(pending)
                    continue
                scheduled_for: Optional[str] = None
                if timing_enabled:
                    # Arms are real audience-local windows, not server-UTC clock hours.
                    zone = audience_timezone(conn)
                    local_now = now.astimezone(zone)
                    arm_hour = 9 if arms.get("timing_arm") == "morning" else 18
                    local_candidate = local_now.replace(hour=arm_hour, minute=0, second=0, microsecond=0)
                    if local_candidate <= local_now:
                        local_candidate += timedelta(days=1)
                    moment = local_candidate.astimezone(timezone.utc)
                    scheduled_for = moment.strftime("%Y-%m-%d %H:%M:%S")
                if platform != "wordpress" and episode_id in wordpress_recent:
                    earliest_after_wp = wordpress_recent[episode_id] + timedelta(hours=6)
                    if earliest_after_wp > now:
                        earliest_text = earliest_after_wp.strftime("%Y-%m-%d %H:%M:%S")
                        if not scheduled_for or scheduled_for < earliest_text:
                            scheduled_for = earliest_text
                created_here = 0
                for platform, text, tracked_link, idempotency_key in pending:
                    conn.execute(
                        """UPDATE amplification_posts
                           SET idempotency_key = idempotency_key || ':cancelled:' || id
                           WHERE idempotency_key = ? AND status = 'cancelled'""",
                        (idempotency_key,),
                    )
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO amplification_posts
                           (episode_id, platform, campaign, text, tracked_link, idempotency_key,
                            status, scheduled_for, copy_arm, art_arm, timing_arm, cta_arm, experiment_arm)
                           VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)""",
                        (
                            episode_id, platform, campaign, text, tracked_link, idempotency_key,
                            scheduled_for, arms.get("copy_arm") or "",
                            arms.get("art_arm") or "", arms.get("timing_arm") or "",
                            arms.get("cta_arm") or "",
                            arms.get("experiment_arm") or "",
                        ),
                    )
                    if cursor.rowcount:
                        created_here += 1
                        queued += 1
                        post_id = int(cursor.lastrowid or 0)
                        for lever, arm in (
                            ("copy_arm", arms.get("copy_arm") or ""),
                            ("art_arm", arms.get("art_arm") or ""),
                            ("timing_arm", arms.get("timing_arm") or ""),
                            ("cta_arm", arms.get("cta_arm") or ""),
                        ):
                            if arm:
                                exposures.append((f"social:{lever}", episode_id, arm, post_id, platform))
                    else:
                        skipped += 1
                if created_here and is_new_pack:
                    started_today.add(episode_id)
                    remaining_packs = max(0, remaining_packs - 1)
            conn.commit()
        registry = ExperimentRegistry(self.db_path)
        for experiment_key, episode_id, arm, post_id, platform in exposures:
            registry.record_exposure(
                experiment_key, "episode", episode_id, arm,
                {"post_id": post_id, "platform": platform},
            )
        return {"queued": queued, "skipped": skipped}

    def _queue_auto_publish_legacy(
        self,
        opportunities: list[dict[str, Any]],
        *,
        allowed_platforms: list[str],
        min_score: int,
        daily_limit: int,
    ) -> Dict[str, int]:
        """Original per-platform daily cap, kept for explicit opt-out."""
        with connect_database(self.db_path) as conn:
            used_today = int(conn.execute(
                "SELECT COUNT(*) FROM amplification_posts WHERE DATE(created_at) = DATE('now')"
            ).fetchone()[0])
            remaining = max(0, int(daily_limit) - used_today)
            queued = 0
            skipped = 0
            for item in sorted(opportunities, key=lambda value: -int(value.get("score") or 0)):
                if remaining <= 0:
                    break
                if int(item.get("score") or 0) < int(min_score):
                    continue
                episode_id = int(item.get("episode_id") or 0)
                campaign = f"amplify_episode_{episode_id}"
                for platform in allowed_platforms:
                    if remaining <= 0:
                        break
                    text = clean_post_text((item.get("drafts") or {}).get(platform))
                    if not text:
                        skipped += 1
                        continue
                    tracked_link = _text((item.get("tracked_links") or {}).get(platform))
                    idempotency_key = f"amplify:{episode_id}:{platform}:{campaign}"
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO amplification_posts
                           (episode_id, platform, campaign, text, tracked_link, idempotency_key, status)
                           VALUES (?, ?, ?, ?, ?, ?, 'queued')""",
                        (episode_id, platform, campaign, text, tracked_link, idempotency_key),
                    )
                    if cursor.rowcount:
                        queued += 1
                        remaining -= 1
                    else:
                        skipped += 1
            conn.commit()
        return {"queued": queued, "skipped": skipped}

    def claim_due_posts(self, *, limit: int = 5) -> list[Dict[str, Any]]:
        """Atomically claim queued posts for the publishing worker."""
        # Never publish an overdue backlog in one burst; stale slots are moved
        # to fresh estimated slots before due posts are claimed.
        self.reschedule_missed_posts()
        claimed: list[Dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT * FROM amplification_posts
                   WHERE status = 'queued'
                     AND COALESCE(provider_status, '') != 'STEP_UP'
                     AND (next_attempt_at IS NULL OR datetime(next_attempt_at) <= CURRENT_TIMESTAMP)
                     AND (scheduled_for IS NULL OR datetime(scheduled_for) <= CURRENT_TIMESTAMP)
                   ORDER BY id LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
            for row in rows:
                cursor = conn.execute(
                    """UPDATE amplification_posts
                       SET status = 'sending', next_attempt_at = datetime('now', '+15 minutes')
                       WHERE id = ? AND status = 'queued'""",
                    (int(row["id"]),),
                )
                if cursor.rowcount:
                    claimed.append(dict(row))
            conn.commit()
        return claimed

    def recover_stale_sending_posts(self, *, limit: int = 50) -> int:
        """Requeue posts whose worker lease expired without a confirmed outcome."""
        recovered = 0
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT id, attempts FROM amplification_posts
                   WHERE status = 'sending'
                     AND (next_attempt_at IS NULL OR datetime(next_attempt_at) <= CURRENT_TIMESTAMP)
                   ORDER BY id LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
            for row in rows:
                attempts = int(row["attempts"] or 0) + 1
                if attempts >= MAX_PUBLISH_ATTEMPTS:
                    conn.execute(
                        """UPDATE amplification_posts
                           SET status = 'failed', attempts = ?, next_attempt_at = NULL,
                               provider_status = 'INTERRUPTED',
                               last_error = 'Publishing was interrupted before the provider confirmed the result. Check the channel, then retry this post.'
                           WHERE id = ? AND status = 'sending'""",
                        (attempts, int(row["id"])),
                    )
                else:
                    conn.execute(
                        """UPDATE amplification_posts
                           SET status = 'queued', attempts = ?, next_attempt_at = CURRENT_TIMESTAMP,
                               provider_status = 'RETRYING',
                               last_error = 'Publishing was interrupted; retrying safely.'
                           WHERE id = ? AND status = 'sending'""",
                        (attempts, int(row["id"])),
                    )
                recovered += 1
            conn.commit()
        return recovered

    def record_external_post(
        self,
        *,
        episode_id: int,
        platform: str,
        text: str,
        idempotency_key: str,
        provider: str,
        provider_status: str,
        provider_post_id: str = "",
        provider_permalink: str = "",
    ) -> int:
        """Persist a human-approved post so engagement can be tracked later."""
        with connect_database(self.db_path) as conn:
            # A manual approval supersedes any still-pending automatic pack row
            # for the same episode/platform, preventing a second later delivery.
            conn.execute(
                """UPDATE amplification_posts
                   SET status = 'cancelled', last_error = 'Superseded by a manual publish.'
                   WHERE episode_id = ? AND platform = ?
                     AND status IN ('queued', 'sending', 'scheduled')""",
                (int(episode_id), str(platform)),
            )
            conn.execute(
                """INSERT OR IGNORE INTO amplification_posts
                   (episode_id, platform, campaign, text, tracked_link, idempotency_key,
                    status, attempts, sent_at, provider, provider_status,
                    provider_post_id, provider_permalink)
                   VALUES (?, ?, ?, ?, '', ?, 'sent', 0, CURRENT_TIMESTAMP, ?, ?, ?, ?)""",
                (
                    int(episode_id),
                    str(platform),
                    f"amplify_episode_{int(episode_id)}",
                    _text(text),
                    _text(idempotency_key)[:200],
                    _text(provider)[:80],
                    _text(provider_status)[:40],
                    _text(provider_post_id)[:200],
                    _text(provider_permalink)[:1000],
                ),
            )
            row = conn.execute(
                "SELECT id FROM amplification_posts WHERE idempotency_key = ?",
                (_text(idempotency_key)[:200],),
            ).fetchone()
            conn.commit()
            return int(row[0]) if row else 0

    def record_post_deliveries(self, post_id: int, deliveries: list[Dict[str, Any]]) -> None:
        """Persist per-account delivery outcomes for a multi-account post."""
        if not deliveries:
            return
        with connect_database(self.db_path) as conn:
            for item in deliveries:
                account_id = item.get("account_id")
                conn.execute(
                    """INSERT INTO amplification_post_deliveries
                       (post_id, account_id, platform, account_label, provider,
                        provider_post_id, provider_permalink, status, error, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                       ON CONFLICT(post_id, account_id) DO UPDATE SET
                         platform=excluded.platform,
                         account_label=excluded.account_label,
                         provider=excluded.provider,
                         provider_post_id=excluded.provider_post_id,
                         provider_permalink=excluded.provider_permalink,
                         status=excluded.status,
                         error=excluded.error,
                         updated_at=CURRENT_TIMESTAMP""",
                    (
                        int(post_id),
                        int(account_id) if account_id is not None else None,
                        _text(item.get("platform"))[:40],
                        _text(item.get("account_label"))[:120],
                        _text(item.get("provider"))[:80],
                        _text(item.get("provider_post_id"))[:200],
                        _text(item.get("provider_permalink"))[:1000],
                        _text(item.get("status"))[:20] or "posted",
                        _text(item.get("error"))[:500],
                    ),
                )
            conn.commit()

    def list_post_deliveries(self, post_id: int) -> list[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                "SELECT * FROM amplification_post_deliveries WHERE post_id = ? ORDER BY id",
                (int(post_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    def due_failed_deliveries(self, *, limit: int = 10) -> list[Dict[str, Any]]:
        """Return failed per-account deliveries that are due for a retry."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT d.*, p.episode_id, p.text AS post_text, p.campaign AS post_campaign,
                          p.copy_arm AS post_copy_arm, p.art_arm AS post_art_arm,
                          p.timing_arm AS post_timing_arm, p.cta_arm AS post_cta_arm
                   FROM amplification_post_deliveries d
                   JOIN amplification_posts p ON p.id = d.post_id
                   WHERE d.status = 'failed'
                     AND p.status = 'sent'
                     AND (d.next_attempt_at IS NULL
                          OR datetime(d.next_attempt_at) <= CURRENT_TIMESTAMP)
                   ORDER BY d.id LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def finish_post_delivery(
        self,
        delivery_id: int,
        *,
        status: str,
        error: str = "",
        attempts: int = 0,
        next_attempt_at: Optional[str] = None,
        provider_post_id: str = "",
        provider_permalink: str = "",
    ) -> None:
        def write() -> None:
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE amplification_post_deliveries
                       SET status = ?, error = ?, attempts = ?, next_attempt_at = ?,
                           provider_post_id = CASE WHEN ? != '' THEN ? ELSE provider_post_id END,
                           provider_permalink = CASE WHEN ? != '' THEN ? ELSE provider_permalink END,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (
                        _text(status)[:20] or "failed",
                        _text(error)[:500],
                        int(attempts),
                        next_attempt_at,
                        _text(provider_post_id)[:200],
                        _text(provider_post_id)[:200],
                        _text(provider_permalink)[:1000],
                        _text(provider_permalink)[:1000],
                        int(delivery_id),
                    ),
                )
                conn.commit()
        _retry_locked(write)

    def mark_post_sent(
        self,
        post_id: int,
        *,
        provider: str = "",
        provider_status: str = "",
        provider_post_id: str = "",
        provider_permalink: str = "",
    ) -> None:
        def write() -> None:
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE amplification_posts
                       SET status = 'sent', sent_at = CURRENT_TIMESTAMP, last_error = '',
                           next_attempt_at = NULL,
                           provider = ?, provider_status = ?, provider_post_id = ?, provider_permalink = ?
                       WHERE id = ?""",
                    (
                        _text(provider)[:80],
                        _text(provider_status)[:40],
                        _text(provider_post_id)[:200],
                        _text(provider_permalink)[:1000],
                        int(post_id),
                    ),
                )
                conn.commit()
        _retry_locked(write)

    def mark_post_failed(
        self,
        post_id: int,
        *,
        error: str,
        attempts: int,
        next_attempt_at: Optional[str],
        terminal: bool,
        provider_status: str = "",
    ) -> None:
        def write() -> None:
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE amplification_posts
                       SET status = ?, attempts = ?, last_error = ?, next_attempt_at = ?, provider_status = ?
                       WHERE id = ?""",
                    (
                        "failed" if terminal else "queued",
                        int(attempts),
                        _text(error)[:500],
                        next_attempt_at,
                        _text(provider_status)[:40],
                        int(post_id),
                    ),
                )
                conn.commit()
        _retry_locked(write)

    @staticmethod
    def is_step_up_error(error: Any) -> bool:
        message = " ".join(str(error or "").split()).casefold()
        return any(token in message for token in (
            "identity confirmation", "reauthentication_required", "reauthenticate",
            "authenticator check",
        ))

    def hold_post_for_step_up(self, post_id: int, *, error: str) -> None:
        """Park a post in the queue until a fresh provider identity check is completed."""
        def write() -> None:
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE amplification_posts
                       SET status = 'queued', last_error = ?, next_attempt_at = NULL,
                           provider_status = 'STEP_UP'
                       WHERE id = ? AND status = 'sending'""",
                    (_text(error)[:500], int(post_id)),
                )
                conn.commit()
        _retry_locked(write)

    def release_step_up_holds(self, platform: str) -> int:
        """Release step-up holds after confirmation without bursting missed slots."""
        platform_key = _text(platform).lower()

        def write() -> int:
            now = self._editorial_now().replace(microsecond=0)
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = [dict(row) for row in conn.execute(
                    """SELECT * FROM amplification_posts
                       WHERE platform = ? AND status = 'queued'
                         AND provider_status = 'STEP_UP'
                       ORDER BY COALESCE(scheduled_for, '') ASC, id ASC""",
                    (platform_key,),
                ).fetchall()]
                released = self._reschedule_queued_rows(
                    conn, rows, now=now, threshold=now + timedelta(minutes=10),
                    place_unscheduled=True,
                )
                conn.commit()
                return released
        return int(_retry_locked(write) or 0)

    def hold_post(self, post_id: int, *, error: str, retry_minutes: int = 60) -> None:
        """Return a claimed post to the queue while its publisher is disconnected."""
        next_attempt = (
            datetime.now(timezone.utc) + timedelta(minutes=max(1, int(retry_minutes)))
        ).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")

        def write() -> None:
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE amplification_posts
                       SET status = 'queued', last_error = ?, next_attempt_at = ?,
                           provider_status = 'HELD'
                       WHERE id = ? AND status = 'sending'""",
                    (_text(error)[:500], next_attempt, int(post_id)),
                )
                conn.commit()
        _retry_locked(write)

    def _reschedule_queued_rows(
        self,
        conn: sqlite3.Connection,
        rows: list[dict[str, Any]],
        *,
        now: datetime,
        threshold: datetime,
        place_unscheduled: bool = False,
    ) -> int:
        """Place held/missed amplification rows into open editorial slots."""
        if not rows:
            return 0
        candidate_ids = {int(row["id"]) for row in rows}
        scheduled_times: Dict[int, Optional[datetime]] = {}
        for row in rows:
            raw = _text(row.get("scheduled_for"))
            moment: Optional[datetime] = None
            if raw:
                try:
                    moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    if moment.tzinfo is None:
                        moment = moment.replace(tzinfo=timezone.utc)
                    moment = moment.astimezone(timezone.utc)
                except ValueError:
                    moment = None
            scheduled_times[int(row["id"])] = moment

        settings = self.autopublish_settings()
        max_daily_posts = int(
            settings.get("max_daily_posts") or EDITORIAL_DEFAULT_MAX_DAILY_POSTS
        )
        platform_daily_cap = int(
            settings.get("max_per_platform_per_day")
            or EDITORIAL_DEFAULT_PLATFORM_DAILY_CAP
        )
        weekly_caps = settings.get("weekly_caps") or {}
        daily_platform: Dict[tuple[str, str], int] = {}
        daily_total: Dict[str, int] = {}
        weekly_rows: list[tuple[str, str]] = []

        def add_day(item_platform: str, day_key: str) -> None:
            daily_platform[(item_platform, day_key)] = (
                daily_platform.get((item_platform, day_key), 0) + 1
            )
            daily_total[day_key] = daily_total.get(day_key, 0) + 1
            weekly_rows.append((item_platform, day_key))

        for row in conn.execute(
            """SELECT id, platform, scheduled_for, sent_at, created_at
               FROM amplification_posts
               WHERE status IN ('queued', 'sending', 'sent')"""
        ).fetchall():
            if int(row["id"]) in candidate_ids:
                continue
            stamp = _text(row["scheduled_for"]) or _text(row["sent_at"]) or _text(row["created_at"])
            day_key = stamp[:10]
            if not day_key:
                continue
            add_day(_text(row["platform"]).lower(), day_key)
        ordered = sorted(
            rows,
            key=lambda item: (
                scheduled_times[int(item["id"])] or datetime.min.replace(tzinfo=timezone.utc),
                int(item["id"]),
            ),
        )
        # Future holds/retries reserve their planned day while missed rows are
        # being placed, avoiding same-day collisions.
        for row in ordered:
            moment = scheduled_times[int(row["id"])]
            if moment is not None and moment > threshold:
                add_day(_text(row["platform"]).lower(), moment.date().isoformat())

        def week_count(platform_key: str, day_key: str) -> int:
            """Max same-platform posts in any 7-day window containing the day."""
            try:
                target = datetime.fromisoformat(day_key).date()
            except ValueError:
                return 0
            existing = []
            for item_platform, item_day in weekly_rows:
                if item_platform != platform_key:
                    continue
                try:
                    existing.append(datetime.fromisoformat(item_day).date())
                except ValueError:
                    continue
            if not existing:
                return 0
            lower = target - timedelta(days=6)
            starts = {target, lower}
            starts.update(day for day in existing if lower <= day <= target)
            highest = 0
            for start in starts:
                end = start + timedelta(days=6)
                if start <= target <= end:
                    highest = max(
                        highest,
                        sum(1 for day in existing if start <= day <= end),
                    )
            return highest

        released = 0
        for row in ordered:
            post_id = int(row["id"])
            platform_key = _text(row.get("platform")).lower()
            original = scheduled_times[post_id]
            keep_slot = original is not None and original > threshold
            if keep_slot or (original is None and not place_unscheduled):
                cursor = conn.execute(
                    """UPDATE amplification_posts
                       SET next_attempt_at = NULL, last_error = '',
                           provider_status = ''
                       WHERE id = ? AND status = 'queued'""",
                    (post_id,),
                )
                released += int(cursor.rowcount or 0)
                continue
            weekly_cap = int(
                weekly_caps.get(platform_key)
                or EDITORIAL_PLATFORM_WEEKLY_CAPS.get(platform_key, 3)
            )
            day_key = now.date()
            chosen: Optional[datetime] = None
            for _ in range(60):
                day_text = day_key.isoformat()
                if (
                    daily_total.get(day_text, 0) >= max_daily_posts
                    or daily_platform.get((platform_key, day_text), 0) >= platform_daily_cap
                    or week_count(platform_key, day_text) >= weekly_cap
                ):
                    day_key = day_key + timedelta(days=1)
                    continue
                for hour in EDITORIAL_UTC_SLOT_HOURS:
                    candidate = datetime(
                        day_key.year, day_key.month, day_key.day,
                        int(hour), 0, 0, tzinfo=timezone.utc,
                    )
                    if candidate <= threshold:
                        continue
                    if platform_key == "wordpress":
                        window_start = (candidate - timedelta(hours=6)).strftime(
                            "%Y-%m-%d %H:%M:%S"
                        )
                        window_end = (candidate + timedelta(hours=6)).strftime(
                            "%Y-%m-%d %H:%M:%S"
                        )
                        conflict = conn.execute(
                            """SELECT 1 FROM amplification_posts
                               WHERE id != ? AND platform = 'wordpress'
                                 AND episode_id = ? AND status IN ('queued', 'sending', 'sent')
                                 AND COALESCE(scheduled_for, sent_at) BETWEEN ? AND ?
                               LIMIT 1""",
                            (
                                post_id, int(row["episode_id"]),
                                window_start, window_end,
                            ),
                        ).fetchone()
                        if conflict:
                            continue
                    chosen = candidate
                    break
                if chosen is not None:
                    break
                day_key = day_key + timedelta(days=1)
            if chosen is None:
                continue
            cursor = conn.execute(
                """UPDATE amplification_posts
                   SET scheduled_for = ?, attempts = 0, next_attempt_at = NULL,
                       last_error = '', provider_status = ''
                   WHERE id = ? AND status = 'queued'""",
                (chosen.strftime("%Y-%m-%d %H:%M:%S"), post_id),
            )
            if not cursor.rowcount:
                continue
            add_day(platform_key, chosen.date().isoformat())
            released += 1
        return released

    def release_holds(self, platform: str) -> int:
        """Release held posts when access returns, rescheduling missed slots.

        A hold whose planned time is still ahead keeps its slot. A hold whose
        slot has passed is moved to the next open editorial slot that respects
        daily platform caps and weekly cadence, instead of publishing late in
        a burst. Rows without a scheduled time release immediately as before.
        """
        platform_key = _text(platform).lower()

        def write() -> int:
            now = self._editorial_now().replace(microsecond=0)
            threshold = now + timedelta(minutes=10)
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = [dict(row) for row in conn.execute(
                    """SELECT * FROM amplification_posts
                       WHERE platform = ? AND status = 'queued'
                         AND COALESCE(provider_status, '') != 'STEP_UP'
                         AND (provider_status = 'HELD' OR last_error LIKE 'Holding %')
                       ORDER BY COALESCE(scheduled_for, '') ASC, id ASC""",
                    (platform_key,),
                ).fetchall()]
                released = self._reschedule_queued_rows(
                    conn, rows, now=now, threshold=threshold,
                )
                conn.commit()
                return released
        return int(_retry_locked(write) or 0)

    def reschedule_missed_posts(
        self,
        *,
        grace_minutes: int = 10,
        limit: int = 500,
    ) -> int:
        """Move overdue queued amplification posts to fresh editorial slots."""
        def write() -> int:
            now = self._editorial_now().replace(microsecond=0)
            cutoff = (now - timedelta(minutes=max(1, int(grace_minutes)))).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = [dict(row) for row in conn.execute(
                    """SELECT * FROM amplification_posts
                       WHERE status = 'queued'
                         AND scheduled_for IS NOT NULL
                         AND datetime(scheduled_for) <= datetime(?)
                         AND COALESCE(provider_status, '') NOT IN ('STEP_UP', 'HELD')
                         AND COALESCE(last_error, '') NOT LIKE 'Holding %'
                       ORDER BY scheduled_for ASC, id ASC
                       LIMIT ?""",
                    (cutoff, max(1, int(limit))),
                ).fetchall()]
                released = self._reschedule_queued_rows(
                    conn, rows, now=now, threshold=now + timedelta(minutes=10),
                )
                conn.commit()
                return released
        return int(_retry_locked(write) or 0)

    def refresh_public_links(self, public_base_url: str = "") -> int:
        """Point queued amplification captions at the configured public origin."""
        base = _text(public_base_url)
        if not base.startswith("https://"):
            return 0
        legacy = "guest-processing-production.up.railway.app"

        def write() -> int:
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """SELECT id, text FROM amplification_posts
                       WHERE status IN ('queued', 'failed') AND text LIKE ?""",
                    (f"%{legacy}%",),
                ).fetchall()
                changed = 0
                for row in rows:
                    updated = refresh_public_links(row["text"], base)
                    if updated == row["text"]:
                        continue
                    cursor = conn.execute(
                        """UPDATE amplification_posts SET text=?
                           WHERE id=? AND status IN ('queued', 'failed')""",
                        (updated, int(row["id"])),
                    )
                    changed += int(cursor.rowcount or 0)
                conn.commit()
            return changed

        return int(_retry_locked(write) or 0)

    def recent_posts_for_reconciliation(self, *, limit: int = 10) -> list[Dict[str, Any]]:
        """Return accepted posts whose provider outcome still needs confirmation."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            return [dict(row) for row in conn.execute(
                """SELECT * FROM amplification_posts
                   WHERE status = 'sent'
                     AND (provider_status = '' OR provider_status NOT IN ('POSTED', 'ERROR'))
                   ORDER BY id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()]

    def update_post_provider(
        self,
        post_id: int,
        *,
        provider_status: str,
        provider_post_id: str = "",
        provider_permalink: str = "",
        error: str = "",
    ) -> None:
        """Reconcile a locally accepted post with the provider's final outcome."""
        status = _text(provider_status).upper()

        def write() -> None:
            with connect_database(self.db_path) as conn:
                conn.row_factory = __import__("sqlite3").Row
                if status == "ERROR":
                    row = conn.execute(
                        "SELECT attempts FROM amplification_posts WHERE id = ?",
                        (int(post_id),),
                    ).fetchone()
                    attempts = int((row["attempts"] if row else 0) or 0) + 1
                    kind = classify_publish_error(error, provider_status="ERROR")
                    retry = (
                        is_retryable_failure(kind)
                        and attempts < max_attempts_for_failure(kind)
                    )
                    if retry:
                        conn.execute(
                            """UPDATE amplification_posts
                               SET status = 'queued', attempts = ?, provider_status = 'RETRYING',
                                   last_error = ?, next_attempt_at = ?, provider_permalink = ''
                               WHERE id = ?""",
                            (
                                attempts,
                                _text(error)[:500],
                                next_retry_at(attempts),
                                int(post_id),
                            ),
                        )
                    else:
                        conn.execute(
                            """UPDATE amplification_posts
                               SET status = 'failed', attempts = ?, provider_status = 'ERROR',
                                   last_error = ?, next_attempt_at = NULL, provider_permalink = ''
                               WHERE id = ?""",
                            (attempts, _text(error)[:500], int(post_id)),
                        )
                elif status == "POSTED":
                    conn.execute(
                        """UPDATE amplification_posts
                           SET status = 'sent', provider_status = 'POSTED', provider_post_id = ?,
                               provider_permalink = ?, last_error = '', next_attempt_at = NULL
                           WHERE id = ?""",
                        (_text(provider_post_id)[:200], _text(provider_permalink)[:1000], int(post_id)),
                    )
                else:
                    conn.execute(
                        "UPDATE amplification_posts SET provider_status = ? WHERE id = ?",
                        (status[:40], int(post_id)),
                    )
                conn.commit()
        _retry_locked(write)

    def list_failed_posts(self, *, limit: int = 100) -> list[Dict[str, Any]]:
        """Return failed posts with their failure kind and retry guidance."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                """SELECT id, episode_id, platform, campaign, status, attempts,
                          last_error, created_at, sent_at, provider, provider_status,
                          provider_post_id, provider_permalink
                   FROM amplification_posts
                   WHERE status = 'failed'
                   ORDER BY id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()]
        for row in rows:
            kind = classify_publish_error(
                row.get("last_error"), provider_status=str(row.get("provider_status") or "")
            )
            row["failure_kind"] = kind
            row["retryable"] = is_retryable_failure(kind)
        return rows

    def list_blocked_posts(self, *, limit: int = 100) -> list[Dict[str, Any]]:
        """Return queued posts held on external access or identity step-up."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                """SELECT id, episode_id, platform, campaign, status, attempts,
                          last_error, created_at, sent_at, provider, provider_status,
                          provider_post_id, provider_permalink
                   FROM amplification_posts
                   WHERE status = 'queued'
                     AND (provider_status IN ('HELD', 'STEP_UP')
                          OR last_error LIKE 'Holding %')
                   ORDER BY id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()]
        for row in rows:
            status_value = str(row.get("provider_status") or "").upper()
            platform = str(row.get("platform") or "").lower()
            if status_value == "STEP_UP":
                blocker = "identity_step_up"
                if platform == "substack":
                    guidance = (
                        "Substack requires a fresh sign-in before publishing: sign out and sign back in "
                        "to Substack, complete any email code or authenticator check, then click Reconnect "
                        "on Substack in Social Studio with the new session cookie. Missed issues will "
                        "reschedule automatically to the next open slot."
                    )
                else:
                    guidance = (
                        f"Sign out and sign back in to {platform.title()}, complete any identity or "
                        "authenticator check, then reconnect the account in Social Studio. Missed "
                        "posts will reschedule automatically."
                    )
            elif platform == "linkedin":
                error_text = str(row.get("last_error") or "").lower()
                if "buffer" in error_text:
                    blocker = "linkedin_buffer"
                    guidance = (
                        "Connect the Mirror Talk LinkedIn Company Page in Buffer and clear any "
                        "Buffer rate limit; the post stays queued and will publish through Buffer."
                    )
                else:
                    blocker = "linkedin_api_access"
                    guidance = (
                        "LinkedIn Company Page publishing is routed through Buffer; connect the "
                        "Mirror Talk Company Page in Buffer and this post will publish automatically."
                    )
            else:
                blocker = "account_action_required"
                guidance = "Connect or reauthorize this account in Social Studio; the post stays queued."
            row["blocker_kind"] = blocker
            row["guidance"] = guidance
        return rows

    def retry_failed_posts(
        self,
        *,
        post_ids: Optional[list[int]] = None,
        platforms: Optional[list[str]] = None,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """Requeue failed posts, cancelling duplicates and already-published ones."""
        selected_ids = {
            int(value) for value in (post_ids or []) if str(value).strip().lstrip("-").isdigit()
        }
        selected_platforms = {
            _text(value).lower() for value in (platforms or []) if _text(value)
        }
        requeued: list[Dict[str, Any]] = []
        cancelled: list[Dict[str, Any]] = []
        skipped: list[Dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            if selected_ids:
                placeholders = ",".join("?" for _ in selected_ids)
                rows = conn.execute(
                    f"""SELECT * FROM amplification_posts
                        WHERE status = 'failed' AND id IN ({placeholders})
                        ORDER BY id ASC""",
                    tuple(sorted(selected_ids)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM amplification_posts
                       WHERE status = 'failed'
                       ORDER BY id ASC LIMIT ?""",
                    (max(1, int(limit)),),
                ).fetchall()
            failed = [dict(row) for row in rows]
            if selected_platforms:
                eligible = [row for row in failed if str(row["platform"]).lower() in selected_platforms]
            else:
                eligible = failed
            canonical_by_pair: Dict[tuple, int] = {}
            requeued_ids: list[int] = []
            for row in eligible:
                pair = (int(row["episode_id"]), str(row["platform"]).lower())
                post_id = int(row["id"])
                platform = str(row["platform"]).lower()
                already = conn.execute(
                    """SELECT id, status FROM amplification_posts
                       WHERE episode_id = ? AND lower(platform) = ?
                         AND id != ?
                         AND status IN ('sent', 'queued', 'sending')
                       ORDER BY CASE status WHEN 'sent' THEN 0 ELSE 1 END, id
                       LIMIT 1""",
                    (int(row["episode_id"]), platform, post_id),
                ).fetchone()
                if already is not None:
                    reason = (
                        f"Superseded: this episode is already published or queued to {platform} "
                        f"in post #{int(already['id'])}."
                    )
                    conn.execute(
                        """UPDATE amplification_posts
                           SET status = 'cancelled', last_error = ?, next_attempt_at = NULL
                           WHERE id = ? AND status = 'failed'""",
                        (reason, post_id),
                    )
                    cancelled.append({"id": post_id, "reason": reason})
                    continue
                if pair in canonical_by_pair:
                    reason = (
                        f"Duplicate failed attempt; the canonical retry is post #{canonical_by_pair[pair]}."
                    )
                    conn.execute(
                        """UPDATE amplification_posts
                           SET status = 'cancelled', last_error = ?, next_attempt_at = NULL
                           WHERE id = ? AND status = 'failed'""",
                        (reason, post_id),
                    )
                    cancelled.append({"id": post_id, "reason": reason})
                    continue
                canonical_by_pair[pair] = post_id
                fitted = fit_platform_text(platform, str(row.get("text") or ""))
                cursor = conn.execute(
                    """UPDATE amplification_posts
                       SET status = 'queued', attempts = 0, next_attempt_at = CURRENT_TIMESTAMP,
                           last_error = '', provider = '', provider_status = '',
                           provider_post_id = '', provider_permalink = '', sent_at = NULL,
                           scheduled_for = NULL, text = ?
                       WHERE id = ? AND status = 'failed'""",
                    (fitted, post_id),
                )
                if cursor.rowcount:
                    requeued_ids.append(post_id)
                    requeued.append({
                        "id": post_id,
                        "episode_id": int(row["episode_id"]),
                        "platform": platform,
                    })
                else:
                    skipped.append({"id": post_id, "reason": "Post was no longer failed."})
            if requeued_ids:
                placeholders = ",".join("?" for _ in requeued_ids)
                fresh_rows = [dict(row) for row in conn.execute(
                    f"SELECT * FROM amplification_posts WHERE id IN ({placeholders})",
                    tuple(requeued_ids),
                ).fetchall()]
                now = self._editorial_now().replace(microsecond=0)
                self._reschedule_queued_rows(
                    conn, fresh_rows, now=now, threshold=now + timedelta(minutes=10),
                    place_unscheduled=True,
                )
                scheduled_map = {
                    int(row["id"]): str(row["scheduled_for"] or "")
                    for row in conn.execute(
                        f"SELECT id, scheduled_for FROM amplification_posts WHERE id IN ({placeholders})",
                        tuple(requeued_ids),
                    ).fetchall()
                }
                for entry in requeued:
                    entry["scheduled_for"] = scheduled_map.get(int(entry["id"]), "")
            conn.commit()
        if selected_platforms:
            for row in failed:
                if str(row["platform"]).lower() not in selected_platforms:
                    skipped.append({
                        "id": int(row["id"]),
                        "reason": f"Platform filter excluded {row['platform']}.",
                    })
        return {
            "requeued": requeued,
            "cancelled": cancelled,
            "skipped": skipped,
            "counts": {
                "requeued": len(requeued),
                "cancelled": len(cancelled),
                "skipped": len(skipped),
            },
        }

    def requeue_missed_posts(self, *, limit: int = 1000) -> Dict[str, Any]:
        """Requeue failed posts and blocked queued posts without bursting."""
        failed_result = self.retry_failed_posts(limit=limit)

        def write() -> int:
            now = self._editorial_now().replace(microsecond=0)
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = [dict(row) for row in conn.execute(
                    """SELECT * FROM amplification_posts
                       WHERE status = 'queued'
                         AND (provider_status IN ('HELD', 'STEP_UP')
                              OR last_error LIKE 'Holding %')
                       ORDER BY COALESCE(scheduled_for, '') ASC, id ASC
                       LIMIT ?""",
                    (max(1, int(limit)),),
                ).fetchall()]
                released = self._reschedule_queued_rows(
                    conn, rows, now=now, threshold=now + timedelta(minutes=10),
                    place_unscheduled=True,
                )
                conn.commit()
                return released

        requeued_blocked = int(_retry_locked(write) or 0)
        counts = dict(failed_result.get("counts") or {})
        counts["requeued_blocked"] = requeued_blocked
        return {**failed_result, "counts": counts}

    def publish_status(self) -> Dict[str, Any]:
        """Return queue counts and recent publishing attempts for operators."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            counts = {
                str(row["status"]): int(row["count"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS count FROM amplification_posts GROUP BY status"
                ).fetchall()
            }
            recent = [dict(row) for row in conn.execute(
                """SELECT id, episode_id, platform, status, attempts, last_error, created_at, sent_at,
                          provider, provider_status, provider_post_id, provider_permalink,
                          scheduled_for, copy_arm, art_arm, timing_arm, cta_arm, experiment_arm, format
                   FROM amplification_posts ORDER BY id DESC LIMIT 15"""
            ).fetchall()]
            today_row = conn.execute(
                """SELECT COUNT(DISTINCT episode_id) AS campaigns,
                          SUM(CASE WHEN status = 'sent' THEN 1 ELSE 0 END) AS sent,
                          SUM(CASE WHEN status = 'queued' THEN 1 ELSE 0 END) AS queued,
                          SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                          SUM(CASE WHEN status = 'sending' THEN 1 ELSE 0 END) AS sending
                   FROM amplification_posts
                   WHERE DATE(created_at) = DATE('now') AND status != 'cancelled'"""
            ).fetchone()
            today = {
                "campaigns": int(today_row["campaigns"] or 0),
                "sent": int(today_row["sent"] or 0),
                "queued": int(today_row["queued"] or 0),
                "failed": int(today_row["failed"] or 0),
                "sending": int(today_row["sending"] or 0),
            }
        return {
            "counts": counts, "recent": recent, "today": today, "total": sum(counts.values()),
            "bundle_quota": self.bundle_quota_status(),
        }

    @staticmethod
    def _category_medians(performance: list[dict[str, Any]]) -> tuple[Dict[str, float], float]:
        grouped: Dict[str, list[float]] = {}
        all_values: list[float] = []
        for item in performance:
            if item.get("measurement_status") != "measured" or item.get("activity") is None:
                continue
            if not item.get("release_date"):
                continue
            value = float(item.get("activity") or 0)
            all_values.append(value)
            category = _text(item.get("category"))
            if category:
                grouped.setdefault(category, []).append(value)
        medians = {category: median(values) for category, values in grouped.items() if values}
        return medians, median(all_values) if all_values else 0.0

    SERIES_GUEST_LABELS = {
        "confessions series", "mirror talk", "mirror talk soulful conversations",
    }

    @classmethod
    def _substack_issue(
        cls,
        episode: Dict[str, Any],
        copy_assist: Dict[str, Any],
        *,
        title: str,
        guest_name: str,
        category: str,
        links: Dict[str, str],
        cta_arm: str = "listen_only",
    ) -> str:
        """Build a structured, reader-first Substack companion from the episode's substance."""
        normalized_cta = plain_line(cta_arm).lower()
        if normalized_cta not in EXPERIMENT_CTA_ARMS:
            normalized_cta = "listen_only"
        episode = dict(episode or {})
        guest_raw = plain_line(guest_name) or plain_line(episode.get("guest_name"))
        guest_display = display_guest_name(
            plain_line(episode.get("guest_display_name")) or guest_raw
        )
        raw_title = plain_line(title) or plain_line(
            episode.get("published_title") or episode.get("episode_title") or ""
        )
        clean_title = clean_episode_title(raw_title, guest_raw) or clean_episode_title(
            raw_title, guest_display
        ) or raw_title
        category = plain_line(category)

        def tidy(value: Any, limit: int = 230) -> str:
            text = strip_host_names(clean_post_text(value, keep_paragraphs=False))
            text = re.sub(r"https?://\S+|www\.\S+", "", text)
            text = re.sub(r"\s+", " ", text).strip(" ,;:-–—")
            if len(text) > limit:
                text = _truncate_words(text, limit)
            return text

        raw_description = str(episode.get("published_description") or "")
        bullets: list[str] = []
        for item in re.findall(r"<li[^>]*>(.*?)</li>", raw_description, flags=re.I | re.S):
            value = tidy(item, 180)
            if len(value.split()) >= 4 and value not in bullets:
                bullets.append(value)
            if len(bullets) >= 4:
                break
        sentences = []
        for raw_sentence in _editorial_sentences(raw_description):
            sentence = tidy(raw_sentence, 240)
            if len(sentence.split()) >= 6 and sentence not in sentences:
                sentences.append(sentence)
        if not sentences:
            summary = clean_post_text(
                copy_assist.get("summary") or copy_assist.get("social_caption") or "",
                keep_paragraphs=False,
            )
            sentences = [
                tidy(sentence, 240) for sentence in _split_sentences(summary)
                if len(tidy(sentence, 240).split()) >= 6
            ]
        opening: list[str] = []
        for sentence in sentences:
            if sentence and sentence not in opening:
                opening.append(sentence)
            if len(opening) >= 3:
                break
        if not opening:
            fallback = tidy(
                episode.get("copy_hook")
                or copy_assist.get("social_caption")
                or copy_assist.get("summary")
                or clean_title
            )
            if fallback:
                opening = [fallback]
        statement_sentences = [
            sentence for sentence in sentences if not sentence.rstrip().endswith("?")
        ]
        question_sentences = [
            sentence for sentence in sentences if sentence.rstrip().endswith("?")
        ]
        context_paragraphs: list[str] = []
        for sentence in statement_sentences:
            if sentence in opening or sentence in context_paragraphs:
                continue
            context_paragraphs.append(sentence)
            if len(context_paragraphs) >= 2:
                break
        points: list[str] = list(bullets)
        for sentence in statement_sentences:
            if (
                sentence not in opening
                and sentence not in context_paragraphs
                and sentence not in points
            ):
                points.append(sentence)
            if len(points) >= 5:
                break
        if len(points) < 3:
            for sentence in question_sentences:
                if (
                    sentence not in opening
                    and sentence not in context_paragraphs
                    and sentence not in points
                ):
                    points.append(sentence)
                if len(points) >= 3:
                    break
        if len(points) < 3:
            transcript = clean_post_text(episode.get("transcript_text") or "", keep_paragraphs=False)
            for sentence in _split_sentences(transcript):
                if guest_raw:
                    sentence = re.sub(
                        rf"^{re.escape(guest_raw)}\s*:\s*", "", sentence, flags=re.IGNORECASE
                    )
                value = tidy(sentence, 170)
                if (
                    len(value.split()) >= 7
                    and value not in points
                    and value not in opening
                    and not _BOILERPLATE_SENTENCE_RE.search(value)
                ):
                    points.append(value)
                if len(points) >= 5:
                    break
        points = points[:5]
        def usable_quote(value: str) -> bool:
            words = len(value.split())
            return bool(
                value
                and 7 <= words <= 34
                and re.search(r"""[.!?…][”"']?$""", value)
            )

        quote = tidy(copy_assist.get("quote_pull") or episode.get("copy_quote") or "", 220)
        if quote and (not usable_quote(quote) or quote in opening or quote in points):
            quote = ""
        if not quote:
            for sentence in sentences:
                if (
                    sentence not in opening
                    and sentence not in context_paragraphs
                    and sentence not in points
                    and usable_quote(sentence)
                ):
                    quote = sentence
                    break
        opening_text = " ".join(opening)
        guest_already_named = bool(
            guest_display
            and any(contains_any_name(value, guest_display) for value in [opening_text, quote, *points])
        )
        question = tidy(
            episode.get("copy_question") or copy_assist.get("reflection_question") or "",
            180,
        )
        if not question:
            question = reflection_question(category, f"{clean_title} {category}")
        if question and not question.endswith("?"):
            question = question.rstrip(" .!") + "?"
        episode_id = int(episode.get("id") or 0)
        raw_link = _text(links.get("substack"))
        if episode_id and "/r/amplify?" in raw_link:
            raw_link = raw_link.split("/r/amplify?", 1)[0].rstrip("/") + f"/l/{episode_id}/substack"
        link = _with_cta_arm(raw_link, normalized_cta)

        def render(
            opening_lines: list[str],
            extra_paragraphs: list[str],
            key_points: list[str],
            pull_quote: str,
            include_question: bool = True,
        ) -> str:
            sections: list[str] = []
            if opening_lines:
                sections.append(" ".join(opening_lines))
            sections.extend(extra_paragraphs)
            if key_points:
                sections.append(
                    "WHAT WE EXPLORE\n" + "\n".join(f"• {point}" for point in key_points)
                )
            if pull_quote:
                sections.append(
                    "A VOICE FROM THE CONVERSATION\n" + f"> “{pull_quote}”"
                )
            if include_question and question:
                sections.append("A QUESTION TO CARRY\n" + question)
            if link.startswith(("https://", "http://")):
                sections.append(
                    "LISTEN TO THE FULL CONVERSATION\n"
                    f"[Listen on Mirror Talk]({link})"
                )
            if guest_display and not guest_already_named:
                sections.append(f"With {guest_display}.")
            sections.append("Mirror Talk: Soulful Conversations")
            return strip_host_names("\n\n".join(sections), preserve_lines=True)

        limit = caption_limit("substack")
        text = render(opening, context_paragraphs, points, quote)
        if len(text) > limit:
            text = render(opening[:2], context_paragraphs[:1], points[:4], quote)
        if len(text) > limit:
            text = render(opening[:1], [], points[:3], "", include_question=True)
        if len(text) > limit:
            text = render(opening[:1], [], points[:2], "", include_question=True)
        if len(text) > limit:
            text = _truncate_words(text, limit)
        return text

    @classmethod
    def _drafts(
        cls,
        episode: Dict[str, Any],
        copy_assist: Dict[str, Any],
        *,
        title: str,
        guest_name: str,
        category: str,
        activity: Optional[float],
        median_activity: float,
        links: Dict[str, str],
        cta_arm: str = "listen_only",
    ) -> Dict[str, str]:
        normalized_cta = plain_line(cta_arm).lower()
        if normalized_cta not in EXPERIMENT_CTA_ARMS:
            normalized_cta = "listen_only"
        subscribe_cta = normalized_cta == "subscribe_alerts"
        episode = dict(episode or {})
        guest_raw_input = plain_line(guest_name) or plain_line(episode.get("guest_name"))
        guest_display = display_guest_name(
            plain_line(episode.get("guest_display_name")) or guest_raw_input
        )
        guest_key = " ".join(
            re.sub(r"[^a-z0-9 ]+", " ", (guest_display or guest_raw_input).casefold()).split()
        )
        is_series = guest_key in cls.SERIES_GUEST_LABELS
        guest = "" if is_series else guest_display
        raw_title = plain_line(title) or plain_line(
            episode.get("published_title") or episode.get("episode_title") or ""
        )
        clean_title = clean_episode_title(raw_title, guest_raw_input)
        if not clean_title and guest_raw_input:
            clean_title = clean_episode_title(raw_title, guest_display)
        if not clean_title:
            for candidate in (episode.get("published_title"), episode.get("episode_title")):
                cleaned_candidate = clean_episode_title(candidate or "", guest_raw_input)
                if cleaned_candidate:
                    clean_title = cleaned_candidate
                    break
        category = plain_line(category)
        editorial = _editorial_sentences(episode.get("published_description"))
        if not editorial:
            topic_raw = plain_line(episode.get("topic"))
            topic_clean = clean_episode_title(topic_raw, guest_raw_input) if topic_raw else ""
            if topic_clean:
                editorial = _split_sentences(topic_clean)
        summary_raw = plain_line(copy_assist.get("summary"))
        social_raw = plain_line(copy_assist.get("social_caption"))
        quote_raw = plain_line(copy_assist.get("quote_pull"))
        engagement_question = plain_line(episode.get("copy_question"))

        def tidy_sentence(value: Any) -> str:
            text = strip_host_names(value)
            text = re.sub(r"https?://\S+|www\.\S+", "", text)
            text = re.sub(r"^new on mirror talk:\s*", "", text, flags=re.IGNORECASE)
            text = re.sub(r"^(?:in this conversation|in this episode),?\s*", "", text, flags=re.IGNORECASE)
            text = re.sub(r"^this week on mirror talk[:,]?\s*", "", text, flags=re.IGNORECASE)
            if guest_raw_input:
                escaped = re.escape(guest_raw_input)
                text = re.sub(
                    rf"^{escaped}\s+joins us\s+(?:to\s+)?(?:explore\s+)?",
                    "",
                    text,
                    flags=re.IGNORECASE,
                )
                text = re.sub(rf"^{escaped}\s+joins\s+", "", text, flags=re.IGNORECASE)
            text = re.sub(r"\bjoins us to explore\b", "explores", text, flags=re.IGNORECASE)
            text = re.sub(
                r"\bjoins (?:us|mirror talk) to (?:share|discuss|explore)\b",
                "shares",
                text,
                flags=re.IGNORECASE,
            )
            text = re.sub(r"\bjoins us for\b", "on", text, flags=re.IGNORECASE)
            if guest_display:
                text = re.sub(
                    rf"^with\s+{re.escape(guest_display)}\b[.:,]?\s*",
                    "",
                    text,
                    flags=re.IGNORECASE,
                )
                text = re.sub(
                    rf"^{re.escape(guest_display)}\s+joins us\s+(?:to\s+)?(?:explore\s+)?",
                    "",
                    text,
                    flags=re.IGNORECASE,
                )
            text = re.sub(r"\s+", " ", text).strip(" ,;:-–—")
            if text:
                text = text[0].upper() + text[1:]
            if text and not re.search(r"""[.!?][”"']?$""", text):
                text += "."
            return _polish_sentence(text)

        def clean_hook(value: Any) -> str:
            text = tidy_sentence(value).strip("“”\"'")
            text = re.sub(r"^new on mirror talk:\s*", "", text, flags=re.IGNORECASE)
            return _polish_sentence(text)

        def hook_is_usable(value: str) -> bool:
            if not value or len(value) < 12 or len(value.split()) < 3:
                return False
            if len(value.split()) > 40:
                return False
            low = value.casefold()
            if _BOILERPLATE_SENTENCE_RE.search(value):
                return False
            if "joins us" in low or "joins mirror talk" in low:
                return False
            if low in {"a thoughtful conversation.", "a conversation worth sharing."}:
                return False
            return True

        quote_candidate = _polish_sentence(quote_raw).strip("“”\"'")
        quote_words = quote_candidate.split()
        quote_valid = bool(
            quote_candidate
            and re.search(r"""[.!?][”"']?$""", quote_candidate)
            and 6 <= len(quote_words) <= 34
            and not _BOILERPLATE_SENTENCE_RE.search(quote_candidate)
        )
        hook_candidates = [
            plain_line(episode.get("copy_hook")),
            plain_line(copy_assist.get("hook")),
            quote_candidate if quote_valid else "",
            *editorial,
            social_raw,
            summary_raw,
            clean_title,
        ]
        hook = ""
        for candidate in hook_candidates:
            if not candidate:
                continue
            cleaned = clean_hook(candidate)
            if hook_is_usable(cleaned):
                hook = _truncate_words(cleaned, 210)
                break
        if not hook:
            hook = _category_fallback_body(category)

        cleaned_editorial: list[str] = []
        for sentence in editorial:
            value = tidy_sentence(sentence)
            if not value or value.casefold() == hook.casefold():
                continue
            if _BOILERPLATE_SENTENCE_RE.search(value):
                continue
            if len(value.split()) < 5:
                continue
            if value not in cleaned_editorial:
                cleaned_editorial.append(value)
        if hook.rstrip().endswith("?"):
            statements = [s for s in cleaned_editorial if not s.rstrip().endswith("?")]
            questions = [s for s in cleaned_editorial if s.rstrip().endswith("?")]
            ordered_body = statements + questions
        else:
            ordered_body = list(cleaned_editorial)
        if guest and contains_any_name(hook, guest):
            preferred_body = [s for s in ordered_body if not contains_any_name(s, guest)]
            if preferred_body:
                ordered_body = preferred_body
        consolidated: list[str] = []
        prefix_index: dict[str, int] = {}
        for sentence in ordered_body:
            norm = re.sub(r"\s+", " ", sentence.casefold())
            prefix = norm[:60]
            if prefix and prefix in prefix_index:
                index = prefix_index[prefix]
                if len(sentence) > len(consolidated[index]):
                    consolidated[index] = sentence
                continue
            if prefix:
                prefix_index[prefix] = len(consolidated)
            consolidated.append(sentence)
        ordered_body = consolidated
        chosen_sentences: list[str] = []
        seen_prefixes: set[str] = set()
        total = 0
        for sentence in ordered_body:
            norm = re.sub(r"\s+", " ", sentence.casefold())
            if norm in {s.casefold() for s in chosen_sentences}:
                continue
            prefix = norm[:64]
            if prefix and prefix in seen_prefixes:
                continue
            if hook.casefold().startswith(prefix[:40]) or (
                prefix[:40] and prefix[:40] in hook.casefold()
            ):
                continue
            if (
                guest
                and contains_any_name(sentence, guest)
                and any(contains_any_name(chosen, guest) for chosen in chosen_sentences)
            ):
                continue
            candidate_len = len(sentence)
            if chosen_sentences and total + 1 + candidate_len > 260:
                continue
            if not chosen_sentences and candidate_len > 250:
                sentence = _truncate_words(sentence, 250)
            chosen_sentences.append(sentence)
            seen_prefixes.add(prefix)
            total += len(sentence) + 1
            if len(chosen_sentences) >= 2:
                break
        body = _polish_sentence(" ".join(chosen_sentences)) if chosen_sentences else ""
        if not body:
            hook_key = plain_line(hook).strip("“”\"' ").casefold()
            for candidate in (summary_raw, social_raw):
                value = plain_line(candidate)
                value = re.sub(r"^new on mirror talk:\s*", "", value, flags=re.IGNORECASE)
                if clean_title:
                    value = re.sub(
                        rf"^{re.escape(clean_title)}[.!:]?\s*",
                        "",
                        value,
                        flags=re.IGNORECASE,
                    )
                if hook_key and value[: len(hook_key) + 2].casefold().startswith(hook_key):
                    value = value[len(hook_key):].lstrip(" .;:-—!?")
                if guest_raw_input:
                    escaped = re.escape(guest_raw_input)
                    value = re.sub(
                        rf"^{escaped}\s+joins us\s+(?:to\s+)?(?:explore\s+)?",
                        "",
                        value,
                        flags=re.IGNORECASE,
                    )
                    value = re.sub(
                        rf"^{escaped}\s+(?:explores|shares)\s+",
                        "",
                        value,
                        flags=re.IGNORECASE,
                    )
                if is_series and guest_raw_input:
                    value = re.sub(
                        rf"\b{re.escape(guest_raw_input)}\b\s*",
                        "",
                        value,
                        flags=re.IGNORECASE,
                    )
                parts: list[str] = []
                for sentence in _raw_sentences(value):
                    cleaned_sentence = tidy_sentence(sentence)
                    lowered = cleaned_sentence.casefold()
                    if (
                        not cleaned_sentence
                        or lowered == hook.casefold()
                        or (hook_key and lowered.startswith(hook_key[:40]))
                        or _BOILERPLATE_SENTENCE_RE.search(cleaned_sentence)
                        or len(cleaned_sentence.split()) < 4
                    ):
                        continue
                    parts.append(cleaned_sentence)
                    if len(" ".join(parts)) >= 120:
                        break
                if parts:
                    body = _truncate_words(" ".join(parts), 220)
                    break
        if not body or body.casefold() == hook.casefold():
            body = _category_fallback_body(category)
        body = tidy_sentence(body) or _category_fallback_body(category)
        if hook.casefold() in body.casefold():
            body = _category_fallback_body(category)
        if guest and contains_any_name(hook, guest) and contains_any_name(body, guest):
            without_name = re.sub(rf"\b{re.escape(guest)}\b", "", body, flags=re.IGNORECASE)
            without_name = re.sub(r"\s+", " ", without_name).strip(" ,;:-–—")
            if len(without_name.split()) >= 4:
                body = without_name[0].upper() + without_name[1:]

        series_line = f"A {guest_raw_input} episode of Mirror Talk." if is_series else ""
        guest_mentioned = bool(guest and (contains_any_name(hook, guest) or contains_any_name(body, guest)))
        credit = series_line or (f"With {guest}." if guest and not guest_mentioned else "")

        category_label = _text(category)
        category_tag = (
            "#" + "".join(part for part in category_label.title() if part.isalnum())
            if category_label else ""
        )
        topic_tags: list[str] = []
        keyword_sources = [
            ("faith", "#Faith"),
            ("worship", "#Faith"),
            ("belong", "#Belonging"),
            ("communit", "#Community"),
            ("curiosit", "#Curiosity"),
            ("connection", "#Connection"),
            ("forgive", "#Forgiveness"),
            ("self-compassion", "#SelfCompassion"),
            ("boundar", "#Boundaries"),
            ("burnout", "#Burnout"),
            ("anxiety", "#MentalHealth"),
            ("purpose", "#Purpose"),
            ("confidence", "#Confidence"),
            ("resilien", "#Resilience"),
            ("leader", "#Leadership"),
            ("business", "#Business"),
            ("relations", "#Relationships"),
            ("love", "#Love"),
            ("parent", "#Parenting"),
            ("health", "#Wellness"),
            ("sleep", "#Sleep"),
            ("grief", "#Grief"),
            ("growth", "#Growth"),
        ]
        keyword_text = " ".join([clean_title, hook, body, category]).casefold()
        for needle, tag in keyword_sources:
            if needle in keyword_text and tag not in topic_tags:
                topic_tags.append(tag)
        base_tags = ["#MirrorTalk"]
        if category_tag and category_tag not in base_tags:
            base_tags.append(category_tag)
        for tag in topic_tags:
            if tag not in base_tags:
                base_tags.append(tag)
        if is_series:
            series_tag = "#" + "".join(part for part in guest_raw_input.title() if part.isalnum())
            if series_tag and series_tag not in base_tags:
                base_tags.append(series_tag)
        if "#SoulfulConversations" not in base_tags:
            base_tags.append("#SoulfulConversations")

        def tags(platform: str) -> str:
            count = int(media_pack(platform).get("hashtag_count") or 0)
            return " ".join(base_tags[:count]) if count > 0 else ""

        episode_id = int(episode.get("id") or 0)

        def short_link(platform: str) -> str:
            tracked = links.get(platform) or ""
            if episode_id and "/r/amplify?" in tracked:
                return tracked.split("/r/amplify?", 1)[0].rstrip("/") + f"/l/{episode_id}/{platform}"
            return tracked or "https://mirrortalkpodcast.com"

        link_linkedin = _with_cta_arm(short_link("linkedin"), normalized_cta)
        link_facebook = _with_cta_arm(short_link("facebook"), normalized_cta)
        link_wordpress = _with_cta_arm(short_link("wordpress"), normalized_cta)
        link_threads = _with_cta_arm(short_link("threads"), normalized_cta)
        link_bluesky = _with_cta_arm(short_link("bluesky"), normalized_cta)
        link_x = _with_cta_arm(short_link("x"), normalized_cta)
        link_youtube = _with_cta_arm(short_link("youtube"), normalized_cta)
        link_pinterest = _with_cta_arm(short_link("pinterest"), normalized_cta)
        link_tumblr = _with_cta_arm(short_link("tumblr"), normalized_cta)
        link_mastodon = _with_cta_arm(short_link("mastodon"), normalized_cta)
        link_reddit = _with_cta_arm(short_link("reddit"), normalized_cta)
        link_medium = _with_cta_arm(short_link("medium"), normalized_cta)
        link_substack = _with_cta_arm(short_link("substack"), normalized_cta)
        link_flipboard = _with_cta_arm(short_link("flipboard"), normalized_cta)
        link_telegram = _with_cta_arm(short_link("telegram"), normalized_cta)
        link_discord = _with_cta_arm(short_link("discord"), normalized_cta)
        link_newsletter = _with_cta_arm(short_link("guest"), normalized_cta)

        headline = clean_title or hook.rstrip(".")
        if len(headline) > 140:
            headline = _truncate_words(headline, 140)
        question_line = engagement_question if engagement_question and engagement_question.casefold() not in body.casefold() else ""
        body_with_question = body + (f"\n\n{question_line}" if question_line else "")

        instagram_cta = (
            "🎧 Listen to the full conversation and subscribe for episode alerts — link in bio."
            if subscribe_cta else "🎧 Listen to the full conversation — link in bio."
        )
        instagram = _pack_caption(
            head=hook, body=body, credit=credit, cta=instagram_cta,
            tags=tags("instagram"), limit=caption_limit("instagram"),
        )

        tiktok_cta = (
            "Listen + subscribe for episode alerts — link in bio."
            if subscribe_cta else "Full conversation — link in bio."
        )
        tiktok = _pack_caption(
            head=hook, body=body, credit=credit, cta=tiktok_cta,
            tags=tags("tiktok"), limit=caption_limit("tiktok"),
        )

        linkedin_cta = (
            f"If this conversation resonates, listen here and subscribe for episode alerts: {link_linkedin}"
            if subscribe_cta else f"Listen to the full conversation: {link_linkedin}"
        )
        linkedin = _pack_caption(
            head=hook, body=body_with_question, credit=credit, cta=linkedin_cta,
            tags=tags("linkedin"), limit=caption_limit("linkedin"),
        )

        facebook_cta = (
            f"Listen and subscribe for episode alerts: {link_facebook}"
            if subscribe_cta else f"Listen to the full conversation: {link_facebook}"
        )
        facebook = _pack_caption(
            head=hook, body=body_with_question, credit=credit, cta=facebook_cta,
            tags=tags("facebook"), limit=caption_limit("facebook"),
        )

        threads_cta = (
            f"Listen + subscribe for episode alerts: {link_threads}"
            if subscribe_cta else f"Listen: {link_threads}"
        )
        threads = _pack_caption(
            head=hook, body=body_with_question, credit=credit, cta=threads_cta,
            tags=tags("threads"), limit=caption_limit("threads"),
        )

        def compact_post(cta: str, tag_text: str, limit: int) -> str:
            body_sentences = _raw_sentences(body) if body else []
            fixed = " ".join(part for part in (cta, tag_text) if part)
            available = limit - len(hook) - 1 - len(fixed) - (1 if fixed else 0)
            candidates = []
            if available >= 35:
                hook_key = plain_line(hook).casefold().rstrip(" .!?…")
                for sentence in body_sentences:
                    key = plain_line(sentence).casefold().rstrip(" .!?…")
                    if (
                        not key
                        or key == hook_key
                        or key.startswith(hook_key)
                        or hook_key.startswith(key)
                        or key in fixed.casefold()
                        or key.startswith("in this episode")
                        or _BOILERPLATE_SENTENCE_RE.search(sentence)
                    ):
                        continue
                    fitted = _fit_sentence_to_limit(sentence, available)
                    if fitted:
                        candidates.append(" ".join([hook, fitted, fixed]).strip())
                        break
            if credit:
                candidates.append(" ".join(part for part in (hook, credit, cta, tag_text) if part))
            candidates.append(" ".join(part for part in (hook, cta, tag_text) if part))
            for candidate in candidates:
                if len(candidate) <= limit:
                    return candidate
            return _pack_caption(head=hook, cta=cta, tags=tag_text, limit=limit, separator=" ")

        bluesky_cta = (
            f"Listen + subscribe for episode alerts: {link_bluesky}"
            if subscribe_cta else f"Listen: {link_bluesky}"
        )
        bluesky = compact_post(bluesky_cta, tags("bluesky"), caption_limit("bluesky"))

        x_cta = f"Listen: {link_x}"
        x_thread = compact_post(x_cta, "", caption_limit("x"))

        youtube_cta = (
            f"Listen or watch, and subscribe for episode alerts: {link_youtube}"
            if subscribe_cta else f"Listen or watch: {link_youtube}"
        )
        youtube = _pack_caption(
            head=headline,
            body=body,
            credit=credit,
            cta=(
                f"{youtube_cta}\n\nMirror Talk: Soulful Conversations explores faith, "
                "resilience, purpose, relationships, healing and personal growth through "
                "honest, human conversations."
            ),
            tags=tags("youtube"),
            limit=caption_limit("youtube"),
        )

        newsletter_cta = (
            f"Listen and subscribe for episode alerts: {link_newsletter}"
            if subscribe_cta else f"Listen: {link_newsletter}"
        )
        newsletter = _pack_caption(
            head=hook, body=body, credit=credit, cta=newsletter_cta,
            limit=caption_limit("newsletter"),
        )

        wordpress_cta = (
            f"Listen to the full conversation and subscribe for episode alerts: {link_wordpress}"
            if subscribe_cta else f"Listen to the full conversation: {link_wordpress}"
        )
        wordpress = _pack_caption(
            head=headline, body=body, credit=credit, cta=wordpress_cta,
            limit=caption_limit("wordpress"),
        )

        pinterest_cta = (
            f"Save this pin and subscribe for episode alerts. Listen: {link_pinterest}"
            if subscribe_cta else f"Save this pin and listen to the full conversation: {link_pinterest}"
        )
        pinterest = _pack_caption(
            head=hook, body=body, credit=credit, cta=pinterest_cta,
            tags=tags("pinterest"), limit=caption_limit("pinterest"),
        )

        tumblr_cta = (
            f"Listen and subscribe for episode alerts: {link_tumblr}"
            if subscribe_cta else f"Listen to the full conversation: {link_tumblr}"
        )
        tumblr = _pack_caption(
            head=hook, body=body, credit=credit, cta=tumblr_cta,
            tags=tags("tumblr"), limit=caption_limit("tumblr"),
        )

        mastodon_cta = (
            f"Listen + subscribe for episode alerts: {link_mastodon}"
            if subscribe_cta else f"Listen: {link_mastodon}"
        )
        mastodon = _pack_caption(
            head=hook, body=body, credit=credit, cta=mastodon_cta,
            tags=tags("mastodon"), limit=caption_limit("mastodon"),
        )

        reddit = _pack_caption(
            head=headline, body=body, credit=credit,
            cta=f"Listen to the full conversation: {link_reddit}",
            limit=caption_limit("reddit"),
        )
        medium = _pack_caption(
            head=headline, body=body, credit=credit,
            cta=f"Listen to the full conversation: {link_medium}",
            limit=caption_limit("medium"),
        )
        substack = cls._substack_issue(
            episode,
            copy_assist,
            title=title,
            guest_name=guest_name,
            category=category,
            links=links,
            cta_arm=normalized_cta,
        )
        flipboard = _pack_caption(
            head=hook, body=body, credit=credit,
            cta=f"Flip and listen: {link_flipboard}",
            tags=tags("flipboard"), limit=caption_limit("flipboard"),
        )
        telegram = _pack_caption(
            head=hook, body=body, credit=credit,
            cta=f"Listen: {link_telegram}",
            tags=tags("telegram"), limit=caption_limit("telegram"),
        )
        discord = _pack_caption(
            head=headline, body=body, credit=credit,
            cta=f"Join the conversation and listen: {link_discord}",
            limit=caption_limit("discord"),
        )
        guest_kit = (
            f"Guest co-promotion kit for {guest or guest_raw_input or 'our guest'}:\n\n"
            f"Short caption: {instagram.split('🎧')[0].strip()}\n\n"
            f"Newsletter blurb: {plain_line(copy_assist.get('newsletter_blurb')) or newsletter}\n\n"
            f"Link: {short_link('guest')}\n\n"
            "Suggested ask: share the episode with one sentence about why the conversation mattered to you."
        )
        drafts = {
            "linkedin": linkedin,
            "instagram": instagram,
            "tiktok": tiktok,
            "x": x_thread,
            "facebook": facebook,
            "threads": threads,
            "bluesky": bluesky,
            "newsletter": newsletter,
            "youtube": youtube,
            "wordpress": wordpress,
            "pinterest": pinterest,
            "tumblr": tumblr,
            "mastodon": mastodon,
            "reddit": reddit,
            "medium": medium,
            "substack": substack,
            "flipboard": flipboard,
            "telegram": telegram,
            "discord": discord,
            "guest_co_promotion": guest_kit,
        }
        cleaned: Dict[str, str] = {}
        for platform, value in drafts.items():
            text = tidy_caption(strip_host_names(value, preserve_lines=True))
            limit = caption_limit(platform)
            if limit and len(text) > limit:
                text = _pack_caption(head=text, limit=limit, separator="")
            cleaned[platform] = text.strip()
        return cleaned

    @classmethod
    def _format_drafts(
        cls,
        episode: Dict[str, Any],
        copy_assist: Dict[str, Any],
        *,
        title: str,
        guest_name: str,
        category: str,
        links: Dict[str, str],
        cta_arm: str = "listen_only",
    ) -> Dict[str, Dict[str, str]]:
        """Build link-free and CTA/link conversation starters for text-capable networks."""
        normalized_cta = plain_line(cta_arm).lower()
        if normalized_cta not in EXPERIMENT_CTA_ARMS:
            normalized_cta = "listen_only"
        subscribe_cta = normalized_cta == "subscribe_alerts"
        episode = dict(episode or {})
        guest_raw = plain_line(guest_name) or plain_line(episode.get("guest_name"))
        guest_display = display_guest_name(
            plain_line(episode.get("guest_display_name")) or guest_raw
        )

        def clean_text(value: Any) -> str:
            text = strip_host_names(plain_line(value))
            text = re.sub(r"https?://\S+|www\.\S+", "", text)
            text = re.sub(r"^new on mirror talk:\s*", "", text, flags=re.IGNORECASE)
            text = re.sub(r"\s+", " ", text).strip(" ,;:-–—")
            return text

        raw_title = plain_line(title) or plain_line(
            episode.get("published_title") or episode.get("episode_title") or ""
        )
        clean_title = clean_episode_title(raw_title, guest_raw) or clean_episode_title(
            raw_title, guest_display
        )
        category = plain_line(category)
        context = ""
        for candidate in (
            episode.get("copy_hook"),
            copy_assist.get("quote_pull"),
            copy_assist.get("social_caption"),
            copy_assist.get("summary"),
            clean_title,
        ):
            value = clean_text(candidate)
            if value and len(value.split()) >= 4:
                if len(value) > 180:
                    value = _truncate_words(value, 180)
                context = value
                break
        if not context:
            context = clean_title or "A new Mirror Talk conversation."
        question = clean_text(episode.get("copy_question"))
        if not question or len(question.split()) < 4:
            question = clean_text(copy_assist.get("reflection_question"))
        if not question or len(question.split()) < 4:
            question = reflection_question(category, f"{title} {category}")
        if question:
            question = question.rstrip(" .!") + "?"
        if context.casefold().strip(" .!?") == question.casefold().strip(" .!?"):
            context = clean_title or context

        def compose(context_text: str, question_text: str, cta_text: str, limit: int) -> str:
            def joined(context_value: str, question_value: str, cta_value: str) -> str:
                return "\n\n".join(
                    part for part in (context_value, question_value, cta_value) if part
                ).strip()

            full = joined(context_text, question_text, cta_text)
            if len(full) <= limit:
                return full
            fixed = joined("", question_text, cta_text)
            if len(fixed) > limit:
                cta_room = len(cta_text) + 2 if cta_text else 0
                question_text = _truncate_words(question_text, max(30, limit - cta_room))
                fixed = joined("", question_text, cta_text)
                if len(fixed) > limit:
                    return _truncate_words(fixed, limit)
            room = limit - len(fixed) - 2
            if room >= 24:
                return joined(_truncate_words(context_text, room), question_text, cta_text)
            return fixed

        starters: Dict[str, str] = {}
        cta_posts: Dict[str, str] = {}
        for platform in (
            "x", "threads", "bluesky", "linkedin", "facebook",
            "mastodon", "telegram", "discord",
        ):
            limit = caption_limit(platform)
            if limit <= 0:
                continue
            link = _with_cta_arm(_text(links.get(platform)), normalized_cta)
            starter = compose(context, question, "", limit)
            if starter and not re.search(r"https?://", starter):
                starters[platform] = starter
            if link and link.startswith(("https://", "http://")):
                if platform in {"x", "threads", "bluesky", "mastodon"}:
                    cta_prefix = (
                        "Listen and subscribe for episode alerts:"
                        if subscribe_cta else "Listen to the full conversation:"
                    )
                elif platform == "discord":
                    cta_prefix = "Join the conversation and listen:"
                else:
                    cta_prefix = (
                        "Listen and subscribe for episode alerts:"
                        if subscribe_cta else "Listen to the full conversation:"
                    )
                cta_text = f"{cta_prefix} {link}"
                cta_post = compose(context, question, cta_text, limit)
                if cta_post and len(re.findall(r"https?://\S+", cta_post)) == 1:
                    cta_posts[platform] = cta_post
        return {"text_starter": starters, "text_cta": cta_posts}

    def opportunities(
        self,
        *,
        limit: int = 8,
        dashboard: Optional[Dict[str, Any]] = None,
        public_base_url: str = "",
    ) -> Dict[str, Any]:
        """Return ranked, human-reviewable amplification opportunities."""
        dashboard = dashboard if dashboard is not None else self.insights.dashboard()
        click_performance = self.performance()
        performance = [
            item for item in (dashboard.get("episode_performance") or [])
            if item.get("release_date")
        ]
        category_medians, global_median = self._category_medians(performance)
        records = self._episode_records([
            int(item.get("episode_id") or 0) for item in performance if item.get("episode_id")
        ])
        now = datetime.now(timezone.utc)
        opportunities: list[dict[str, Any]] = []
        for item in performance:
            episode_id = int(item.get("episode_id") or 0)
            record = records.get(episode_id, {})
            if not record:
                continue
            record = self._enrich_record(record)
            release_date = self._parse_date(item.get("release_date"))
            age_days = max(0, (now - release_date).days) if release_date else None
            measured = item.get("measurement_status") == "measured" and item.get("activity") is not None
            activity = float(item.get("activity") or 0) if measured else None
            category = plain_line(item.get("category") or record.get("category"))
            category_median = float(category_medians.get(category) or global_median or 0)
            relative = (activity / category_median) if activity is not None and category_median else None
            providers = len(item.get("providers") or [])
            guest_raw = plain_line(record.get("guest_name"))
            guest_name = plain_line(record.get("guest_display_name")) or display_guest_name(guest_raw)
            title = clean_episode_title(
                item.get("title") or record.get("published_title") or record.get("episode_title") or "",
                guest_raw,
            )
            if not title:
                title = self._preferred_episode_title(record, guest_raw)
            if not title:
                title = plain_line(record.get("copy_hook")) or plain_line(category) or "Mirror Talk"

            score, action, reason = 30, "Maintain and monitor", "No urgent amplification signal yet."
            if not measured:
                score, action = 52, "Verify episode-level measurement"
                reason = "No provider has returned episode-level rows yet, so promotion cannot be measured reliably."
            elif age_days is not None and age_days <= 90 and relative is not None and relative < 0.7:
                score, action = 90, "Repromote the fresh episode"
                reason = (
                    f"Released {age_days} days ago and tracking below its category median "
                    f"({int(activity):,} vs {int(category_median):,})."
                )
            elif age_days is not None and age_days > 180 and relative is not None and relative >= 1.3:
                score, action = 87, "Re-amplify an evergreen winner"
                reason = (
                    f"Still outperforming its category median after {age_days} days "
                    f"({int(activity):,} vs {int(category_median):,})."
                )
            elif relative is not None and relative >= 1.2:
                score, action = 80, "Amplify while momentum is high"
                reason = (
                    f"Tracking {int(relative * 100)}% of its category median with {providers} measured provider"
                    f"{'s' if providers != 1 else ''}."
                )
            elif providers <= 1 and activity is not None and relative is not None and relative >= 0.9:
                score, action = 72, "Cross-post to an underused platform"
                reason = "Performing near its category median but measured on only one provider."
            elif age_days is not None and age_days > 365 and relative is not None and relative < 0.6:
                score, action = 56, "Refresh the episode package"
                reason = "Older episode is underperforming; improve show notes, title, and clips before reposting."

            if score < 52:
                continue
            copy_assist = build_episode_copy_assist({
                **record,
                "guest_name": guest_name,
                "episode_title": title,
                "category": category,
                "transcript_text": _text(record.get("transcript_text")),
            })
            attention_source = " ".join(
                part for part in (copy_assist.get("summary"), copy_assist.get("quote_pull")) if part
            )
            attention_points = [
                sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", attention_source)
                if len(sentence.split()) >= 6
            ][:3]
            while len(attention_points) < 3:
                attention_points.append(attention_points[-1] if attention_points else f"A grounded conversation about {category or 'life and purpose'}.")
            attention = preflight_package(
                hook=title,
                subtitle=f"{category} conversation with {guest_name}" if category else f"Conversation with {guest_name}",
                key_points=attention_points,
                reflection_question=reflection_question(category, f"{title} {category}"),
                archetype="reference_monograph" if len(attention_points) >= 3 else "insider_receipt",
                platform="instagram",
            )
            base_link = (
                _text(record.get("public_episode_url"))
                or _text(record.get("show_notes_url"))
            )
            tracked_links = {
                platform: (
                    _redirect_link(public_base_url, episode_id=episode_id, platform=platform)
                    or _tracked_link(base_link, platform=platform, episode_id=episode_id)
                )
                for platform in (
                    "linkedin", "instagram", "x", "facebook", "threads", "bluesky",
                    "newsletter", "youtube", "wordpress", "pinterest", "tumblr",
                    "mastodon", "reddit", "medium", "substack", "flipboard",
                    "telegram", "discord", "guest",
                )
            }
            click_by_platform = click_performance["by_episode"].get(episode_id, {})
            cta_variants = {
                arm: self._drafts(
                    record,
                    copy_assist,
                    title=title,
                    guest_name=guest_name,
                    category=category,
                    activity=activity,
                    median_activity=category_median,
                    links=tracked_links,
                    cta_arm=arm,
                )
                for arm in EXPERIMENT_CTA_ARMS
            }
            format_variants = {
                arm: self._format_drafts(
                    record,
                    copy_assist,
                    title=title,
                    guest_name=guest_name,
                    category=category,
                    links=tracked_links,
                    cta_arm=arm,
                )
                for arm in EXPERIMENT_CTA_ARMS
            }
            opportunities.append({
                "episode_id": episode_id,
                "title": title,
                "guest_name": guest_name,
                "category": category,
                "release_date": item.get("release_date"),
                "age_days": age_days,
                "activity": activity,
                "category_median": category_median or None,
                "relative_to_median": round(relative, 2) if relative is not None else None,
                "providers": item.get("providers") or [],
                "provider_count": providers,
                "measurement_status": item.get("measurement_status"),
                "score": score,
                "action": action,
                "reason": reason,
                "attention_preflight": attention,
                "tracked_links": tracked_links,
                "clicks": click_by_platform,
                "click_total": sum(click_by_platform.values()),
                "drafts": cta_variants["listen_only"],
                "cta_variants": cta_variants,
                "format_variants": format_variants,
            })
        opportunities.sort(key=lambda item: (
            -item["score"],
            -int((item.get("attention_preflight") or {}).get("score") or 0),
            item["title"],
        ))
        return {
            "generated_at": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "mode": "autonomous_policy_gated",
            "guardrails": {
                "publishes_automatically": bool(self.autopublish_settings().get("enabled")),
                "schedules_posts_automatically": bool(self.autopublish_settings().get("enabled")),
                "contacts_guests_automatically": False,
                "buys_reach": False,
                "requires_human_approval": False,
                "policy_gated": True,
                "preflight_required": True,
            },
            "format_performance": self.format_platform_performance(),
            "reach_proof": self._reach_proof(),
            "performance": click_performance,
            "best_platform": (
                click_performance["by_platform"][0]
                if click_performance.get("by_platform") else None
            ),
            "publishing_webhook_configured": self.publishing_webhook_configured(),
            "bundle_social_configured": self.bundle_social_configured(),
            "publishing_configured": self.autopublish_settings()["publishing_configured"],
            "autopublish": self.autopublish_settings(),
            "publish_status": self.publish_status(),
            "opportunities": opportunities[: max(1, min(200, int(limit)))],
        }

    def guest_share_kit(
        self, episode_id: int, *, public_base_url: str = ""
    ) -> Dict[str, Any]:
        """Build a ready-to-share guest promotion kit for one episode."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        base = _text(public_base_url).rstrip("/") or (
            _text(os.environ.get("MIRROR_TALK_PUBLIC_URL"))
            or "https://go.mirrortalkpodcast.com"
        )
        guest_name = plain_line(record.get("guest_name"))
        title = _clean_episode_title(
            plain_line(record.get("published_title") or record.get("episode_title") or ""),
            guest_name,
        )
        category = plain_line(record.get("category"))
        copy_assist = build_episode_copy_assist({
            **record,
            "guest_name": guest_name,
            "episode_title": title,
            "category": category,
            "transcript_text": _text(record.get("transcript_text")),
        })
        destination = self.episode_destination(record)
        tracked_links = {
            platform: (
                _redirect_link(base, episode_id=int(episode_id), platform=platform)
                or _tracked_link(destination, platform=platform, episode_id=int(episode_id))
            )
            for platform in (
                "linkedin", "instagram", "facebook", "threads", "bluesky",
                "tiktok", "newsletter", "guest", "youtube", "wordpress",
                "pinterest", "tumblr", "mastodon", "reddit", "medium",
                "substack", "flipboard", "telegram", "discord",
            )
        }
        drafts = self._drafts(
            record,
            copy_assist,
            title=title,
            guest_name=guest_name,
            category=category,
            activity=None,
            median_activity=0.0,
            links=tracked_links,
        )
        listen_url = (
            f"{base}/listen/{int(episode_id)}?"
            + urlencode({
                "utm_source": "guest",
                "utm_medium": "share_kit",
                "utm_campaign": f"amplify_episode_{int(episode_id)}",
            })
        )
        share_link = tracked_links.get("guest") or listen_url
        first_name = guest_name.split()[0] if guest_name and not self._is_series_guest(guest_name) else "there"
        subject = "Your Mirror Talk episode is live — ready-to-share kit"
        email_body = "\n\n".join([
            f"Hi {first_name},",
            f"Your conversation with Mirror Talk is live: {title}.",
            f"Listen page: {listen_url}",
            "Here is a ready-to-share kit so you can pass it on in your own voice:",
            f"Short caption:\n{drafts.get('instagram') or drafts.get('facebook') or ''}",
            f"Newsletter or blog blurb:\n{drafts.get('newsletter') or ''}",
            f"Suggested ask: {drafts.get('guest_co_promotion') or share_link}",
            "Thank you for sharing your story with our listeners.",
        ])
        return {
            "episode_id": int(episode_id),
            "title": title,
            "guest_name": guest_name,
            "guest_email": plain_line(record.get("guest_email")),
            "category": category,
            "release_date": str(record.get("release_date") or "")[:10],
            "listen_url": listen_url,
            "share_link": share_link,
            "tracked_links": tracked_links,
            "captions": drafts,
            "email_subject": subject,
            "email_body": email_body,
            "checklist": [
                "Share the listen link in your bio or newsletter.",
                "Post the short caption with the artwork or carousel.",
                "Mention one sentence about why the conversation mattered to you.",
                "Tag @mirrortalk.podcast so we can reshare your post.",
            ],
        }

    def create_guest_share_kit_drafts(
        self, episode_ids: list[int], *, actor: str = "operator", public_base_url: str = ""
    ) -> Dict[str, Any]:
        """Generate and store draft share kits for human approval; never sends email."""
        created: list[Dict[str, Any]] = []
        for episode_id in episode_ids:
            try:
                kit = self.guest_share_kit(int(episode_id), public_base_url=public_base_url)
            except ValueError:
                continue
            token = secrets.token_urlsafe(12)
            with connect_database(self.db_path) as conn:
                conn.row_factory = __import__("sqlite3").Row
                conn.execute(
                    """INSERT INTO guest_share_kits
                       (episode_id, guest_name, guest_email, share_token, kit_json,
                        email_subject, email_body, status, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', CURRENT_TIMESTAMP)
                       ON CONFLICT(episode_id) DO UPDATE SET
                         guest_name=excluded.guest_name,
                         guest_email=excluded.guest_email,
                         share_token=CASE WHEN guest_share_kits.status='sent'
                           THEN guest_share_kits.share_token ELSE excluded.share_token END,
                         kit_json=excluded.kit_json,
                         email_subject=excluded.email_subject,
                         email_body=excluded.email_body,
                         status=CASE WHEN guest_share_kits.status='sent'
                           THEN 'sent' ELSE 'draft' END,
                         updated_at=CURRENT_TIMESTAMP""",
                    (
                        int(episode_id), kit["guest_name"][:200], kit["guest_email"][:300],
                        token, __import__("json").dumps(kit, ensure_ascii=False),
                        kit["email_subject"], kit["email_body"],
                    ),
                )
                row = conn.execute(
                    """SELECT id, episode_id, guest_name, guest_email, share_token,
                              email_subject, email_body, status, created_at, updated_at
                       FROM guest_share_kits WHERE episode_id = ?""",
                    (int(episode_id),),
                ).fetchone()
                conn.commit()
            if row:
                created.append(dict(row))
        return {"created": created, "count": len(created), "actor": actor}

    def list_guest_share_kits(self, *, limit: int = 50) -> list[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT id, episode_id, guest_name, guest_email, share_token, kit_json,
                          email_subject, email_body, status, approved_by, approved_at,
                          sent_at, outbox_id, created_at, updated_at
                   FROM guest_share_kits ORDER BY updated_at DESC, id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
        kits = []
        for row in rows:
            item = dict(row)
            try:
                item["kit"] = __import__("json").loads(item.pop("kit_json") or "{}")
            except ValueError:
                item["kit"] = {}
            kits.append(item)
        return kits

    @staticmethod
    def _parse_date(value: Any) -> Optional[datetime]:
        text = _text(value)
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
