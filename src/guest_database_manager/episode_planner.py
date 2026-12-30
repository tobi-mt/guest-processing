"""Episode import and recommendation helpers for podcast operations."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import StringIO
from typing import Any, Dict, Iterable, List

from guest_database_manager.production_governance import (
    FLAGSHIP_HOUR,
    FLAGSHIP_MINUTE,
    FLAGSHIP_WEEKDAY,
    classify_focus,
    flagship_eligibility,
)
from guest_database_manager.openai_scheduling_copilot import build_month_context
from guest_database_manager.social_copy_quality import (
    clean_episode_title,
    display_guest_name,
)
from guest_database_manager.social_text import clean_post_text, plain_line


RECOMMENDATION_HORIZON_WEEKS = 12


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _slug_words(value: str) -> list[str]:
    """Return meaningful title-case words from a text field."""
    words = [part.strip(" ,.-") for part in _clean_text(value).split()]
    return [word for word in words if word]


def _transcript_sentences(episode: Dict[str, Any], limit: int = 3) -> list[str]:
    """Extract a few grounded transcript sentences for drafting help."""
    transcript = _clean_text(episode.get("transcript_text"))
    if not transcript:
        return []
    sentences = [part.strip() for part in transcript.replace("\n", " ").split(".") if part.strip()]
    return [sentence for sentence in sentences if len(sentence.split()) >= 6][:limit]


def _guest_research_payload(value: Any) -> Dict[str, Any]:
    """Parse guest research JSON or dicts into a stable payload."""
    if isinstance(value, dict):
        return value
    text = _clean_text(value)
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _topic_like_text(value: str, guest_name: str) -> str:
    """Return topic text only when it carries more meaning than names/shells."""
    text = clean_episode_title(value, guest_name)
    if not text:
        return ""
    guest = plain_line(guest_name)
    text_words = {word.casefold() for word in _slug_words(text)}
    guest_words = {word.casefold() for word in _slug_words(guest)}
    if not text_words:
        return ""
    if guest_words and len(text_words - guest_words) < 2:
        return ""
    return text


def _parse_legacy_date(value: str) -> str:
    text = _clean_text(value)
    if not text:
        return ""

    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text


def _normalize_row(row: Dict[str, Any]) -> Dict[str, str]:
    normalized: Dict[str, str] = {}
    for key, value in row.items():
        header = _clean_text(key)
        if not header:
            continue
        normalized[header] = _clean_text(value)
    return normalized


def _row_value(row: Dict[str, str], *headers: str) -> str:
    """Return the first populated CSV field matching a supported header.

    Legacy exports are not consistent about header capitalization, so date
    fields must not depend on one exact spelling.
    """
    wanted = {header.casefold() for header in headers}
    for header, value in row.items():
        if header.casefold() in wanted and _clean_text(value):
            return _clean_text(value)
    return ""


def _map_queue_status_to_production_status(status: str) -> str:
    normalized = _clean_text(status).lower()
    if normalized in {"processing", "restoring"}:
        return "editing"
    if normalized:
        return "recorded"
    return "ready"


def _infer_promotion_status(
    *,
    source_type: str,
    production_status: str,
    website: str,
    guest_email: str,
    topic: str,
    category: str,
) -> str:
    """Infer whether an episode is likely promotion-ready."""
    if source_type == "released_archive":
        return "released"

    if production_status in {"editing", "idea"}:
        return "needs_assets"

    metadata_ready = all([guest_email, topic or category])
    if production_status == "ready" and metadata_ready:
        return "ready"

    if website and metadata_ready:
        return "ready"

    return "needs_assets"


def _detect_source_type(filename: str) -> str:
    lowered = filename.lower()
    if "not yet released" in lowered:
        return "release_queue"
    return "released_archive"


def _infer_release_status(*, release_date: str, source_type: str, reference: datetime) -> str:
    """Decide whether an imported episode is already released or still scheduled."""
    parsed_release = _parse_episode_date(release_date)
    if not parsed_release:
        return "unplanned"
    if parsed_release.date() > reference.date():
        return "scheduled"
    if source_type == "released_archive":
        return "released"
    return "scheduled"


def parse_episode_import_csv(content: bytes, filename: str, *, reference: datetime | None = None) -> List[Dict[str, Any]]:
    """Convert a legacy episode CSV into normalized episode records."""
    text = content.decode("utf-8-sig")
    reader = csv.DictReader(StringIO(text))
    source_type = _detect_source_type(filename)
    reference = reference or datetime.now()
    episodes: List[Dict[str, Any]] = []

    for raw_row in reader:
        row = _normalize_row(raw_row)
        guest_name = row.get("Name") or row.get("Names") or ""
        topic = row.get("Topic", "")
        category = row.get("Category", "")
        release_date = _parse_legacy_date(row.get("Release Date", ""))
        interview_date = _parse_legacy_date(
            _row_value(row, "Interview Date", "Interviewed Date")
        )
        recording_date = _parse_legacy_date(
            _row_value(row, "Recording Date", "Record Date")
        )
        # Older exports supplied one date for the interview/recording session.
        # Preserve distinct dates when available, otherwise retain that legacy
        # one-date behavior without leaving the counterpart unexpectedly blank.
        interview_date = interview_date or recording_date
        recording_date = recording_date or interview_date
        legacy_episode_number = row.get("Episode Number") or row.get("") or ""
        riverside_status = row.get("Riverside FM Status", "")
        release_status = _infer_release_status(
            release_date=release_date,
            source_type=source_type,
            reference=reference,
        )
        production_status = (
            "released"
            if release_status == "released"
            else "ready"
            if release_status == "scheduled"
            else _map_queue_status_to_production_status(riverside_status)
        )
        promotion_status = _infer_promotion_status(
            source_type=source_type,
            production_status=production_status,
            website=row.get("Website", ""),
            guest_email=row.get("Email", ""),
            topic=topic,
            category=category,
        )

        if not guest_name and not topic:
            continue

        episodes.append(
            {
                "guest_name": guest_name,
                "guest_email": row.get("Email", ""),
                "website": row.get("Website", ""),
                "episode_title": topic or guest_name,
                "topic": topic,
                "category": category,
                "interview_date": interview_date,
                "recording_date": recording_date,
                "release_date": release_date,
                "release_status": release_status,
                "production_status": production_status,
                "promotion_status": promotion_status,
                "priority_score": 0,
                "recommendation_reason": "",
                "legacy_episode_number": legacy_episode_number,
                "riverside_status": riverside_status,
                "source_file_name": filename,
                "source_type": source_type,
                "notes": "",
            }
        )

    return episodes


def next_release_slot(reference: datetime) -> datetime:
    """Return the next governed Tuesday 05:00 flagship audio slot."""
    candidate = reference.replace(hour=FLAGSHIP_HOUR, minute=FLAGSHIP_MINUTE, second=0, microsecond=0)
    days_until_release = (FLAGSHIP_WEEKDAY - candidate.weekday()) % 7
    candidate = candidate + timedelta(days=days_until_release)
    # Monday 12:00 is the production lock, 17 hours before Tuesday audio.
    if candidate - reference < timedelta(hours=17):
        candidate += timedelta(days=7)
    return candidate


EDITORIAL_PILLARS = {
    "Heal": {"keywords": ("trauma", "heal", "nervous system", "shame", "grief", "attachment", "addiction", "anxiety", "forgive")},
    "Become": {"keywords": ("belief", "identity", "confidence", "procrastination", "discipline", "self-sabotage", "authentic", "potential", "mindset", "reinvention")},
    "Love": {"keywords": ("relationship", "attachment", "intimacy", "communication", "loneliness", "boundary", "betrayal", "family", "father", "mother", "friendship", "masculinity")},
    "Purpose": {"keywords": ("purpose", "meaning", "fulfil", "fulfill", "calling", "faith", "spiritual", "legacy", "surrender", "consciousness", "success")},
    "Lead": {"keywords": ("leader", "leadership", "ceo", "founder", "entrepreneur", "burnout", "integrity", "power", "organisation", "organization")},
}


def _pillar_guardrail(pillar: str) -> str:
    if pillar in {"Heal", "Become"}:
        return "Heal + Become: 5–7 of 12 flagships"
    if pillar in {"Love", "Purpose"}:
        return "Love + Purpose: 3–5 of 12 flagships"
    return "Lead: 1–2 of 12 flagships; human story required"


def build_editorial_fit(episode: Dict[str, Any]) -> Dict[str, Any]:
    """Classify an episode against the evidence-backed Mirror Talk pillars."""
    research = _guest_research_payload(episode.get("guest_research"))
    likely_topics = research.get("likely_topics")
    if not isinstance(likely_topics, list):
        likely_topics = []
    classification_source = dict(episode)
    classification_source["background"] = _clean_text(research.get("summary"))
    classification_source["passionate_topics"] = " ".join(str(item) for item in likely_topics)
    classification = classify_focus(classification_source)
    pillar = classification["primary_pillar"].title()
    if not pillar:
        return {"pillar": "Unclassified", "pillars": [], "twelve_release_guardrail": "classification required", "matched_keywords": [], "alignment": "review", "score_adjustment": -18, "reason": "No clear Heal, Become, Love, Purpose, or Lead promise is visible yet."}
    matches = classification["matched_keywords"]
    secondary = classification["secondary_pillar"].title()
    matched_pillars = [item for item in (pillar, secondary) if item]
    explicit = classification["source"] == "human"
    adjustment = 10 if explicit else min(10, 4 + max(0, len(matches) - 1) * 2)
    reason = f"Human-classified as {pillar}." if explicit else f"Fits the {pillar} pillar through {', '.join(matches[:3])}."
    return {"pillar": pillar, "pillars": matched_pillars, "twelve_release_guardrail": _pillar_guardrail(pillar), "matched_keywords": matches, "alignment": "confirmed" if explicit else classification["confidence"], "classification_source": classification["source"], "score_adjustment": adjustment, "reason": reason}


def _reserved_release_slots(episodes: Iterable[Dict[str, Any]], *, reference: datetime) -> set[str]:
    """Collect future scheduled release days that should reserve recommendation slots."""
    reserved: set[str] = set()
    for episode in episodes:
        if _clean_text(episode.get("release_status")).lower() != "scheduled":
            continue
        scheduled_release = _parse_episode_date(episode.get("release_date"))
        if not scheduled_release or scheduled_release < reference:
            continue
        reserved.add(scheduled_release.date().isoformat())
    return reserved


def _episode_identity_text(value: Any) -> str:
    """Normalize episode identity text for duplicate recommendation suppression."""
    return re.sub(r"\s+", " ", _clean_text(value).casefold()).strip()


def _episode_release_identity_keys(episode: Dict[str, Any]) -> set[tuple[str, str, str]]:
    """Return stable-ish guest/title keys that identify the same release."""
    guest = _episode_identity_text(episode.get("guest_name"))
    email = _episode_identity_text(episode.get("guest_email"))
    title = _episode_identity_text(episode.get("episode_title"))
    topic = _episode_identity_text(episode.get("topic"))
    source = _episode_identity_text(episode.get("source_file_name"))
    legacy_number = _episode_identity_text(episode.get("legacy_episode_number"))

    keys: set[tuple[str, str, str]] = set()
    if legacy_number:
        keys.add(("legacy", legacy_number, ""))
    if guest and title:
        keys.add(("guest_title", guest, title))
    if guest and topic:
        keys.add(("guest_topic", guest, topic))
    if email and title:
        keys.add(("email_title", email, title))
    if source and guest and title:
        keys.add(("source_guest_title", source, f"{guest}|{title}"))
    return keys


def _build_non_queue_identity_keys(episodes: Iterable[Dict[str, Any]]) -> set[tuple[str, str, str]]:
    """Collect identities already represented by released or scheduled records."""
    keys: set[tuple[str, str, str]] = set()
    for episode in episodes:
        release_status = _clean_text(episode.get("release_status")).lower()
        if release_status not in {"released", "scheduled"}:
            continue
        keys.update(_episode_release_identity_keys(episode))
    return keys


def _is_duplicate_of_released_or_scheduled(
    episode: Dict[str, Any],
    non_queue_identity_keys: set[tuple[str, str, str]],
) -> bool:
    """Return whether an open queue row is already represented by a non-queue release."""
    if not non_queue_identity_keys:
        return False
    return bool(_episode_release_identity_keys(episode) & non_queue_identity_keys)


def _next_available_release_slot(reference: datetime, reserved_slots: set[str]) -> datetime:
    """Return the next recommendation slot whose day is not already reserved."""
    slot = next_release_slot(reference)
    while slot.date().isoformat() in reserved_slots:
        slot = next_release_slot(slot + timedelta(seconds=1))
    return slot


@dataclass
class RecommendationContext:
    released_history: List[Dict[str, Any]]
    queue: List[Dict[str, Any]]
    reference: datetime


def _parse_episode_date(value: Any) -> datetime | None:
    text = _clean_text(value)
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


SEASONAL_THEME_KEYWORDS: Dict[int, tuple[str, ...]] = {
    1: ("purpose", "new", "begin", "habit", "goal", "vision", "intentional"),
    2: ("relationship", "love", "marriage", "friendship", "connection", "family"),
    3: ("mental", "healing", "anxiety", "renewal", "spring", "mindset"),
    4: ("growth", "leadership", "career", "business", "purpose", "faith"),
    5: ("family", "mother", "parent", "home", "community", "care"),
    6: ("men", "father", "summer", "freedom", "health", "wellness"),
    7: ("rest", "travel", "adventure", "joy", "wellness", "lifestyle"),
    8: ("school", "discipline", "focus", "productivity", "career", "learning"),
    9: ("identity", "change", "courage", "resilience", "purpose", "business"),
    10: ("story", "transformation", "healing", "mindset", "mental", "faith"),
    11: ("gratitude", "giving", "service", "finance", "legacy", "impact"),
    12: ("reflection", "family", "hope", "faith", "joy", "year"),
}


def _month_theme_score(episode: Dict[str, Any], slot_date: datetime) -> tuple[float, str, List[str]]:
    """Score how well an episode fits the seasonal mood of the month."""
    topic = _clean_text(episode.get("topic")).lower()
    title = _clean_text(episode.get("episode_title")).lower()
    category = _clean_text(episode.get("category")).lower()
    notes = _clean_text(episode.get("notes")).lower()
    recommendation_reason = _clean_text(episode.get("recommendation_reason")).lower()
    guest_research = _guest_research_payload(episode.get("guest_research"))
    timing_advice = guest_research.get("release_timing_recommendation")
    timing_advice = timing_advice if isinstance(timing_advice, dict) else {}
    preferred_windows = timing_advice.get("recommended_windows")
    preferred_windows = preferred_windows if isinstance(preferred_windows, list) else []
    saved_window = next(
        (
            item for item in preferred_windows
            if isinstance(item, dict)
            and _clean_text(item.get("month")) == str(slot_date.month)
            and _clean_text(item.get("year")) == str(slot_date.year)
        ),
        None,
    )
    research_topics = " ".join(
        _clean_text(item).lower()
        for item in guest_research.get("likely_topics", [])
        if _clean_text(item)
    )
    research_signals = " ".join(
        _clean_text(item).lower()
        for item in guest_research.get("timely_signals", [])
        if _clean_text(item)
    )
    haystack = " ".join([title, topic, category, notes, recommendation_reason, research_topics, research_signals])
    month_context = build_month_context(slot_date)
    context_phrases = [
        _clean_text(month_context.get("theme")),
        *[_clean_text(item) for item in month_context.get("timely_signals", [])],
        *[_clean_text(item) for item in month_context.get("observances", [])],
        *[_clean_text(item) for item in month_context.get("christian_moments", [])],
    ]
    context_stopwords = {
        "after", "awareness", "centered", "conversation", "depth", "into", "meaningful",
        "month", "momentum", "season", "seasonal", "stories", "through", "transition",
    }
    context_keywords = {
        token
        for phrase in context_phrases
        for token in re.findall(r"[a-z0-9']+", phrase.casefold())
        if len(token) >= 4 and token not in context_stopwords
    }
    keywords = tuple(dict.fromkeys((*SEASONAL_THEME_KEYWORDS.get(slot_date.month, ()), *sorted(context_keywords))))
    matched = [keyword for keyword in keywords if re.search(rf"\b{re.escape(keyword)}\b", haystack)]
    if saved_window:
        saved_signals = [
            _clean_text(item) for item in saved_window.get("matched_signals", []) if _clean_text(item)
        ]
        return (
            min(18.0, 10.0 + float(len(saved_signals) * 2)),
            f"matches the saved guest-research release window for {slot_date.strftime('%B %Y')}",
            saved_signals,
        )
    if not matched:
        return 0.0, "", []
    # One generic keyword is a weak signal. Require multiple independent matches
    # before seasonality can materially outrank freshness or queue readiness.
    match_count = len(set(matched))
    score = min(16.0, 4.0 + float(max(match_count - 1, 0) * 5))
    return score, f"fits the seasonal focus for {slot_date.strftime('%B')}", matched


def _promotion_readiness_score(episode: Dict[str, Any]) -> tuple[float, str]:
    """Reward episodes that already look promotion-ready."""
    promotion_status = _clean_text(episode.get("promotion_status")).lower()
    if promotion_status in {"ready", "released"}:
        return 8.0, "release logistics are already in place"
    if promotion_status == "needs_assets":
        return -10.0, "still needs promo assets before release"
    return -2.0, "promotion readiness is still unclear"


def _is_editorial_reason(reason: str) -> bool:
    """Keep operational logistics from reading like editorial intelligence."""
    normalized = _clean_text(reason).lower()
    if not normalized:
        return False
    operational_phrases = {
        "release logistics are already in place",
        "promotion assets look ready",
        "still needs promo assets before release",
        "promotion readiness is still unclear",
    }
    return normalized not in operational_phrases


def _editorial_readiness_strengths(readiness: Dict[str, Any]) -> List[str]:
    """Filter readiness strengths down to the ones that help tell an editorial why-now."""
    strengths = [str(item).strip() for item in readiness.get("strengths", []) if str(item).strip()]
    return [item for item in strengths if "promotion assets" not in item.lower()]


def build_promotion_readiness(episode: Dict[str, Any]) -> Dict[str, Any]:
    """Return a deterministic promotion-readiness summary from stored episode fields."""
    score = 0
    strengths: list[str] = []
    blockers: list[str] = []

    episode_title = _clean_text(episode.get("episode_title"))
    topic = _clean_text(episode.get("topic"))
    category = _clean_text(episode.get("category"))
    guest_name = _clean_text(episode.get("guest_name"))
    guest_email = _clean_text(episode.get("guest_email"))
    website = _clean_text(episode.get("website"))
    show_notes_url = _clean_text(episode.get("show_notes_url"))
    release_files_url = _clean_text(episode.get("release_files_url"))
    recommendation_reason = _clean_text(episode.get("recommendation_reason"))
    production_status = _clean_text(episode.get("production_status")).lower()
    promotion_status = _clean_text(episode.get("promotion_status")).lower()
    release_status = _clean_text(episode.get("release_status")).lower()

    if release_status == "released":
        if episode_title:
            strengths.append("episode is already published")
        if show_notes_url:
            strengths.append("show notes link is live")
        if release_files_url:
            strengths.append("guest files link is ready")
        if guest_name and guest_email:
            strengths.append("guest follow-up details are complete")
        return {
            "score": 100,
            "label": "Released",
            "strengths": strengths[:4] or ["episode is already published"],
            "blockers": [],
        }

    if episode_title:
        score += 14
        strengths.append("episode title is set")
    else:
        blockers.append("episode title is still missing")

    if topic:
        score += 12
        strengths.append("topic is clearly defined")
    else:
        blockers.append("topic is still missing")

    if category:
        score += 10
        strengths.append("category is assigned")
    else:
        blockers.append("category is still missing")

    if guest_name and guest_email:
        score += 12
        strengths.append("guest details are complete")
    elif guest_name:
        score += 5
        blockers.append("guest email is still missing")
    else:
        blockers.append("guest details are incomplete")

    if website:
        score += 4
    if recommendation_reason:
        score += 4

    if production_status == "ready":
        score += 18
        strengths.append("production is marked ready")
    elif production_status == "editing":
        score += 8
        blockers.append("episode is still in editing")
    elif production_status == "recorded":
        score += 5
        blockers.append("episode is recorded but not marked ready")
    else:
        blockers.append("production stage is still too early")

    if promotion_status in {"ready", "released"}:
        score += 18
        strengths.append("promotion assets are marked ready")
    elif promotion_status == "needs_assets":
        blockers.append("promotion assets are still missing")
    else:
        blockers.append("promotion readiness has not been confirmed")

    if show_notes_url:
        score += 6
        strengths.append("show notes link is ready")
    if release_files_url:
        score += 6
        strengths.append("guest files link is ready")

    score = max(0, min(100, score))
    if score >= 80:
        label = "Ready to publish"
    elif score >= 60:
        label = "Nearly ready"
    elif score >= 40:
        label = "Needs prep"
    else:
        label = "Blocked"

    return {
        "score": score,
        "label": label,
        "strengths": strengths[:4],
        "blockers": blockers[:4],
    }


PRODUCTION_LEAD_DAYS = {
    "ready": 0,
    "editing": 10,
    "recorded": 18,
    "idea": 35,
}


def build_production_readiness_forecast(
    episode: Dict[str, Any], *, reference: datetime, target_release: datetime
) -> Dict[str, Any]:
    """Forecast whether stored production state can plausibly meet a release slot."""
    status = _clean_text(episode.get("production_status")).lower() or "idea"
    lead_days = PRODUCTION_LEAD_DAYS.get(status, 28)
    if _clean_text(episode.get("transcript_text")):
        lead_days = max(0, lead_days - 2)
    if _clean_text(episode.get("show_notes_url")):
        lead_days = max(0, lead_days - 2)
    if _clean_text(episode.get("release_files_url")):
        lead_days = max(0, lead_days - 2)
    if _clean_text(episode.get("promotion_status")).lower() == "needs_assets":
        lead_days += 5
    ready_by = reference + timedelta(days=lead_days)
    buffer_days = (target_release.date() - ready_by.date()).days
    if buffer_days >= 7:
        confidence, feasible = "high", True
    elif buffer_days >= 0:
        confidence, feasible = "medium", True
    else:
        confidence, feasible = "low", False
    return {
        "status": status,
        "estimated_lead_days": lead_days,
        "estimated_ready_by": ready_by.strftime("%Y-%m-%d"),
        "target_release_date": target_release.strftime("%Y-%m-%d"),
        "buffer_days": buffer_days,
        "feasible": feasible,
        "confidence": confidence,
        "assumption": "Forecast uses current production stage and stored transcript, show-notes, release-file, and promotion-asset signals.",
    }


def build_audience_fatigue(
    episode: Dict[str, Any], released_history: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Explain recent category and topic saturation as an audience-facing risk."""
    recent = released_history[:10]
    category = _clean_text(episode.get("category")).casefold()
    keywords = _theme_keyword_set(episode)
    category_hits = sum(
        1 for item in recent if category and _clean_text(item.get("category")).casefold() == category
    )
    topic_hits = sum(1 for item in recent if len(keywords.intersection(_theme_keyword_set(item))) >= 2)
    score = min(100, category_hits * 16 + topic_hits * 18)
    level = "high" if score >= 60 else "medium" if score >= 30 else "low"
    return {
        "score": score,
        "level": level,
        "recent_window": len(recent),
        "category_hits": category_hits,
        "topic_cluster_hits": topic_hits,
        "message": (
            "Recent listeners have seen a dense run of similar themes."
            if level == "high"
            else "Some recent thematic repetition should be considered."
            if level == "medium"
            else "Recent release variety leaves room for this topic."
        ),
    }


