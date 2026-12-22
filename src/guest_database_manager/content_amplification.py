"""Safe, evidence-led content amplification opportunities.

The engine watches verified reach evidence, identifies episodes worth pushing,
and prepares platform-specific drafts with tracked links. It never publishes,
schedules, contacts a guest, or buys reach on its own.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from html import escape as html_escape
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

from PIL import ImageDraw

from guest_database_manager.db_connection import connect_database
from guest_database_manager.episode_planner import build_episode_copy_assist
from guest_database_manager.podcast_insights import PodcastInsights
from guest_database_manager.media_packs import caption_limit, media_pack, media_pack_brief
from guest_database_manager.publish_reliability import (
    MAX_PUBLISH_ATTEMPTS,
    classify_publish_error,
    fit_platform_text,
    is_retryable_failure,
    max_attempts_for_failure,
    next_retry_at,
)
from guest_database_manager.social_artwork import (
    PLATFORM_SIZES,
    THEMES,
    carousel_specs,
    reflection_question,
    render_card_png,
    render_carousel_pngs,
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
from guest_database_manager.social_text import clean_post_text, plain_line


def _text(value: Any) -> str:
    return str(value or "").strip()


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
    """Remove guest suffixes, "Guest:" prefixes and show branding from a title."""
    value = plain_line(title) or "Mirror Talk"
    if guest_raw:
        escaped = re.escape(guest_raw)
        value = re.sub(rf"\s*[\(\[]\s*(?:with\s+)?{escaped}\s*[\)\]]\s*$", "", value, flags=re.I)
        value = re.sub(rf"\s*[-–—:|]?\s*with\s+{escaped}\s*$", "", value, flags=re.I)
        value = re.sub(rf"^{escaped}\s*[:\-–—]\s*", "", value, flags=re.I)
    value = re.sub(r"\s*[|·–—]\s*Mirror Talk.*$", "", value, flags=re.I)
    value = re.sub(r"\s+", " ", value).strip(" -–—:|,")
    return value or plain_line(title) or "Mirror Talk"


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
    return value, ""


def _split_sentences(text: str) -> list[str]:
    """Split plain text into complete, readable sentences."""
    sentences: list[str] = []
    pattern = r"""(?<=[.!?])\s+(?=[A-Z0-9'‘“"£$])"""
    for raw in re.split(pattern, plain_line(text)):
        sentence = re.sub(r"\s+", " ", raw).strip()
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
        if _BOILERPLATE_BLOCK_RE.match(block):
            break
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
) -> list[str]:
    """Return up to ``needed`` distinct, complete key ideas for carousel slides."""
    candidates: list[tuple[int, int, str]] = []

    def add(value: str, order: int) -> None:
        text = _polish_key_point(value)
        if len(text) < 26 or len(text) > 245:
            return
        key = text.casefold()
        if key == title.casefold() or key in title.casefold() and len(key) > len(title) * 0.8:
            return
        if any(existing[2].casefold() == key for existing in candidates):
            return
        candidates.append((_insight_score(text), order, text))

    for index, sentence in enumerate(editorial):
        add(sentence, index)
    next_order = len(editorial)
    for bullet in _bullet_points(raw_description):
        add(_polish_bullet(bullet), next_order)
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
                           rss_artwork_url
                    FROM episodes WHERE id IN ({placeholders})""",
                episode_ids,
            ).fetchall()
        return {int(row["id"]): dict(row) for row in rows}

    def episode_record(self, episode_id: int) -> Optional[Dict[str, Any]]:
        return self._episode_records([int(episode_id)]).get(int(episode_id))

    @staticmethod
    def episode_destination(record: Dict[str, Any]) -> str:
        return (
            _text(record.get("public_episode_url"))
            or _text(record.get("show_notes_url"))
            or "https://mirrortalkpodcast.com/listen/"
        )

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
        ) or "Mirror Talk"
        guest_raw = plain_line(record.get("guest_name"))
        is_series = self._is_series_guest(guest_raw)
        guest = "" if is_series else guest_raw
        title = _clean_episode_title(raw_title, guest_raw)
        cover_hook, cover_subtitle = _split_cover_title(title)
        category = plain_line(record.get("category"))
        topic = plain_line(record.get("topic"))
        editorial = _editorial_sentences(record.get("published_description"))
        if not editorial and topic and topic.casefold() != title.casefold():
            editorial = _split_sentences(topic)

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
            story = "A slower, more honest conversation about the things that shape us."
        story = _polish_sentence(story)

        # A complete, polished transcript quote remains a nice supporting line
        # for the SVG card; carousel slides use one key idea per image.
        quote_is_verbatim = False
        quote_text = ""
        if raw_quote:
            candidate = _polish_sentence(raw_quote).strip().strip("“”\"'")
            words = candidate.split()
            if (
                re.search(r"""[.!?][”"']?$""", candidate)
                and 6 <= len(words) <= 34
                and 30 <= len(candidate) <= 210
                and not _BOILERPLATE_SENTENCE_RE.search(candidate)
            ):
                quote_text = candidate
                quote_is_verbatim = True
        key_points = _key_points(
            editorial, record.get("published_description"), copy_assist,
            title=title, guest_raw=guest_raw, needed=3,
        )
        if not quote_text:
            quote_text = next(
                (point for point in key_points if point.casefold() not in story.casefold()),
                key_points[0],
            )
        reflection = reflection_question(category, " ".join([title, topic, category, story] + key_points))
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
        webhook_configured = ContentAmplification.publishing_webhook_configured()
        bundle_configured = ContentAmplification.bundle_social_configured()
        return {
            "enabled": enabled,
            "allowed_platforms": platforms,
            "min_score": max(0, min(100, min_score)),
            "daily_limit": max(1, min(10, daily_limit)),
            "pack_mode": pack_mode,
            "cooldown_days": max(1, min(365, cooldown_days)),
            "webhook_configured": webhook_configured,
            "bundle_social_configured": bundle_configured,
            "publishing_configured": webhook_configured or bundle_configured,
        }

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
        preferred = self._preferred_arm(name)
        if preferred in arms and digest % 100 < 85:
            return preferred
        return arms[digest % len(arms)]

    def assign_experiment_arms(
        self, episode_id: int, cycle_date: Optional[str] = None,
        *, timing_experiment: Optional[bool] = None,
    ) -> Dict[str, str]:
        day = cycle_date or datetime.now(timezone.utc).date().isoformat()
        copy_arm = self._choose_arm("copy_arm", EXPERIMENT_COPY_ARMS, int(episode_id), day)
        art_arm = self._choose_arm("art_arm", EXPERIMENT_ART_ARMS, int(episode_id), day)
        timing_enabled = (
            self._timing_experiment_enabled() if timing_experiment is None
            else bool(timing_experiment)
        )
        timing_arm = (
            self._choose_arm("timing_arm", EXPERIMENT_TIMING_ARMS, int(episode_id), day)
            if timing_enabled else "immediate"
        )
        cta_arm = self._choose_arm("cta_arm", EXPERIMENT_CTA_ARMS, int(episode_id), day)
        return {
            "copy_arm": copy_arm,
            "art_arm": art_arm,
            "timing_arm": timing_arm,
            "cta_arm": cta_arm,
            "experiment_arm": f"copy:{copy_arm}|art:{art_arm}|timing:{timing_arm}|cta:{cta_arm}",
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
        if not pack_mode:
            return self._queue_auto_publish_legacy(
                opportunities, allowed_platforms=allowed, min_score=min_score, daily_limit=daily_limit
            )
        now = datetime.now(timezone.utc)
        today = now.date().isoformat()
        cutoff = (now - timedelta(days=max(1, int(cooldown_days)))).strftime("%Y-%m-%d %H:%M:%S")
        queued = 0
        skipped = 0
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
                        episode_id, today, timing_experiment=timing_enabled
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
                    pending.append((platform, text, tracked_link, key))
                if not pending:
                    continue
                is_new_pack = episode_id not in started_today
                if is_new_pack and remaining_packs <= 0:
                    skipped += len(pending)
                    continue
                scheduled_for: Optional[str] = None
                if timing_enabled:
                    moment = now + timedelta(minutes=5)
                    if arms.get("timing_arm") == "morning":
                        morning = now.replace(hour=13, minute=0, second=0, microsecond=0)
                        if morning > now:
                            moment = morning
                    scheduled_for = moment.strftime("%Y-%m-%d %H:%M:%S")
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
                    else:
                        skipped += 1
                if created_here and is_new_pack:
                    started_today.add(episode_id)
                    remaining_packs = max(0, remaining_packs - 1)
            conn.commit()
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
        claimed: list[Dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT * FROM amplification_posts
                   WHERE status = 'queued'
                     AND (next_attempt_at IS NULL OR next_attempt_at <= CURRENT_TIMESTAMP)
                     AND (scheduled_for IS NULL OR scheduled_for <= CURRENT_TIMESTAMP)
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
                     AND (next_attempt_at IS NULL OR next_attempt_at <= CURRENT_TIMESTAMP)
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
                     AND (d.next_attempt_at IS NULL OR d.next_attempt_at <= CURRENT_TIMESTAMP)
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

    def release_holds(self, platform: str) -> int:
        """Make held posts due immediately once the platform reconnects."""
        def write() -> int:
            with connect_database(self.db_path) as conn:
                cursor = conn.execute(
                    """UPDATE amplification_posts
                       SET next_attempt_at = NULL, last_error = '',
                           provider_status = CASE WHEN provider_status = 'HELD' THEN '' ELSE provider_status END
                       WHERE platform = ? AND status = 'queued'
                         AND (provider_status = 'HELD' OR last_error LIKE 'Holding %')""",
                    (_text(platform).lower(),),
                )
                conn.commit()
                return int(cursor.rowcount or 0)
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
                    requeued.append({
                        "id": post_id,
                        "episode_id": int(row["episode_id"]),
                        "platform": platform,
                    })
                else:
                    skipped.append({"id": post_id, "reason": "Post was no longer failed."})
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
                          scheduled_for, copy_arm, art_arm, timing_arm, cta_arm, experiment_arm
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
        guest_raw = plain_line(guest_name)
        guest_key = " ".join(re.sub(r"[^a-z0-9 ]+", " ", guest_raw.casefold()).split())
        is_series = guest_key in cls.SERIES_GUEST_LABELS
        guest = "" if is_series else guest_raw
        title = plain_line(title) or "Mirror Talk"
        category = plain_line(category)
        summary = plain_line(copy_assist.get("summary"))
        social = plain_line(copy_assist.get("social_caption"))
        quote = plain_line(copy_assist.get("quote_pull"))
        description = plain_line(episode.get("published_description") or episode.get("topic"))

        def clean_sentence(value: str, limit: int = 220) -> str:
            value = re.sub(r"^new on mirror talk:\s*", "", value, flags=re.I).strip()
            value = re.sub(rf"^{re.escape(guest_raw)}\s+joins us\s+(to\s+)?", "", value, flags=re.I)
            value = value.replace("Confessions Series joins us to ", "This Confessions Series episode explores ")
            value = re.sub(r"\s+", " ", value).strip()
            if len(value) > limit:
                value = value[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;") + "…"
            return value

        editorial = _editorial_sentences(episode.get("published_description"))
        quote_clean = _polish_sentence(quote).strip("“”\"'")
        quote_valid = bool(
            quote_clean
            and re.search(r"""[.!?][”"']?$""", quote_clean)
            and 6 <= len(quote_clean.split()) <= 34
            and not _BOILERPLATE_SENTENCE_RE.search(quote_clean)
        )
        if quote_valid:
            hook_source = quote_clean
        elif editorial:
            hook_source = editorial[0]
        else:
            hook_source = description or social or summary or title
        hook = clean_sentence(hook_source, 210)
        if is_series:
            body = ""
        elif editorial:
            remaining = [
                sentence for sentence in editorial
                if sentence.casefold() not in hook.casefold()
                and hook.casefold() not in sentence.casefold()
            ]
            body = clean_sentence(_trim_story_chars(remaining or editorial, 260), 260)
        else:
            body = clean_sentence(social or summary or description, 240)
        if body.casefold() == hook.casefold():
            body = ""
        body = re.sub(rf"^{re.escape(title)}[.!:]?\s*", "", body, flags=re.I)
        if body.casefold().startswith(title[:40].casefold()) and ". " in body:
            body = body.split(". ", 1)[1]
        body = re.sub(r"\bexplores explore\b", "explores", body)
        body = re.sub(r"\s+", " ", body).strip()
        if not body:
            body = "A slower, more honest conversation about the things that shape us."

        category_label = _text(category)
        category_tag = "#" + "".join(part for part in category_label.title() if part.isalnum()) if category_label else ""
        base_tags = ["#MirrorTalk"]
        if category_tag:
            base_tags.append(category_tag)
        base_tags.append("#SoulfulConversations")
        if is_series:
            series_tag = "#" + "".join(part for part in guest_raw.title() if part.isalnum())
            if series_tag and series_tag not in base_tags:
                base_tags.append(series_tag)
        theme_tags = {
            "healing": "#Healing", "spirituality": "#FaithAndGrowth", "relationships": "#Relationships",
            "personal development": "#PersonalGrowth", "leadership": "#Leadership",
            "entrepreneurship": "#Entrepreneurship", "health": "#Wellbeing",
        }
        if category_label.casefold() in theme_tags and theme_tags[category_label.casefold()] not in base_tags:
            base_tags.append(theme_tags[category_label.casefold()])

        def hashtags(limit: int) -> str:
            return " ".join(base_tags[:limit])

        series_line = f"A {guest_raw} episode of Mirror Talk." if is_series else (f"with {guest}" if guest else "")
        guest_line = "" if is_series else (f"With {guest}." if guest else "")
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

        instagram_cta = (
            "🎧 Listen to the full conversation and subscribe for episode alerts — link in bio."
            if subscribe_cta else "🎧 Listen to the full conversation — link in bio."
        )
        instagram_parts = [f"“{hook}”" if hook and not hook.startswith("“") else hook]
        identity_line = series_line if is_series else guest_line
        if identity_line:
            instagram_parts.append(identity_line)
        if body:
            instagram_parts.append(body)
        instagram_parts.append(instagram_cta)
        instagram = "\n\n".join(part for part in instagram_parts if part) + f"\n\n{hashtags(4)}"

        tiktok_cta = (
            "Listen + subscribe for episode alerts — link in bio."
            if subscribe_cta else "Full conversation — link in bio."
        )
        tiktok_parts = [hook, guest_line or series_line, tiktok_cta]
        tiktok = "\n\n".join(part for part in tiktok_parts if part) + f"\n\n{hashtags(3)}"

        identity_line = series_line if is_series else guest_line
        linkedin_body = body or (
            f"A grounded conversation about {category_label.lower() if category_label else 'the human questions behind the work'}."
        )
        linkedin_cta = (
            f"If this topic is close to your work, listen here and subscribe for episode alerts: {link_linkedin}"
            if subscribe_cta else f"If this topic is close to your work, listen here: {link_linkedin}"
        )
        linkedin = (
            f"{hook}\n\n"
            + (f"{identity_line}\n\n" if identity_line else "")
            + f"{linkedin_body}\n\n"
            f"{linkedin_cta}\n\n"
            f"{hashtags(3)}"
        )
        facebook_cta = (
            f"Listen and subscribe for episode alerts: {link_facebook}"
            if subscribe_cta else f"Listen here: {link_facebook}"
        )
        facebook_parts = [hook, series_line or guest_line, body, facebook_cta]
        facebook = "\n\n".join(part for part in facebook_parts if part) + f"\n\n{hashtags(3)}"
        threads_cta = (
            f"Listen + subscribe for episode alerts: {link_threads}"
            if subscribe_cta else f"Listen: {link_threads}"
        )
        threads_parts = [hook, series_line or guest_line, body[:160] if body else "", threads_cta]
        threads = "\n\n".join(part for part in threads_parts if part) + f"\n\n{hashtags(2)}"
        bluesky_suffix = (
            f" Listen + subscribe for alerts: {link_bluesky} #MirrorTalk"
            if subscribe_cta else f" Listen: {link_bluesky} #MirrorTalk"
        )
        bluesky_prefix = " ".join(f"{hook} {series_line or guest_line} {body[:70] if body else ''}".split())
        bluesky = (bluesky_prefix[: max(0, 300 - len(bluesky_suffix))].rstrip() + bluesky_suffix)[:300]
        x_suffix = (
            f" Listen + subscribe for alerts: {link_x}"
            if subscribe_cta else f" Listen: {link_x}"
        )
        x_thread = (hook[: max(0, 280 - len(x_suffix))].rstrip() + x_suffix)[:280]
        youtube_cta = (
            f"Listen or watch, and subscribe for episode alerts: {link_youtube}"
            if subscribe_cta else f"Listen or watch: {link_youtube}"
        )
        youtube = (
            f"{title}\n\n"
            f"{body or summary or hook}\n\n"
            f"{series_line + ' ' if series_line else ''}"
            f"{youtube_cta}\n\n"
            "Mirror Talk: Soulful Conversations explores faith, resilience, purpose, relationships, "
            "healing, and personal growth through honest, human conversations."
        )
        newsletter_cta = (
            f"Listen and subscribe for episode alerts: {link_newsletter}"
            if subscribe_cta else f"Listen: {link_newsletter}"
        )
        newsletter = (
            f"{hook}\n\n"
            f"{body or summary}\n\n"
            f"{newsletter_cta}"
        )
        wordpress_cta = (
            f"Listen to the full conversation with {guest or 'our guest'} and subscribe for episode alerts: {link_wordpress}"
            if subscribe_cta else f"Listen to the full conversation with {guest or 'our guest'}: {link_wordpress}"
        )
        wordpress = (
            f"{hook}\n\n"
            f"{body or summary}\n\n"
            f"{series_line + ' ' if series_line else ''}"
            f"{wordpress_cta}"
        ).strip()
        pinterest_cta = (
            f"Save this pin and subscribe for episode alerts. Listen: {link_pinterest}"
            if subscribe_cta else f"Save this pin and listen to the full conversation: {link_pinterest}"
        )
        pinterest = (
            f"{hook}\n\n"
            f"{series_line + ' ' if series_line else ''}{guest_line + ' ' if guest_line else ''}"
            f"{body or summary}\n\n"
            f"{pinterest_cta}\n\n"
            f"{hashtags(3)}"
        ).strip()[:500]
        tumblr_cta = (
            f"Listen and subscribe for episode alerts: {link_tumblr}"
            if subscribe_cta else f"Listen to the full conversation: {link_tumblr}"
        )
        tumblr = (
            f"{hook}\n\n"
            f"{body or summary}\n\n"
            f"{series_line + ' ' if series_line else ''}"
            f"{tumblr_cta}\n\n"
            f"{hashtags(3)}"
        ).strip()
        mastodon_cta = (
            f"Listen + subscribe: {link_mastodon}"
            if subscribe_cta else f"Listen: {link_mastodon}"
        )
        mastodon = (
            f"{hook}\n\n"
            f"{series_line + ' ' if series_line else ''}{guest_line + ' ' if guest_line else ''}"
            f"{body or summary}\n\n"
            f"{mastodon_cta}\n\n"
            f"{hashtags(3)}"
        ).strip()
        reddit = (
            f"{title}\n\n"
            f"{body or summary}\n\n"
            f"{series_line + ' ' if series_line else ''}"
            f"Listen to the full conversation: {link_reddit}"
        ).strip()
        medium = (
            f"{title}\n\n"
            f"{series_line + ' ' if series_line else ''}"
            f"{body or summary}\n\n"
            f"Listen to the full conversation: {link_medium}"
        ).strip()
        substack = (
            f"{hook}\n\n"
            f"{body or summary}\n\n"
            f"{series_line + ' ' if series_line else ''}"
            f"Listen and subscribe: {link_substack}"
        ).strip()
        flipboard = (
            f"{hook}\n\n"
            f"{(body or summary)[:180]}\n\n"
            f"Flip and listen: {link_flipboard}\n\n"
            f"{hashtags(2)}"
        ).strip()
        telegram = (
            f"{hook}\n\n"
            f"{body or summary}\n\n"
            f"Listen: {link_telegram}\n\n"
            f"{hashtags(2)}"
        ).strip()
        discord = (
            f"{title}\n\n"
            f"{body or summary}\n\n"
            f"Join the conversation and listen: {link_discord}"
        ).strip()
        guest_kit = (
            f"Guest co-promotion kit for {guest or guest_raw or 'our guest'}:\n\n"
            f"Short caption: {instagram.split('🎧')[0].strip()}\n\n"
            f"Newsletter blurb: {newsletter}\n\n"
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
            text = clean_post_text(value)
            limit = caption_limit(platform)
            if limit:
                text = text[:limit].rstrip()
            cleaned[platform] = text.strip()
        return cleaned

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
            release_date = self._parse_date(item.get("release_date"))
            age_days = max(0, (now - release_date).days) if release_date else None
            measured = item.get("measurement_status") == "measured" and item.get("activity") is not None
            activity = float(item.get("activity") or 0) if measured else None
            category = plain_line(item.get("category") or record.get("category"))
            category_median = float(category_medians.get(category) or global_median or 0)
            relative = (activity / category_median) if activity is not None and category_median else None
            providers = len(item.get("providers") or [])
            guest_name = plain_line(record.get("guest_name"))
            title = _clean_episode_title(
                item.get("title") or record.get("published_title") or record.get("episode_title") or "",
                guest_name,
            )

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
                "tracked_links": tracked_links,
                "clicks": click_by_platform,
                "click_total": sum(click_by_platform.values()),
                "drafts": cta_variants["listen_only"],
                "cta_variants": cta_variants,
            })
        opportunities.sort(key=lambda item: (-item["score"], item["title"]))
        return {
            "generated_at": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "mode": "advisory_human_approved",
            "guardrails": {
                "publishes_automatically": False,
                "schedules_posts_automatically": False,
                "contacts_guests_automatically": False,
                "buys_reach": False,
                "requires_human_approval": True,
            },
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
            or "https://guest-processing-production.up.railway.app"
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