def build_episode_title_suggestions(episode: Dict[str, Any]) -> list[str]:
    """Generate grounded title variants from the stored episode fields."""
    guest_name = _clean_text(episode.get("guest_name"))
    topic = _clean_text(episode.get("topic")) or _clean_text(episode.get("episode_title"))
    category = _clean_text(episode.get("category"))
    transcript_sentences = _transcript_sentences(episode, limit=1)

    if not topic:
        return []

    core_topic = " ".join(_slug_words(topic)[:8]).strip()
    transcript_phrase = ""
    if transcript_sentences:
        transcript_phrase = " ".join(_slug_words(transcript_sentences[0])[:6]).strip()
    if not core_topic:
        return []

    suggestions = [
        core_topic,
        f"{core_topic} with {guest_name}" if guest_name else "",
        f"Mirror Talk: {core_topic}",
        f"{core_topic} | Mirror Talk",
        f"{category}: {core_topic}" if category else "",
        transcript_phrase if transcript_phrase and transcript_phrase.casefold() != core_topic.casefold() else "",
    ]

    unique: list[str] = []
    seen = set()
    for suggestion in suggestions:
        cleaned = suggestion.strip()
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            unique.append(cleaned)
    return unique[:4]


def build_episode_copy_assist(episode: Dict[str, Any]) -> Dict[str, str]:
    """Build grounded promo copy from the episode record without name soup."""
    guest_name = display_guest_name(episode.get("guest_name")) or "our guest"
    topic = _topic_like_text(episode.get("topic"), guest_name)
    if not topic:
        topic = _topic_like_text(episode.get("episode_title"), guest_name)
    category = _clean_text(episode.get("category"))
    description = clean_post_text(episode.get("published_description"), keep_paragraphs=False)
    transcript_sentences = _transcript_sentences(episode, limit=2)
    guest_research = _guest_research_payload(episode.get("guest_research"))
    research_topics = [str(item).strip() for item in guest_research.get("likely_topics", []) if str(item).strip()]
    research_summary = _clean_text(guest_research.get("summary"))

    if description and len(description.split()) >= 5:
        sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", description) if part.strip()]
        summary = " ".join(sentences[:3])[:360] or description
        social_caption = summary
        newsletter_blurb = (sentences[0] if sentences else summary)[:320]
    elif topic:
        summary = f"{guest_name} joins Mirror Talk for a conversation about {topic.lower()}."
        social_caption = f"{topic} — a new conversation with {guest_name} on Mirror Talk."
        newsletter_blurb = f"This week on Mirror Talk: {guest_name} on {topic.lower()}."
    elif research_topics:
        topic_list = ", ".join(research_topics[:3]).lower()
        summary = f"A grounded conversation with {guest_name}, shaped by their public work in {topic_list}."
        social_caption = f"{guest_name} brings grounded perspective on {topic_list}."
        newsletter_blurb = f"This week on Mirror Talk: {guest_name} on {topic_list}."
    else:
        summary = f"A thoughtful conversation with {guest_name}."
        social_caption = f"A thoughtful conversation with {guest_name}, new on Mirror Talk."
        newsletter_blurb = f"This week on Mirror Talk: a thoughtful conversation with {guest_name}."
    if category and not description:
        summary += f" Part of our {category} conversations."
    if transcript_sentences and not description:
        first = transcript_sentences[0]
        summary += f" In the conversation, {first[0].lower() + first[1:] if len(first) > 1 else first.lower()}."
    elif research_summary and research_summary.casefold() not in summary.casefold() and not description:
        summary += f" {research_summary}"

    show_notes_intro = transcript_sentences[0] if transcript_sentences else summary
    quote_pull = transcript_sentences[1] if len(transcript_sentences) > 1 else ""

    return {
        "summary": summary,
        "social_caption": social_caption,
        "newsletter_blurb": newsletter_blurb,
        "show_notes_intro": show_notes_intro,
        "quote_pull": quote_pull,
    }


def _theme_keyword_set(episode: Dict[str, Any]) -> set[str]:
    """Extract lightweight topical keywords from episode metadata."""
    source = " ".join(
        [
            _clean_text(episode.get("episode_title")),
            _clean_text(episode.get("topic")),
            _clean_text(episode.get("category")),
        ]
    ).casefold()
    tokens: set[str] = set()
    for raw in source.replace(",", " ").replace(".", " ").replace("/", " ").split():
        token = raw.strip(" -_")
        if len(token) >= 5:
            tokens.add(token)
    return tokens


def _archive_overlap_warning(episode: Dict[str, Any], released_history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compare an episode with the released archive and classify the overlap."""
    current_category = _clean_text(episode.get("category"))
    current_keywords = _theme_keyword_set(episode)
    if not current_keywords:
        return {"status": "clear", "message": "", "matched_episode": ""}

    best_match: Dict[str, Any] | None = None
    best_overlap = 0

    for released in released_history[:40]:
        released_keywords = _theme_keyword_set(released)
        overlap = len(current_keywords.intersection(released_keywords))
        if overlap > best_overlap:
            best_overlap = overlap
            best_match = released

    if not best_match or best_overlap < 2:
        return {"status": "clear", "message": "", "matched_episode": ""}

    matched_title = _clean_text(best_match.get("episode_title")) or _clean_text(best_match.get("topic")) or "a past episode"
    matched_category = _clean_text(best_match.get("category"))
    same_category = bool(current_category and matched_category and current_category == matched_category)

    if best_overlap >= 4 and same_category:
        return {
            "status": "risky",
            "message": f"very close to the released archive, especially {matched_title}",
            "matched_episode": matched_title,
        }
    return {
        "status": "revisit",
        "message": f"touches a familiar theme from {matched_title}, but may still work as a fresh revisit",
        "matched_episode": matched_title,
    }


def _recent_topic_cluster_warning(episode: Dict[str, Any], released_history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Warn when a topic cluster is already overrepresented in the last 10 releases."""
    recent_releases = released_history[:10]
    current_keywords = _theme_keyword_set(episode)
    if not current_keywords:
        return {"status": "clear", "message": ""}

    cluster_hits = 0
    for released in recent_releases:
        overlap = current_keywords.intersection(_theme_keyword_set(released))
        if len(overlap) >= 2:
            cluster_hits += 1

    if cluster_hits >= 3:
        return {
            "status": "warm",
            "message": "this topic cluster is already warm across the last 10 released episodes",
        }
    if cluster_hits >= 1:
        return {
            "status": "active",
            "message": "this theme has appeared recently in the last 10 released episodes",
        }
    return {"status": "clear", "message": ""}


def apply_sequence_warnings(recommendations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flag multi-week sequencing risks across the selected recommendation run."""
    category_counts: Dict[str, int] = {}
    guest_counts: Dict[str, int] = {}

    for episode in recommendations:
        category = _clean_text(episode.get("category"))
        guest = _clean_text(episode.get("guest_name")).casefold()
        if category:
            category_counts[category] = category_counts.get(category, 0) + 1
        if guest:
            guest_counts[guest] = guest_counts.get(guest, 0) + 1

    enriched: List[Dict[str, Any]] = []
    for index, episode in enumerate(recommendations):
        warnings = list(episode.get("watchouts") or [])
        category = _clean_text(episode.get("category"))
        guest = _clean_text(episode.get("guest_name")).casefold()
        current_keywords = _theme_keyword_set(episode)

        if category and category_counts.get(category, 0) >= 2:
            warnings.append("this category appears more than once in the current recommended run")
        if guest and guest_counts.get(guest, 0) >= 2:
            warnings.append("this guest appears more than once in the current recommended run")

        if index > 0:
            previous = recommendations[index - 1]
            previous_keywords = _theme_keyword_set(previous)
            overlap = current_keywords.intersection(previous_keywords)
            if len(overlap) >= 2:
                warnings.append("this topic overlaps heavily with the previous recommended release")

        if index < len(recommendations) - 1:
            next_episode = recommendations[index + 1]
            next_keywords = _theme_keyword_set(next_episode)
            overlap = current_keywords.intersection(next_keywords)
            if len(overlap) >= 2:
                warnings.append("the following week may feel too similar in topic or framing")

        enriched_episode = dict(episode)
        enriched_episode["sequence_warnings"] = list(dict.fromkeys(warnings))[:4]
        enriched.append(enriched_episode)

    return enriched


def _guest_recency_penalty(episode: Dict[str, Any], recent_releases: List[Dict[str, Any]]) -> tuple[float, str]:
    """Avoid back-to-back appearances from the same guest."""
    guest_name = _clean_text(episode.get("guest_name")).casefold()
    if not guest_name:
        return 0.0, ""

    for offset, released in enumerate(recent_releases[:12], start=1):
        released_guest = _clean_text(released.get("guest_name")).casefold()
        if released_guest and released_guest == guest_name:
            if offset <= 4:
                return -18.0, "same guest appeared very recently"
            return -8.0, "same guest has already been featured not long ago"
    return 4.0, "keeps guest voices varied"


def _category_fatigue_score(episode: Dict[str, Any], recent_categories: List[str]) -> tuple[float, str]:
    """Penalize categories that have dominated the recent release window."""
    category = _clean_text(episode.get("category"))
    if not category:
        return 0.0, ""

    recent_window = recent_categories[:10]
    category_hits = sum(1 for item in recent_window if item == category)
    if category_hits >= 4:
        return -14.0, f"{category} has shown up heavily in the recent release window"
    if category_hits >= 2:
        return -6.0, f"{category} is already warm in the recent release mix"
    return 8.0, f"helps balance the current release mix beyond {category}"


def _base_episode_score(
    episode: Dict[str, Any],
    *,
    reference: datetime,
    released_history: List[Dict[str, Any]],
    category_counts: Dict[str, int],
    recent_categories: List[str],
) -> tuple[float, List[str]]:
    """Build a strong baseline score before slot-specific adjustments."""
    category = _clean_text(episode.get("category"))
    interview_date = _parse_episode_date(episode.get("interview_date"))
    production_status = _clean_text(episode.get("production_status")).lower()
    riverside_status = _clean_text(episode.get("riverside_status")).lower()

    score = 0.0
    reasons: List[str] = []

    if production_status == "ready":
        score += 34
        reasons.append("ready to publish")
    elif production_status == "recorded":
        score += 24
        reasons.append("recorded and likely ready for scheduling")
    elif production_status == "editing":
        score += 12
        reasons.append("already in post-production")
    else:
        score += 4

    if interview_date:
        age_days = max((reference.date() - interview_date.date()).days, 0)
        freshness_bonus = 0.0
        if 21 <= age_days <= 120:
            freshness_bonus = 5.0
        elif 121 <= age_days <= 180:
            freshness_bonus = 2.5
        # Age breaks ties and keeps long-waiting recordings visible, but it must
        # not overwhelm readiness, freshness, or stronger editorial signals.
        age_score = min(age_days / 30, 8) + freshness_bonus
        score += age_score
        if 21 <= age_days <= 180:
            reasons.append("recording is still fresh enough to feel current")
        elif age_days > 180:
            reasons.append("has been waiting a long time")

    category_score, category_reason = _category_fatigue_score(episode, recent_categories)
    score += category_score
    if category_reason:
        reasons.append(category_reason)

    if category:
        category_frequency = category_counts.get(category, 0)
        if category_frequency <= 8:
            score += 6
            reasons.append(f"helps surface a less-frequent {category} conversation")
        elif category_frequency >= 40:
            score -= 4
            reasons.append(f"{category} already dominates the long-term archive")

    if riverside_status in {"processing", "restoring"}:
        score -= 8
        reasons.append(f"Riverside still marked as {riverside_status}")

    promotion_score, promotion_reason = _promotion_readiness_score(episode)
    score += promotion_score
    if promotion_reason and _is_editorial_reason(promotion_reason):
        reasons.append(promotion_reason)

    guest_score, guest_reason = _guest_recency_penalty(episode, released_history)
    score += guest_score
    if guest_reason:
        reasons.append(guest_reason)

    if _clean_text(episode.get("website")):
        score += 2
    if _clean_text(episode.get("legacy_episode_number")):
        score += 1

    return score, reasons


def build_release_recommendations(
    episodes: Iterable[Dict[str, Any]],
    *,
    reference: datetime,
    limit: int = RECOMMENDATION_HORIZON_WEEKS,
) -> List[Dict[str, Any]]:
    """Fill each open slot in the 12-week horizon after scoring every candidate for that date."""
    episodes = list(episodes)
    released_history = [
        episode for episode in episodes
        if _clean_text(episode.get("release_status")).lower() == "released"
    ]
    queue = [
        episode for episode in episodes
        if _clean_text(episode.get("release_status")).lower() not in {"released", "scheduled"}
        and _clean_text(episode.get("recommendation_feedback_state")).lower() != "rejected"
    ]
    non_queue_identity_keys = _build_non_queue_identity_keys(episodes)
    queue = [
        episode for episode in queue
        if not _is_duplicate_of_released_or_scheduled(episode, non_queue_identity_keys)
    ]
    queue = [episode for episode in queue if flagship_eligibility(episode)["eligible"]]
    if not queue:
        return []
    reserved_slots = _reserved_release_slots(episodes, reference=reference)
    initial_reserved_slots = set(reserved_slots)

    released_history = sorted(
        released_history,
        key=lambda item: _parse_episode_date(item.get("release_date")) or datetime.min,
        reverse=True,
    )
    recent_categories = [
        _clean_text(item.get("category"))
        for item in released_history[:8]
        if _clean_text(item.get("category"))
    ]
    category_counts: Dict[str, int] = {}
    for item in released_history:
        category = _clean_text(item.get("category"))
        if category:
            category_counts[category] = category_counts.get(category, 0) + 1

    base_ranked: List[Dict[str, Any]] = []
    for candidate_index, episode in enumerate(queue):
        base_score, reasons = _base_episode_score(
            episode,
            reference=reference,
            released_history=released_history,
            category_counts=category_counts,
            recent_categories=recent_categories,
        )
        enriched = dict(episode)
        enriched["_recommendation_candidate_key"] = candidate_index
        enriched["base_priority_score"] = round(base_score, 1)
        enriched["base_recommendation_reasons"] = list(dict.fromkeys(reasons))
        base_ranked.append(enriched)

    first_horizon_slot = next_release_slot(reference)
    horizon_end = first_horizon_slot + timedelta(weeks=RECOMMENDATION_HORIZON_WEEKS - 1)
    slot = _next_available_release_slot(reference, reserved_slots)
    selected: List[Dict[str, Any]] = []
    remaining = list(base_ranked)
    simulated_recent_categories = list(recent_categories)
    simulated_recent_guests = [
        _clean_text(item.get("guest_name")).casefold()
        for item in released_history[:8]
        if _clean_text(item.get("guest_name"))
    ]

    while remaining and len(selected) < limit and slot <= horizon_end:
        scored_candidates: List[Dict[str, Any]] = []
        for episode in remaining:
            score = float(episode.get("base_priority_score") or 0)
            reasons = list(episode.get("base_recommendation_reasons") or [])
            why_now = list(reasons)
            watchouts: List[str] = []

            editorial_fit = build_editorial_fit(episode)
            score += editorial_fit["score_adjustment"]
            if editorial_fit["pillar"] == "Unclassified":
                watchouts.append(editorial_fit["reason"])
            else:
                reasons.append(editorial_fit["reason"])
                why_now.append(editorial_fit["reason"])
            eligibility = flagship_eligibility(episode)
            if eligibility.get("needs_review"):
                watchouts.append(eligibility["reason"])

            # Measured outcome feedback: only source-backed released episode
            # performance enters scheduling, and always with an explainable reason.
            outcome = episode.get("measured_performance") if isinstance(episode.get("measured_performance"), dict) else None
            relative = outcome.get("relative_to_category_median") if outcome else None
            if relative is not None:
                if relative >= 1.15:
                    score += 6
                    outcome_reason = (
                        f"related released episode reached {relative:.2f}x its category cohort median "
                        f"({int(outcome.get('activity') or 0):,} measured activity)"
                    )
                    reasons.append(outcome_reason)
                    why_now.append(outcome_reason)
                elif relative < 0.8:
                    score -= 3
                    watchouts.append(
                        f"related released episode measured {relative:.2f}x its category cohort median; "
                        "test a sharper angle before giving it the next slot"
                    )
            else:
                prior = episode.get("category_performance_prior") if isinstance(episode.get("category_performance_prior"), dict) else None
                prior_relative = prior.get("relative_to_global_median") if prior else None
                if prior_relative is not None:
                    if prior_relative >= 1.2:
                        score += 4
                        prior_reason = (
                            f"{prior.get('category')} episodes are measuring {prior_relative:.2f}x "
                            "the all-category release median"
                        )
                        reasons.append(prior_reason)
                        why_now.append(prior_reason)
                    elif prior_relative < 0.7:
                        score -= 2
                        watchouts.append(
                            f"{prior.get('category')} episodes are measuring {prior_relative:.2f}x "
                            "the all-category median; consider a stronger promotion angle"
                        )

            season_score, season_reason, season_keywords = _month_theme_score(episode, slot)
            score += season_score
            if season_reason:
                reasons.append(season_reason)
                why_now.append(season_reason)

            category = _clean_text(episode.get("category"))
            guest_name = _clean_text(episode.get("guest_name")).casefold()

            if category and category not in simulated_recent_categories[:4]:
                score += 7
                reasons.append("keeps the next release run varied")
                why_now.append("keeps the next release run varied")
            elif category:
                score -= 5
                watchouts.append("category is already close to the current release mix")

            if guest_name and guest_name not in simulated_recent_guests[:6]:
                score += 3
            elif guest_name:
                score -= 6
                reasons.append("another recent appearance from the same guest voice")
                watchouts.append("guest voice is still fresh in the recent archive")

            readiness = build_promotion_readiness(episode)
            if readiness["score"] >= 60:
                why_now.extend(_editorial_readiness_strengths(readiness)[:2])
            else:
                watchouts.extend(readiness["blockers"][:2])

            production_forecast = build_production_readiness_forecast(
                episode, reference=reference, target_release=slot
            )
            if production_forecast["feasible"]:
                score += 6 if production_forecast["confidence"] == "high" else 2
                why_now.append(
                    f"production forecast leaves a {production_forecast['buffer_days']}-day release buffer"
                )
            else:
                score -= 22
                watchouts.append(
                    f"production forecast misses this slot by {abs(production_forecast['buffer_days'])} days"
                )

            audience_fatigue = build_audience_fatigue(episode, released_history)
            if audience_fatigue["level"] == "high":
                score -= 14
                watchouts.append(audience_fatigue["message"])
            elif audience_fatigue["level"] == "medium":
                score -= 6
                watchouts.append(audience_fatigue["message"])
            else:
                score += 3

            guest_research = _guest_research_payload(episode.get("guest_research"))
            event_alignment = None
            for event in guest_research.get("time_sensitive_events", []):
                if not isinstance(event, dict):
                    continue
                event_date = _parse_episode_date(event.get("date"))
                if not event_date:
                    continue
                distance_days = (event_date.date() - slot.date()).days
                if -7 <= distance_days <= 35:
                    event_alignment = {
                        "title": _clean_text(event.get("title")) or "Guest event",
                        "date": event_date.date().isoformat(),
                        "distance_days": distance_days,
                        "source_url": _clean_text(event.get("source_url")),
                    }
                    score += 14 if distance_days >= 0 else 6
                    why_now.append(
                        f"timed near {event_alignment['title']} on {event_alignment['date']}"
                    )
                    break

            research_topics = [str(item).strip() for item in guest_research.get("likely_topics", []) if str(item).strip()]
            research_signals = [str(item).strip() for item in guest_research.get("timely_signals", []) if str(item).strip()]
            if research_topics:
                score += min(5.0, float(len(research_topics)))
                why_now.append(f"public profile suggests useful audience hooks around {', '.join(research_topics[:3]).lower()}")
            if research_signals:
                score += min(4.0, float(len(research_signals)))
                why_now.append(research_signals[0])

            archive_overlap = _archive_overlap_warning(episode, released_history)
            if archive_overlap["status"] == "risky":
                score -= 10
                watchouts.append(archive_overlap["message"])
            elif archive_overlap["status"] == "revisit":
                why_now.append(archive_overlap["message"])

            topic_cluster = _recent_topic_cluster_warning(episode, released_history)
            if topic_cluster["status"] == "warm":
                score -= 8
                watchouts.append(topic_cluster["message"])
            elif topic_cluster["status"] == "active":
                watchouts.append(topic_cluster["message"])

            candidate = dict(episode)
            candidate["priority_score"] = round(score, 1)
            candidate["recommendation_reason"] = "; ".join(dict.fromkeys(reasons)) or "good fit for the next available slot"
            candidate["recommended_release_date"] = slot.strftime("%Y-%m-%d %H:%M:%S")
            candidate["why_now"] = list(dict.fromkeys(why_now))[:4]
            candidate["watchouts"] = list(dict.fromkeys(watchouts))[:4]
            candidate["promotion_readiness"] = readiness
            candidate["production_readiness_forecast"] = production_forecast
            candidate["audience_fatigue"] = audience_fatigue
            candidate["time_sensitive_event_alignment"] = event_alignment
            candidate["calendar_capacity"] = {
                "cadence": "Tuesday 05:00 flagship audio",
                "slot_available": slot.date().isoformat() not in initial_reserved_slots,
                "reserved_release_count": len(initial_reserved_slots),
                "weeks_until_slot": max(0, (slot.date() - reference.date()).days // 7),
                "constraint": "One coordinated release per weekly slot; scheduled episodes reserve their dates.",
            }
            candidate["title_suggestions"] = build_episode_title_suggestions(episode)
            candidate["editorial_fit"] = editorial_fit
            candidate["copy_assist"] = build_episode_copy_assist(episode)
            candidate["archive_overlap"] = archive_overlap
            candidate["topic_cluster_warning"] = topic_cluster
            candidate["seasonal_fit"] = (
                {
                    "month": slot.strftime("%B"),
                    "reason": season_reason,
                    "matched_keywords": season_keywords,
                }
                if season_reason
                else None
            )
            scored_candidates.append(candidate)

        scored_candidates.sort(
            key=lambda item: (
                -float(item.get("priority_score") or 0),
                _parse_episode_date(item.get("interview_date")) or datetime.max,
                _clean_text(item.get("guest_name")),
            )
        )

        chosen_source = scored_candidates[0]
        chosen = dict(chosen_source)
        chosen_key = chosen.pop("_recommendation_candidate_key")
        runner_up_score = (
            float(scored_candidates[1].get("priority_score") or 0)
            if len(scored_candidates) > 1
            else None
        )
        chosen["slot_evaluation"] = {
            "evaluated_candidate_count": len(scored_candidates),
            "selected_rank": 1,
            "runner_up_score": runner_up_score,
            "score_margin": (
                round(float(chosen.get("priority_score") or 0) - runner_up_score, 1)
                if runner_up_score is not None
                else None
            ),
            "horizon_start": first_horizon_slot.date().isoformat(),
            "horizon_end": horizon_end.date().isoformat(),
            "method": "All eligible unscheduled episodes were rescored for this specific release date.",
        }
        selected.append(chosen)
        remaining = [
            item for item in remaining
            if item.get("_recommendation_candidate_key") != chosen_key
        ]
        # Reserved slots are represented by release-day strings throughout the
        # planner.  Keeping the same representation here ensures every selected
        # candidate advances to the next genuinely available weekly slot.
        reserved_slots.add(slot.date().isoformat())

        chosen_category = _clean_text(chosen.get("category"))
        if chosen_category:
            simulated_recent_categories.insert(0, chosen_category)
        chosen_guest = _clean_text(chosen.get("guest_name")).casefold()
        if chosen_guest:
            simulated_recent_guests.insert(0, chosen_guest)
        slot = _next_available_release_slot(slot + timedelta(seconds=1), reserved_slots)

    return apply_sequence_warnings(selected)
