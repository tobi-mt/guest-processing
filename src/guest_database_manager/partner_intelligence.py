"""Evidence-led, review-first partner intelligence for Mirror Talk.

This module intentionally has no email provider or automatic discovery/sending code.
It turns operator-supplied public evidence into ranked, reviewable pitch drafts.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from html import escape as html_escape, unescape as html_unescape
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, quote_plus, unquote, urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

from guest_database_manager.database import GuestDatabase
from guest_database_manager.guest_research import research_guest_from_google_search
from guest_database_manager.apollo_client import ApolloClientError
from guest_database_manager.apollo_import import parse_apollo_contacts_csv
from guest_database_manager.partner_pitch_templates import get_pitch_template
from guest_database_manager.partner_discovery import (
    DISCOVERY_REGION_EDITIONS,
    PartnerDiscoveryError,
    classify_discovery_item,
    default_discovery_queries,
    discovery_feed_url,
    flagship_calibre_queries,
    fetch_discovery_feed,
    infer_discovery_region,
    regional_lookalike_queries,
)
from guest_database_manager.partner_sources import (
    PartnerSourceError,
    PublicSourceClient,
    default_public_providers,
    is_plausible_contact_email,
)

logger = logging.getLogger(__name__)
_DEV_TRACKING_SECRET = secrets.token_urlsafe(32)


class PartnerIntelligenceError(ValueError):
    """A request violates the partner intelligence safety or workflow policy."""


ALLOWED_PARTNER_TYPES = {
    "author_publisher",
    "public_figure",
    "brand",
    "wellbeing",
    "faith_community",
    "leadership",
    "education_tool",
    "charity",
    "other",
}
BLOCKED_TERMS = {
    "casino", "gambling", "betting", "payday loan", "adult content",
    "adult entertainment", "pornography", "porn", "escort", "crypto scam",
}
OUTCOMES = {
    "handed_off", "contacted", "replied", "meeting", "booked", "declined",
    "opted_out", "bounced", "complained",
}
TERMINAL_OUTCOMES = {"replied", "meeting", "booked", "declined", "opted_out", "bounced", "complained"}
SUPPRESSING_OUTCOMES = {"opted_out", "bounced", "complained"}
ACTIVE_OUTBOX_STATUSES = {"pending", "sending", "retrying", "sent"}
FOLLOW_UP_DEFAULT_DAYS = 6
RECOMMENDED_MIN_FIT = 70
ROLE_INBOX_FALLBACK_MIN_FIT = 75
STRETCH_PARTNER_TYPES = ("public_figure", "brand")
REGION_LABELS = {
    "africa": "Africa",
    "asia": "Asia",
    "europe": "Europe",
    "latin_america": "Latin America",
    "middle_east": "Middle East",
    "north_america": "North America",
    "oceania": "Oceania",
    "global": "Global",
}
REGION_ORDER = ("africa", "asia", "europe", "latin_america", "middle_east", "north_america", "oceania", "global")
REGION_ALIASES = {
    "africa": "africa", "african": "africa",
    "asia": "asia", "asian": "asia", "asia pacific": "asia", "asia-pacific": "asia", "apac": "asia",
    "europe": "europe", "european": "europe", "uk": "europe", "united kingdom": "europe", "eu": "europe",
    "latin america": "latin_america", "latin_america": "latin_america", "latam": "latin_america",
    "south america": "latin_america", "central america": "latin_america", "caribbean": "latin_america",
    "brazil": "latin_america", "mexico": "latin_america",
    "middle east": "middle_east", "middle_east": "middle_east", "mena": "middle_east", "gulf": "middle_east",
    "north america": "north_america", "north_america": "north_america", "usa": "north_america",
    "us": "north_america", "united states": "north_america", "canada": "north_america", "america": "north_america",
    "oceania": "oceania", "australia": "oceania", "australian": "oceania",
    "new zealand": "oceania", "pacific": "oceania",
    "global": "global", "worldwide": "global", "international": "global",
}
TIER_LABELS = {
    "flagship": "Flagship reach",
    "growth": "Growth partner",
    "emerging": "Emerging",
}
TEAM_CONTACT_NAMES = {
    "partnerships team", "partnership team", "partnerships", "partnership", "team",
    "press team", "press office", "media team", "communications team", "community team",
    "marketing team", "the team", "there",
}
ROLE_INBOX_LOCALS = {
    "partnerships", "partners", "partner", "partnership", "collaborations", "collaboration",
    "collab", "hello", "hi", "info", "contact", "contactus", "team", "press", "media",
    "pr", "communications", "comms", "community", "support", "office", "enquiries",
    "enquiry", "connect", "speaking", "booking", "bookings", "events", "marketing",
}
DECISION_MAKER_ROLE_TERMS = (
    "partnership", "partners", "business development", "sponsorship", "brand",
    "marketing", "communications", "publicity", "publicist", "press", "media",
    "community", "programme", "program", "development", "engagement", "growth",
    "chief", "founder", "president", "director", "head", "lead", "manager",
    "agent", "public relations", "talent", "speaker",
)
FLAGSHIP_TERMS = (
    "celebrity", "public figure", "bestselling", "best-selling", "new york times", "nyt",
    "nobel", "grammy", "emmy", "oscar", "olympian", "award-winning", "award winning",
    "former president", "prime minister", "senator", "governor", "netflix", "hbo", "bbc",
    "cnn", "forbes", "fortune", "harvard", "oxford", "cambridge", "global", "international",
    "worldwide", "million", "major", "leading", "iconic",
    "africa's leading", "leading in africa", "african union", "pan-african", "pan african",
    "asia's leading", "leading in asia", "asean", "europe's leading", "leading in europe",
    "european parliament", "latin america's leading", "leading in latin america",
    "middle east's leading", "leading in the middle east", "leading in australia",
    "laureate", "order of", "commonwealth", "unicef", "tedx", "forbes 30", "30 under 30",
    "100 most influential", "bbc 100 women", "paralympian", "world champion",
    "national bestseller", "acclaimed", "renowned", "pioneering", "trailblazing",
    "premium times", "the hindu", "times of india", "the strait times", "channel news asia",
    "abc.net.au", "sydney morning herald", "nz herald", "globe and mail", "cbc", "arab news",
    "gulf news", "khaleej times", "news24", "the east african", "euronews", "deutsche welle",
    "france 24", "le monde", "the irish times", "rte", "buenos aires herald", "mexico news daily",
)
FLAGSHIP_CORE_TERMS = (
    "celebrity", "public figure", "bestselling", "best-selling", "new york times", "nyt",
    "nobel", "grammy", "emmy", "oscar", "olympian", "award-winning", "award winning",
    "former president", "prime minister", "netflix", "hbo", "bbc", "cnn", "forbes",
    "fortune", "harvard", "oxford", "cambridge",
    "laureate", "pan-african", "pan african", "commonwealth", "african union", "asean",
    "forbes 30", "30 under 30", "bbc 100 women", "paralympian", "world champion",
    "national bestseller", "euronews", "deutsche welle", "france 24", "times of india",
    "the hindu", "the strait times", "channel news asia", "sydney morning herald", "news24",
    "the east african", "arab news", "gulf news", "khaleej times", "premium times",
    "the globe and mail", "cbc",
)
PRIMARY_REACH_PROVIDERS = {"", "manual", "public_web", "first_party", "first_party_jsonld", "media_feeds", "discovery_feed"}
FIT_EVIDENCE_PROVIDERS = {"", "manual", "public_web", "first_party", "first_party_jsonld", "media_feeds", "discovery_feed"}
AUTOMATED_EVIDENCE_PROVIDERS = {
    "public_web", "first_party", "first_party_jsonld", "media_feeds", "discovery_feed",
    "crossref", "openalex", "orcid", "wikidata", "gdelt",
}
AUTOMATED_FUZZY_PROVIDERS = {"crossref", "openalex", "orcid", "wikidata", "gdelt", "public_web"}
AUTOMATED_EVIDENCE_MAX_AGE_DAYS = 180
AUTOMATED_PUBLICATION_MAX_AGE_DAYS = 730
TIMELY_PUBLICATION_MAX_AGE_DAYS = 365
PARTNER_RECIPIENT_ROLES: dict[str, tuple[str, ...]] = {
    "author_publisher": ("Partnerships Director", "Marketing Director", "Publicity Manager", "Brand Partnerships Lead"),
    "public_figure": ("Talent Manager", "Publicist", "Literary Agent", "Brand Partnerships Manager", "Speaker Bureau Lead"),
    "brand": ("Head of Brand Partnerships", "Marketing Director", "Sponsorship Lead", "Communications Director", "Partnerships Manager"),
    "wellbeing": ("Partnerships Lead", "Head of Community", "Programme Director", "Marketing Manager"),
    "faith_community": ("Programme Director", "Community Engagement Lead", "Partnerships Manager", "Communications Director"),
    "leadership": ("Head of Partnerships", "Programme Director", "Community Lead", "Marketing Director"),
    "education_tool": ("Partnerships Lead", "Head of Growth", "Community Manager", "Education Partnerships Manager"),
    "charity": ("Partnerships Manager", "Development Director", "Corporate Partnerships Lead", "Communications Lead"),
    "other": ("Partnerships Lead", "Marketing Director", "Community Manager"),
}
LOOKALIKE_SEGMENTS: dict[str, Dict[str, Any]] = {
    "author_publisher": {
        "label": "Mission-led publishers and author platforms",
        "why": "Publishers with resilience, healing, faith, family, or purpose-led titles already have an author and audience that match Mirror Talk's conversational format.",
        "queries": (
            "new resilience book publisher 2026 partnership",
            "faith-based publisher healing memoir partnership",
            "purpose-driven author platform podcast partnership",
        ),
    },
    "public_figure": {
        "label": "Bestselling authors, speakers, athletes, and public personalities",
        "why": "High-reach personalities whose lived experience and message align with Mirror Talk's themes of faith, resilience, purpose, healing, relationships, and growth can bring a much larger audience into a thoughtful conversation.",
        "queries": (
            "bestselling author resilience memoir podcast interview 2026",
            "celebrity mental health advocate podcast conversation",
            "public figure purpose healing book tour 2026",
            "award-winning speaker leadership wellbeing podcast",
            "athlete resilience and faith memoir 2026",
        ),
    },
    "brand": {
        "label": "Purpose-led brands and major consumer platforms",
        "why": "Larger mission-aligned brands can co-create campaigns, series, and resources around themes their audiences already care about, with editorial independence preserved.",
        "queries": (
            "wellbeing brand podcast partnership 2026",
            "purpose-led consumer brand storytelling campaign podcast",
            "health and wellness company founder podcast collaboration",
            "major brand mental health awareness partnership 2026",
            "mission-driven brand co-marketing podcast series",
        ),
    },
    "wellbeing": {
        "label": "Mental-health, wellbeing, and caregiving platforms",
        "why": "Wellbeing platforms need trusted long-form conversations that go beyond tips and give their audience lived-experience depth.",
        "queries": (
            "mental health platform podcast partnership 2026",
            "caregiver support organisation podcast collaboration",
            "burnout recovery wellbeing brand partnership",
        ),
    },
    "faith_community": {
        "label": "Faith, spirituality, and community renewal networks",
        "why": "Faith and community networks are actively looking for honest stories about healing, leadership, and renewal.",
        "queries": (
            "faith community leadership programme podcast partnership",
            "spiritual renewal network storytelling collaboration",
            "community healing initiative podcast partner",
        ),
    },
    "leadership": {
        "label": "Leadership, purpose, and founder communities",
        "why": "Leadership communities value candid conversations about failure, resilience, and purpose beyond performance.",
        "queries": (
            "purpose-driven leadership community podcast partnership",
            "founder resilience network podcast collaboration",
            "executive wellbeing leadership programme partner",
        ),
    },
    "education_tool": {
        "label": "Learning, coaching, and education platforms",
        "why": "Education and coaching platforms can co-create practical, story-led learning content for their audience.",
        "queries": (
            "coaching platform podcast partnership 2026",
            "adult learning wellbeing platform collaboration",
            "education technology purpose-led partnership",
        ),
    },
    "charity": {
        "label": "Charities and mission-led campaigns",
        "why": "Charities need human stories that make complex issues feel real without exploiting the people involved.",
        "queries": (
            "mental health charity podcast partnership",
            "family support charity storytelling collaboration",
            "community resilience charity media partner",
        ),
    },
}

MISSION_THEME_GROUPS: tuple[tuple[str, ...], ...] = (
    (
        "faith", "christian", "spiritual", "prayer", "church", "bible", "ministry", "religious",
        "scripture", "worship",
        "espiritual", "iglesia", "espiritualidad", "foi chrétienne", "église", "spirituel",
        "glaube", "kirche", "spirituell", "geloof", "kerk", "geestelik", "imani", "kanisa",
        "आस्था", "विश्वास", "धर्म", "ईश्वर", "الإيمان", "الروحانية", "الكنيسة",
    ),
    (
        "healing", "resilien", "mental health", "wellbeing", "well-being", "trauma", "grief",
        "recovery", "burnout", "therapy", "therapeutic", "mindfulness", "hope", "restoration",
        "caregiv", "caregiver", "self-care",
        "salud mental", "bienestar", "resiliencia", "sanación", "duelo", "esperanza", "recuperación",
        "santé mentale", "bien-être", "résilience", "guérison", "deuil", "espoir", "rétablissement",
        "psychische gesundheit", "wohlbefinden", "resilienz", "heilung", "trauer", "hoffnung",
        "geestesgesondheid", "welstand", "veerkragtigheid", "genesing", "hoop",
        "afya ya akili", "uponaji", "matumaini", "मानसिक स्वास्थ्य", "स्वास्थ्य", "आशा", "उपचार",
        "الصحة النفسية", "الأمل", "الشفاء", "التعافي",
    ),
    (
        "purpose", "leadership", "personal growth", "growth", "transformation", "renewal",
        "calling", "vocation", "fulfilment", "fulfillment",
        "propósito", "liderazgo", "crecimiento", "transformación", "vocación",
        "objectif", "croissance", "vocation",
        "sinn", "führung", "wachstum", "berufung", "doel", "leierskap", "groei", "roeping",
        "kusudi", "uongozi", "maendeleo", "उद्देश्य", "नेतृत्व", "विकास", "الهدف", "القيادة", "النمو",
    ),
    (
        "relationship", "community", "family", "belonging", "connection", "marriage",
        "parenting", "friendship", "caregiving", "caregiver", "loved ones",
        "comunidad", "familia", "relaciones", "pertenencia", "matrimonio", "crianza",
        "communauté", "famille", "relations", "appartenance", "mariage", "parentalité",
        "gemeinschaft", "familie", "beziehungen", "zugehörigkeit", "ehe", "erziehung",
        "gemeenskap", "verhoudings", "huwelik", "ouerskap",
        "jamii", "mahusiano", "ndoa", "malezi",
        "समुदाय", "परिवार", "रिश्ते", "विवाह", "पालन-पोषण",
        "المجتمع", "العائلة", "العلاقات", "الزواج", "التربية",
    ),
)
EDITORIAL_TERMS = (
    "story", "stories", "conversation", "podcast", "interview", "book", "author", "reader",
    "audience", "speaker", "episode", "series", "campaign", "documentary", "film", "show",
    "column", "newsletter", "listen", "host", "launch", "announc", "release", "publication",
    "publishing", "magazine", "editorial", "program", "programme", "cohort", "initiative",
    "leadership", "workshop", "retreat", "conference", "summit",
    "libro", "autor", "autora", "entrevista", "conversación", "conversacion", "campaña", "artículo",
    "columna", "revista", "lanzamiento", "livre", "auteur", "entretien", "campagne", "chronique",
    "lancement", "buch", "gespräch", "kampagne", "artikel", "kolumne", "zeitschrift",
    "veröffentlichung", "boek", "skrywer", "onderhoud", "veldtog", "tydskrif", "kitabu",
    "mwandishi", "mahojiano", "kampeni", "makala", "jarida", "पुस्तक", "लेखक", "साक्षात्कार",
    "अभियान", "लेख", "पत्रिका", "كتاب", "مؤلف", "مقابلة", "حملة", "مقال", "مجلة",
)
CURRENT_TERMS = (
    "launch", "new", "announc", "campaign", "release", "publish", "program", "programme",
    "event", "tour", "out now", "this week", "this month",
    "nuevo", "nueva", "lanzamiento", "lanzó", "campaña", "nouveau", "nouvelle", "lancement",
    "campagne", "neue", "neuen", "neues", "kampagne", "veröffentlichung", "nuwe", "veldtog",
    "mpya", "uzinduzi", "kampeni", "नया", "नई", "अभियान", "جديد", "جديدة", "حملة",
)
ROLE_TITLE_TERMS = (
    "director", "manager", "lead", "head", "officer", "president", "founder", "partner",
    "coordinator", "specialist", "editor", "publicist", "agent", "executive", "chief",
    "communications", "marketing", "press", "media", "author", "speaker", "representative",
    "associate", "assistant", "vice", "counsel", "secretary", "treasurer",
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def normalize_region(value: Any) -> str:
    """Map free-form country/continent labels to the supported partner regions."""
    raw = re.sub(r"[\s\-_]+", " ", _text(value).casefold()).strip()
    if not raw:
        return ""
    return REGION_ALIASES.get(raw, "")


def _safe_url(value: Any) -> str:
    url = _text(value)
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise PartnerIntelligenceError("A full http(s) source URL is required.")
    return url


_SECOND_LEVEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.nz",
    "co.za", "org.za", "com.ng", "co.ke", "com.gh", "co.in", "com.br", "com.mx",
    "co.jp", "com.sg", "com.ph", "com.pk", "co.id", "com.ar", "com.co", "com.pe",
}


def _source_domain(url: Any) -> str:
    """Return the registrable site domain so www/subdomains are not independent sources."""
    host = (urlparse(_text(url)).hostname or "").strip().casefold().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    labels = [label for label in host.split(".") if label]
    if len(labels) <= 2:
        return ".".join(labels)
    suffix = ".".join(labels[-2:])
    if suffix in _SECOND_LEVEL_SUFFIXES:
        return ".".join(labels[-3:])
    return suffix


def _normalise_contact(value: Any) -> str:
    return _text(value).casefold()


def _is_generic_contact_name(value: Any) -> bool:
    name = re.sub(r"\s+", " ", _text(value)).casefold()
    if not name or name in TEAM_CONTACT_NAMES:
        return True
    return bool(re.search(r"\b(team|office|inbox|desk|department|enquiries|enquiry|relations)\b", name))


def _is_role_inbox_email(value: Any) -> bool:
    email = _text(value).casefold()
    if "@" not in email:
        return False
    return email.rsplit("@", 1)[0] in ROLE_INBOX_LOCALS


def _recipient_kind(contact_name: Any, contact_email: Any) -> str:
    """Return named_person, role_inbox, or none using the stored recipient fields."""
    name = _text(contact_name)
    if name and not _is_generic_contact_name(name):
        return "named_person"
    if _text(contact_email) or name:
        return "role_inbox"
    return "none"


def _is_clean_evidence_fact(value: Any) -> bool:
    fact = _text(value)
    if len(fact) < 20:
        return False
    lowered = fact.casefold()
    junk_markers = (
        "document.documentelement", "classlist", "@keyframes", "function(", "static.parastorage",
        "wf-loading", "window.", "<script", "javascript", "{", "}",
    )
    if any(marker in lowered for marker in junk_markers):
        return False
    letters = sum(1 for char in fact if char.isalpha())
    return letters >= 12 and (letters / max(1, len(fact))) >= 0.45


def _evidence_is_verified(item: Dict[str, Any]) -> bool:
    status = _text(item.get("verification_status")).lower()
    return status in {"", "verified"}


def _evidence_is_stale(item: Dict[str, Any], *, now: Optional[datetime] = None) -> bool:
    """Automated evidence must be fresh; manual operator evidence never expires silently."""
    provider = _text(item.get("provider")).lower() or "manual"
    if provider not in AUTOMATED_EVIDENCE_PROVIDERS:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    expires_at = _parse_date(item.get("expires_at"))
    if expires_at and expires_at.astimezone(timezone.utc) < current.astimezone(timezone.utc):
        return True
    published = _parse_date(item.get("published_at"))
    if published:
        max_pub_days = (
            TIMELY_PUBLICATION_MAX_AGE_DAYS
            if provider in {"media_feeds", "discovery_feed", "gdelt"}
            else AUTOMATED_PUBLICATION_MAX_AGE_DAYS
        )
        if (current.astimezone(timezone.utc) - published.astimezone(timezone.utc)).days > max_pub_days:
            return True
    collected = _parse_date(item.get("collected_at"))
    if collected and (current.astimezone(timezone.utc) - collected.astimezone(timezone.utc)).days > AUTOMATED_EVIDENCE_MAX_AGE_DAYS:
        return True
    return False


def _evidence_quality(item: Dict[str, Any]) -> Dict[str, Any]:
    issues: List[str] = []
    provider = _text(item.get("provider")).lower() or "manual"
    url = _text(item.get("source_url"))
    if not url.startswith(("http://", "https://")):
        issues.append("invalid_source_url")
    if not _is_clean_evidence_fact(item.get("fact_text")):
        issues.append("script_or_thin_text")
    if not _evidence_is_verified(item):
        issues.append("needs_human_verification")
    if _evidence_is_stale(item):
        issues.append("stale")
    if provider not in FIT_EVIDENCE_PROVIDERS:
        issues.append("signal_only_provider")
    fit_ready = not issues
    return {
        "fit_ready": fit_ready,
        "status": "verified" if fit_ready else "review_required",
        "issues": issues,
        "fresh": not _evidence_is_stale(item),
    }


def _fit_evidence(evidence: List[Dict[str, Any]], *, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Keep only verified, fresh, primary, human-readable evidence for fit and readiness."""
    return [
        item for item in (evidence or [])
        if isinstance(item, dict)
        and _text(item.get("provider")).lower() in FIT_EVIDENCE_PROVIDERS
        and _evidence_is_verified(item)
        and _is_clean_evidence_fact(item.get("fact_text"))
        and not _evidence_is_stale(item, now=now)
    ]


def _classify_tier(prospect: Dict[str, Any]) -> str:
    """Transparently distinguish flagship reach from growth and emerging partners."""
    evidence = prospect.get("evidence") or []
    fit_evidence = _fit_evidence(evidence)
    primary_facts = [_text(item.get("fact_text")) for item in fit_evidence][:12]
    # Reach tier must be earned by verified evidence, never by partner type or
    # an operator-written summary.
    text = " ".join([_text(prospect.get("organisation_name")), *primary_facts]).casefold()
    flagship_hits = [term for term in FLAGSHIP_TERMS if term in text]
    core_hit = any(term in text for term in FLAGSHIP_CORE_TERMS)
    if core_hit or len(flagship_hits) >= 2:
        return "flagship"
    if len(evidence) >= 2 or _text(prospect.get("website")):
        return "growth"
    return "emerging"


def _parse_date(value: Any) -> Optional[datetime]:
    raw = _text(value)
    if not raw:
        return None
    candidates = [raw]
    if re.fullmatch(r"\d{8}", raw):
        candidates.append(f"{raw[:4]}-{raw[4:6]}-{raw[6:]}")
    if re.fullmatch(r"\d{4}", raw):
        candidates.append(f"{raw}-01-01")
    if re.fullmatch(r"\d{4}-\d{2}", raw):
        candidates.append(f"{raw}-01")
    for candidate in candidates:
        text = candidate.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%d %b %Y", "%b %d, %Y"):
        try:
            parsed = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def _follow_up_after_days() -> int:
    raw = os.environ.get("MIRROR_TALK_PARTNER_FOLLOWUP_AFTER_DAYS", "").strip()
    if not raw:
        return FOLLOW_UP_DEFAULT_DAYS
    try:
        return max(2, min(60, int(float(raw))))
    except (TypeError, ValueError):
        return FOLLOW_UP_DEFAULT_DAYS


def _salutation_name(contact_name: Any) -> str:
    name = re.sub(r"\s+", " ", _text(contact_name)).strip(" ,")
    if not name or _is_generic_contact_name(name):
        return "there"
    return name.split(" ")[0].strip(" ,.") or "there"


def _sender_address(value: Any) -> str:
    from email.utils import parseaddr

    raw = _text(value)
    if not raw:
        return ""
    address = parseaddr(raw)[1] or raw
    address = address.strip().strip("<>").strip().casefold()
    return address if is_plausible_contact_email(address) else ""


_AUTO_REPLY_SUBJECTS = (
    "automatic reply", "auto reply", "auto-reply", "autoreply", "out of office",
    "out of the office", "away from the office", "on vacation", "on annual leave",
    "automatic response", "auto response", "auto-response", "delivery status notification",
    "undeliverable", "mail delivery failed", "mail delivery subsystem", "failure notice",
)
_AUTO_REPLY_HEADER_VALUES = {"auto_replied", "auto-reply", "auto-reply-all", "auto_notification"}


def _looks_like_auto_reply(subject: str, headers: Optional[Dict[str, Any]] = None) -> bool:
    """Detect vacation/auto-responder/bulk mail so it never counts as a human reply."""
    lowered_subject = _text(subject).casefold()
    if any(marker in lowered_subject for marker in _AUTO_REPLY_SUBJECTS):
        return True
    normalized = {str(key).strip().casefold(): _text(value).casefold() for key, value in (headers or {}).items()}
    auto_submitted = normalized.get("auto-submitted", "")
    if auto_submitted and auto_submitted not in {"no", ""}:
        return True
    if normalized.get("x-autoreply") or normalized.get("x-autorespond") or normalized.get("x-auto-response-suppress"):
        return True
    if normalized.get("x-autoresponse", "") == "yes":
        return True
    if normalized.get("precedence", "") in {"bulk", "junk", "auto_reply", "list"}:
        return True
    if normalized.get("x-precedence", "") in {"bulk", "junk", "auto_reply", "list"}:
        return True
    return False


class PartnerIntelligence:
    """Transactional partner research, scoring, drafting, and review operations."""

    def __init__(self, database: GuestDatabase, ai_factory: Optional[Callable[[], Any]] = None,
                 apollo_factory: Optional[Callable[[], Any]] = None,
                 public_source_factory: Optional[Callable[[], PublicSourceClient]] = None,
                 reach_proof_factory: Optional[Callable[[], Dict[str, Any]]] = None):
        self.database = database
        self.ai_factory = ai_factory
        self.apollo_factory = apollo_factory
        self.public_source_factory = public_source_factory or PublicSourceClient
        self.reach_proof_factory = reach_proof_factory

    def reach_proof(self) -> Dict[str, Any]:
        """Return a sponsor-safe, source-backed audience snapshot when available."""
        if not self.reach_proof_factory:
            return {}
        try:
            proof = self.reach_proof_factory() or {}
        except Exception:
            return {}
        return proof if isinstance(proof, dict) else {}

    def lookalike_brief(
        self,
        *,
        prospects: Optional[List[Dict[str, Any]]] = None,
        reach_proof: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Return grounded lookalike segments and search prompts based on the best current fits."""
        prospects = prospects if prospects is not None else self.list_prospects()
        recommended = [
            item for item in prospects
            if (item.get("recommendation") or {}).get("recommended")
        ]
        fit_pool = recommended or [
            item for item in prospects if int(item.get("fit_score") or 0) >= 70
        ]
        ranked_fit = sorted(
            fit_pool,
            key=lambda item: (
                -int((item.get("recommendation") or {}).get("priority_score") or 0),
                -int(item.get("fit_score") or 0),
                str(item.get("organisation_name") or ""),
            ),
        )
        best_fit = ranked_fit[:3]
        covered_regions = {
            normalize_region(item.get("region")) for item in best_fit
            if normalize_region(item.get("region")) not in {"", "global"}
        }
        for item in ranked_fit[3:]:
            if len(best_fit) >= 6:
                break
            region = normalize_region(item.get("region"))
            if region and region != "global" and region not in covered_regions:
                best_fit.append(item)
                covered_regions.add(region)
        if len(best_fit) < 6:
            for item in ranked_fit[3:]:
                if len(best_fit) >= 6:
                    break
                if item not in best_fit:
                    best_fit.append(item)
        partner_types: list[str] = []
        for item in best_fit:
            partner_type = _text(item.get("partner_type")).lower()
            if partner_type and partner_type not in partner_types:
                partner_types.append(partner_type)
        if not partner_types:
            partner_types = ["author_publisher", "wellbeing", "faith_community", "leadership"]
        def segment_payload(partner_type: str) -> Optional[Dict[str, Any]]:
            profile = LOOKALIKE_SEGMENTS.get(partner_type)
            if not profile:
                return None
            examples = [
                _text(item.get("organisation_name"))
                for item in best_fit
                if _text(item.get("partner_type")).lower() == partner_type
            ][:3]
            return {
                "partner_type": partner_type,
                "label": profile["label"],
                "why": profile["why"],
                "search_queries": list(profile["queries"]),
                "example_partners": examples,
            }

        segments = [segment for partner_type in partner_types if (segment := segment_payload(partner_type))]
        stretch_segments = [
            segment for partner_type in STRETCH_PARTNER_TYPES if (segment := segment_payload(partner_type))
        ]
        regional_groups: Dict[str, List[str]] = {}
        for item in regional_lookalike_queries():
            regional_groups.setdefault(item["region"], []).append(item["query_text"])
        regional_segments = []
        for region in REGION_ORDER:
            if region == "global" or region not in regional_groups:
                continue
            regional_segments.append({
                "region": region,
                "label": REGION_LABELS.get(region, region),
                "search_queries": regional_groups[region],
                "example_partners": [
                    _text(item.get("organisation_name"))
                    for item in best_fit
                    if normalize_region(item.get("region")) == region
                ][:3],
            })
        return {
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "best_fit_partners": [
                {
                    "organisation_name": _text(item.get("organisation_name")),
                    "partner_type": _text(item.get("partner_type")),
                    "fit_score": int(item.get("fit_score") or 0),
                    "confidence": _text(item.get("confidence")) or "low",
                    "tier": _text(item.get("tier")) or "emerging",
                    "region": normalize_region(item.get("region")),
                }
                for item in best_fit
            ],
            "segments": segments,
            "stretch_segments": stretch_segments,
            "regional_segments": regional_segments,
            "stretch_goal": {
                "label": "Breakthrough reach: bigger brands, personalities and celebrities",
                "why": (
                    "Use the same evidence and recipient standards to pursue high-reach authors, speakers, athletes, "
                    "creators, public figures, and mission-aligned brands that genuinely fit Mirror Talk's themes."
                ),
                "quality_gate": (
                    "Only recommended when at least two independent public sources support the fit and a verified "
                    "recipient route is available; named decision-makers are preferred."
                ),
                "principles": [
                    "Lead with a specific, source-backed reason the person's or brand's current work fits the show.",
                    "Find the right gatekeeper or decision-maker first (publicist, agent, partnerships lead, brand team).",
                    "Never fabricate familiarity, audience numbers, relationships, or achievements.",
                    "Use one clear, low-friction ask; do not overwhelm high-profile contacts with generic praise.",
                ],
            },
            "reach_proof": reach_proof if reach_proof is not None else self.reach_proof(),
            "source_note": (
                "Segments and queries are grounded in your strongest current fits and Mirror Talk's verified reach. "
                "They are research prompts, not verified organisations. Verify every source before adding a prospect."
            ),
        }

    @staticmethod
    def _score(
        evidence: List[Dict[str, Any]],
        partner_type: str,
        website: str,
        contact_email: str,
        *,
        contact_name: str = "",
        contact_research: Optional[List[Dict[str, Any]]] = None,
        research_summary: str = "",
    ) -> Dict[str, int]:
        """Transparent 100-point model: mission, editorial, timing, reach, recipient, evidence."""
        evidence = [item for item in (evidence or []) if isinstance(item, dict)]
        fit_evidence = _fit_evidence(evidence)
        contact_research = contact_research or []
        evidence_text = " ".join(_text(item.get("fact_text")) for item in fit_evidence)
        joined = " ".join([evidence_text, _text(research_summary)]).casefold()

        mission_groups = sum(
            1 for group in MISSION_THEME_GROUPS if any(term in joined for term in group)
        )
        mission = 25 if mission_groups >= 3 else 20 if mission_groups == 2 else 14 if mission_groups == 1 else 6

        editorial_hits = sum(1 for term in EDITORIAL_TERMS if term in joined)
        if mission >= 20 and (editorial_hits >= 1 or partner_type in {"author_publisher", "public_figure"}):
            editorial = 15
        elif mission >= 14 and editorial_hits >= 1:
            editorial = 12
        elif editorial_hits >= 2:
            editorial = 10
        else:
            editorial = 5

        now = datetime.now(timezone.utc)
        ages: List[int] = []
        for item in fit_evidence:
            published = _parse_date(item.get("published_at"))
            if published:
                ages.append(max(0, (now - published).days))
        current_hit = any(term in joined for term in CURRENT_TERMS)
        if ages:
            youngest = min(ages)
            timely = 15 if youngest <= 548 else 10 if youngest <= 913 else (7 if current_hit else 4)
        else:
            timely = 12 if current_hit else 4

        primary_evidence_text = " ".join(_text(item.get("fact_text")) for item in fit_evidence[:12])
        reach_text = primary_evidence_text.casefold()
        flagship_signal = any(term in reach_text for term in FLAGSHIP_TERMS)
        mutual = 4 if len(fit_evidence) >= 1 else 2
        if len(fit_evidence) >= 2:
            mutual += 2
        if flagship_signal:
            mutual += 4
        mutual = max(0, min(10, mutual))

        recipient_kind = _recipient_kind(contact_name, contact_email)
        has_email = bool(_text(contact_email)) and is_plausible_contact_email(_text(contact_email))
        if recipient_kind == "named_person" and has_email:
            reachability = 15 if contact_research else 12
        elif has_email:
            reachability = 8
        elif _text(website):
            reachability = 2
        else:
            reachability = 0

        domains = {
            _source_domain(item.get("source_url"))
            for item in fit_evidence
            if _text(item.get("source_url"))
        }
        domains.discard("")
        providers = {_text(item.get("provider")).lower() for item in fit_evidence if _text(item.get("provider"))}
        high_confidence = any(_text(item.get("confidence")).lower() == "high" for item in fit_evidence)
        if len(domains) >= 2:
            evidence_quality = 10 if (high_confidence or len(providers) >= 2) else 8
        elif len(domains) == 1:
            evidence_quality = 4
        else:
            evidence_quality = 0

        safety = 5 if not any(term in joined for term in BLOCKED_TERMS) else 0
        type_bonus = 5 if partner_type in ALLOWED_PARTNER_TYPES - {"other"} else 0
        components = {
            "mission_alignment": mission,
            "timeliness": timely,
            "editorial_connection": editorial,
            "mutual_value": mutual,
            "reachability": reachability,
            "evidence_quality": evidence_quality,
            "brand_safety": safety,
            "partner_type": type_bonus,
        }
        components["total"] = min(100, sum(components.values()))
        return components

    def create_prospect(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        name = _text(payload.get("organisation_name"))
        partner_type = _text(payload.get("partner_type")).lower()
        summary = _text(payload.get("research_summary"))
        if not name:
            raise PartnerIntelligenceError("Organisation name is required.")
        if partner_type not in ALLOWED_PARTNER_TYPES:
            raise PartnerIntelligenceError("Choose a supported partner type.")
        if any(term in f"{name} {summary}".casefold() for term in BLOCKED_TERMS):
            raise PartnerIntelligenceError("This prospect falls into a blocked partner category.")
        website = _text(payload.get("website"))
        if website:
            website = _safe_url(website)
        contact_email = _text(payload.get("contact_email"))
        contact_key = _normalise_contact(contact_email) or _normalise_contact(website)
        raw_region = _text(payload.get("region"))
        region = normalize_region(raw_region)
        if raw_region and not region:
            raise PartnerIntelligenceError("Choose a supported partner region.")
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            if contact_key and conn.execute(
                "SELECT 1 FROM partner_suppressions WHERE normalized_contact = ?", (contact_key,)
            ).fetchone():
                raise PartnerIntelligenceError("This contact is suppressed and cannot be added for outreach.")
            cursor = conn.execute(
                """INSERT INTO partner_prospects
                   (organisation_name, website, contact_name, contact_email, partner_type, research_summary, region)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (name, website, _text(payload.get("contact_name")), contact_email, partner_type, summary, region),
            )
            prospect_id = int(cursor.lastrowid)
            row = dict(conn.execute("SELECT * FROM partner_prospects WHERE id = ?", (prospect_id,)).fetchone())
            self.database._append_audit_event_conn(conn, entity_type="partner_prospect", entity_id=prospect_id,
                event_type="prospect_created", actor=actor, source="partner_intelligence", before=None, after=row)
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    @staticmethod
    def _follow_up_state(
        *, drafts: List[Dict[str, Any]], outbox_by_draft: Dict[int, Dict[str, Any]],
        outcomes: List[str],
    ) -> Dict[str, Any]:
        """Describe whether a sent pitch is due for one polite follow-up."""
        threshold = _follow_up_after_days()
        state: Dict[str, Any] = {
            "due": False,
            "eligible": False,
            "awaiting_approval": False,
            "draft_id": None,
            "original_draft_id": None,
            "has_follow_up": False,
            "days_since_sent": None,
            "threshold_days": threshold,
            "next_due_at": None,
        }
        originals = [
            draft for draft in drafts
            if draft.get("outbox_id") and not draft.get("follow_up_of_draft_id")
        ]
        originals.sort(key=lambda draft: (
            str((outbox_by_draft.get(int(draft["id"])) or {}).get("sent_at") or ""),
            int(draft.get("id") or 0),
        ))
        original = originals[-1] if originals else None
        if not original:
            return state
        original_outbox = outbox_by_draft.get(int(original["id"])) or {}
        if _text(original_outbox.get("status")).lower() != "sent":
            return state
        state["original_draft_id"] = int(original["id"])
        if any(outcome in TERMINAL_OUTCOMES for outcome in outcomes):
            return state
        follow_ups = [
            draft for draft in drafts
            if draft.get("follow_up_of_draft_id") and str(draft.get("status")) != "retired"
        ]
        if any(
            draft.get("outbox_id")
            and _text((outbox_by_draft.get(int(draft["id"])) or {}).get("status")).lower()
            in ACTIVE_OUTBOX_STATUSES
            for draft in follow_ups
        ):
            state["has_follow_up"] = True
            return state
        pending = next(
            (
                draft for draft in follow_ups
                if not draft.get("outbox_id") and str(draft.get("status")) in {"draft", "approved"}
            ),
            None,
        )
        sent_at = _parse_date(
            original_outbox.get("sent_at") or original_outbox.get("updated_at")
            or original_outbox.get("created_at")
        )
        days = max(0, (datetime.now(timezone.utc) - sent_at).days) if sent_at else 0
        state["days_since_sent"] = days
        if sent_at:
            state["next_due_at"] = (
                sent_at + timedelta(days=threshold)
            ).isoformat().replace("+00:00", "Z")
        if pending:
            state["awaiting_approval"] = True
            state["draft_id"] = int(pending["id"])
            state["has_follow_up"] = True
            state["due"] = True
            return state
        if days >= threshold:
            state["due"] = True
            state["eligible"] = True
        return state

    @staticmethod
    def _recipient_conflicts(
        conn: sqlite3.Connection, contact_email: Any, *, exclude_prospect_id: int = 0,
    ) -> List[Dict[str, Any]]:
        """Return other open prospects sharing this recipient email."""
        key = _normalise_contact(contact_email)
        if not key:
            return []
        previous_factory = conn.row_factory
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """SELECT id, organisation_name, contact_email, status
                   FROM partner_prospects
                   WHERE id != ? AND TRIM(COALESCE(contact_email, '')) != ''""",
                (int(exclude_prospect_id or 0),),
            ).fetchall()
            conflicts: List[Dict[str, Any]] = []
            for row in rows:
                if _normalise_contact(row["contact_email"]) != key:
                    continue
                if _text(row["status"]).lower() in {"rejected", "suppressed"}:
                    continue
                active = conn.execute(
                    """SELECT 1 FROM partner_pitch_drafts d
                       JOIN email_outbox o ON o.id = d.outbox_id
                       WHERE d.prospect_id = ? AND o.status IN ('pending', 'sending', 'retrying', 'sent')
                       LIMIT 1""",
                    (int(row["id"]),),
                ).fetchone()
                conflicts.append({
                    "prospect_id": int(row["id"]),
                    "organisation_name": _text(row["organisation_name"]),
                    "status": _text(row["status"]).lower(),
                    "has_active_outreach": bool(active),
                })
            return conflicts
        finally:
            conn.row_factory = previous_factory

    def get_prospect(self, prospect_id: int) -> Optional[Dict[str, Any]]:
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM partner_prospects WHERE id = ?", (prospect_id,)).fetchone()
            if not row:
                return None
            prospect = dict(row)
            prospect["score"] = json.loads(prospect.pop("score_json") or "{}")
            prospect["evidence"] = [dict(item) for item in conn.execute(
                "SELECT * FROM partner_evidence WHERE prospect_id = ? ORDER BY collected_at DESC, id DESC", (prospect_id,)
            ).fetchall()]
            prospect["drafts"] = [dict(item) for item in conn.execute(
                "SELECT * FROM partner_pitch_drafts WHERE prospect_id = ? ORDER BY version DESC", (prospect_id,)
            ).fetchall()]
            for draft in prospect["drafts"]:
                draft["outcomes"] = [dict(item) for item in conn.execute(
                    "SELECT outcome, notes, created_at FROM partner_outreach_outcomes WHERE pitch_draft_id = ? ORDER BY id DESC",
                    (draft["id"],),
                ).fetchall()]
            prospect["contact_research"] = [dict(item) for item in conn.execute(
                "SELECT * FROM partner_contact_research WHERE prospect_id = ? ORDER BY collected_at DESC, id DESC", (prospect_id,)
            ).fetchall()]
            outreach_statuses = {"approved", "contacted", "responded", "booked", "rejected", "suppressed"}
            queued_drafts = [draft for draft in prospect["drafts"] if draft.get("outbox_id")]
            outbox_by_draft: Dict[int, Dict[str, Any]] = {}
            if queued_drafts:
                for row in conn.execute(
                    """SELECT d.id AS draft_id, o.id, o.status, o.attempts, o.max_attempts,
                              o.last_error, o.created_at, o.updated_at, o.sent_at,
                              o.delivery_status, o.provider_message_id, o.sent_to, o.subject
                       FROM partner_pitch_drafts d JOIN email_outbox o ON o.id = d.outbox_id
                       WHERE d.prospect_id = ?""",
                    (prospect_id,),
                ).fetchall():
                    outbox_by_draft[int(row["draft_id"])] = dict(row)
            latest_queued = sorted(
                queued_drafts,
                key=lambda draft: (str(draft.get("approved_at") or ""), int(draft.get("id") or 0)),
            )[-1] if queued_drafts else None
            latest_outcome = conn.execute(
                "SELECT outcome, notes, created_at FROM partner_outreach_outcomes WHERE prospect_id = ? ORDER BY id DESC LIMIT 1",
                (prospect_id,),
            ).fetchone()
            outcome_rows = [dict(row) for row in conn.execute(
                "SELECT pitch_draft_id, outcome, notes, created_at FROM partner_outreach_outcomes WHERE prospect_id = ? ORDER BY id DESC",
                (prospect_id,),
            ).fetchall()]
            outcome_values = [row["outcome"] for row in outcome_rows]
            if _text(prospect.get("status")).lower() in outreach_statuses or latest_queued:
                outbox = None
                if latest_queued:
                    raw_outbox = outbox_by_draft.get(int(latest_queued["id"]))
                    if raw_outbox:
                        outbox = {
                            key: raw_outbox.get(key)
                            for key in (
                                "id", "status", "attempts", "max_attempts", "last_error",
                                "created_at", "updated_at", "sent_at", "delivery_status",
                                "provider_message_id", "sent_to", "subject",
                            )
                        }
                tracking = {
                    "opens": 0, "clicks": 0, "last_open_at": None,
                    "last_click_at": None, "clicked_urls": [],
                }
                if latest_queued:
                    for row in conn.execute(
                        """SELECT event_type, COUNT(*) AS n, MAX(created_at) AS last_at
                           FROM partner_outreach_events WHERE pitch_draft_id = ?
                           GROUP BY event_type""",
                        (int(latest_queued["id"]),),
                    ).fetchall():
                        if row["event_type"] == "open":
                            tracking["opens"] = int(row["n"] or 0)
                            tracking["last_open_at"] = row["last_at"]
                        elif row["event_type"] == "click":
                            tracking["clicks"] = int(row["n"] or 0)
                            tracking["last_click_at"] = row["last_at"]
                    tracking["clicked_urls"] = [
                        {"url": row["target_url"], "last_clicked_at": row["last_at"]}
                        for row in conn.execute(
                            """SELECT target_url, MAX(created_at) AS last_at
                               FROM partner_outreach_events
                               WHERE pitch_draft_id = ? AND event_type = 'click' AND TRIM(target_url) != ''
                               GROUP BY target_url ORDER BY last_at DESC LIMIT 10""",
                            (int(latest_queued["id"]),),
                        ).fetchall()
                    ]
                prospect["outreach"] = {
                    "is_outreach": True,
                    "status": _text(prospect.get("status")).lower(),
                    "draft_id": int(latest_queued["id"]) if latest_queued else None,
                    "subject": _text(latest_queued.get("subject")) if latest_queued else "",
                    "approved_at": latest_queued.get("approved_at") if latest_queued else None,
                    "outbox": outbox,
                    "latest_outcome": dict(latest_outcome) if latest_outcome else None,
                    "tracking": tracking,
                    "follow_up": self._follow_up_state(
                        drafts=prospect["drafts"],
                        outbox_by_draft=outbox_by_draft,
                        outcomes=outcome_values,
                    ),
                }
            else:
                prospect["outreach"] = {"is_outreach": False, "follow_up": {"due": False}}

            # Per-recipient outreach state keeps multiple gathered recipients independent.
            drafts_by_recipient: Dict[str, List[Dict[str, Any]]] = {}
            for draft in prospect["drafts"]:
                if draft.get("status") == "retired" and not draft.get("outbox_id"):
                    continue
                _, draft_email, _ = self._draft_recipient_fields(draft, prospect)
                key = _normalise_contact(draft_email) or "primary"
                drafts_by_recipient.setdefault(key, []).append(draft)
            recipient_outreach: List[Dict[str, Any]] = []
            for recipient_key, group in drafts_by_recipient.items():
                group.sort(key=lambda item: (int(item.get("version") or 0), int(item.get("id") or 0)), reverse=True)
                with_outbox = [item for item in group if item.get("outbox_id")]
                approved = [item for item in group if item.get("status") == "approved"]
                representative = (with_outbox or approved or group)[0]
                rep_name, rep_email, rep_role = self._draft_recipient_fields(representative, prospect)
                rep_outbox = outbox_by_draft.get(int(representative["id"])) if representative.get("outbox_id") else None
                rep_tracking = {"opens": 0, "clicks": 0, "last_open_at": None, "last_click_at": None, "clicked_urls": []}
                if representative.get("outbox_id"):
                    for event in conn.execute(
                        """SELECT event_type, COUNT(*) AS n, MAX(created_at) AS last_at
                           FROM partner_outreach_events WHERE pitch_draft_id = ? GROUP BY event_type""",
                        (int(representative["id"]),),
                    ).fetchall():
                        if event["event_type"] == "open":
                            rep_tracking["opens"] = int(event["n"] or 0)
                            rep_tracking["last_open_at"] = event["last_at"]
                        elif event["event_type"] == "click":
                            rep_tracking["clicks"] = int(event["n"] or 0)
                            rep_tracking["last_click_at"] = event["last_at"]
                group_ids = {int(item["id"]) for item in group}
                rep_outcome = next((
                    row for row in outcome_rows
                    if row.get("pitch_draft_id") is not None and int(row["pitch_draft_id"]) in group_ids
                ), None)
                group_outcomes = [
                    row["outcome"] for row in outcome_rows
                    if row.get("pitch_draft_id") is None or int(row["pitch_draft_id"]) in group_ids
                ]
                group_outbox_map = {
                    int(item["id"]): outbox_by_draft[int(item["id"])]
                    for item in group if int(item["id"]) in outbox_by_draft
                }
                recipient_outreach.append({
                    "recipient_key": recipient_key,
                    "recipient_name": rep_name,
                    "recipient_email": rep_email,
                    "recipient_role": rep_role,
                    "draft_id": int(representative["id"]),
                    "draft_status": _text(representative.get("status")),
                    "subject": _text(representative.get("subject")),
                    "approved_at": representative.get("approved_at"),
                    "outbox": (
                        {key: rep_outbox.get(key) for key in (
                            "id", "status", "attempts", "max_attempts", "last_error",
                            "created_at", "updated_at", "sent_at", "delivery_status",
                            "provider_message_id", "sent_to", "subject",
                        )} if rep_outbox else None
                    ),
                    "tracking": rep_tracking,
                    "latest_outcome": dict(rep_outcome) if rep_outcome else None,
                    "follow_up": self._follow_up_state(
                        drafts=group,
                        outbox_by_draft=group_outbox_map,
                        outcomes=group_outcomes,
                    ),
                    "draft_count": len(group),
                })
            prospect["outreach_recipients"] = recipient_outreach
            prospect["recipient_conflicts"] = self._recipient_conflicts(
                conn, prospect.get("contact_email"), exclude_prospect_id=prospect_id
            )
            prospect["contact_candidates"] = [candidate for item in conn.execute(
                "SELECT * FROM partner_contact_candidates WHERE prospect_id = ? ORDER BY CASE confidence WHEN 'high' THEN 3 WHEN 'medium' THEN 2 ELSE 1 END DESC, id DESC", (prospect_id,)
            ).fetchall() if not (candidate := dict(item)).get("contact_email") or is_plausible_contact_email(candidate["contact_email"])]
            prospect["strategy"] = json.loads(prospect.pop("strategy_json") or "{}")
            prospect["source_coverage"] = [dict(item) for item in conn.execute(
                """SELECT provider, status, result_count, error_code, completed_at
                   FROM partner_enrichment_runs WHERE prospect_id = ? ORDER BY id DESC""", (prospect_id,)
            ).fetchall()]
            prospect["quality_reviews"] = [dict(item) for item in conn.execute(
                "SELECT * FROM partner_quality_reviews WHERE prospect_id = ? ORDER BY id DESC", (prospect_id,)
            ).fetchall()]
            for evidence_item in prospect["evidence"]:
                evidence_item["quality"] = _evidence_quality(evidence_item)
            fit_evidence = _fit_evidence(prospect["evidence"])
            domains = {
                _source_domain(item["source_url"])
                for item in fit_evidence
            }
            domains.discard("")
            prospect["evidence_health"] = {
                "total": len(prospect["evidence"]),
                "fit_ready": len(fit_evidence),
                "review_required": sum(1 for item in prospect["evidence"] if not item["quality"]["fit_ready"]),
                "stale": sum(1 for item in prospect["evidence"] if not item["quality"]["fresh"]),
                "verified_fit_domains": len(domains),
            }
            for candidate in prospect["contact_candidates"]:
                candidate["recipient_kind"] = (
                    "named_person"
                    if _text(candidate.get("contact_name")) and not _is_generic_contact_name(candidate.get("contact_name"))
                    else "role_inbox"
                )
            fit_score = int(prospect.get("fit_score") or 0)
            recipient_kind = _recipient_kind(prospect.get("contact_name"), prospect.get("contact_email"))
            has_recipient_email = bool(_text(prospect.get("contact_email"))) and is_plausible_contact_email(_text(prospect.get("contact_email")))
            has_recipient = has_recipient_email and recipient_kind != "none"
            named_recipient = recipient_kind == "named_person" and has_recipient
            role_inbox_eligible = (
                recipient_kind == "role_inbox"
                and has_recipient
                and fit_score >= ROLE_INBOX_FALLBACK_MIN_FIT
            )
            recipient_eligible = named_recipient or role_inbox_eligible
            needs_contact_research = (
                bool(_text(prospect.get("contact_name")))
                and recipient_kind != "role_inbox"
                and not prospect["contact_research"]
            )
            pitch_ready = len(domains) >= 2 and (
                (named_recipient and bool(prospect["contact_research"]))
                or role_inbox_eligible
            )
            prospect["readiness"] = {
                "independent_source_domains": len(domains),
                "needs_independent_source": len(domains) < 2,
                "needs_contact": not bool(_text(prospect.get("contact_name"))),
                "needs_contact_research": needs_contact_research,
                "has_recipient": has_recipient,
                "recipient_eligible": recipient_eligible,
                "needs_recipient": not recipient_eligible,
                "role_inbox_fallback": role_inbox_eligible,
                "pitch_ready": pitch_ready,
            }
            prospect["suggested_roles"] = list(
                PARTNER_RECIPIENT_ROLES.get(
                    _text(prospect.get("partner_type")).lower(),
                    PARTNER_RECIPIENT_ROLES["other"],
                )
            )
            tier = _classify_tier(prospect)
            recent_signal = False
            now = datetime.now(timezone.utc)
            for item in fit_evidence:
                published = _parse_date(item.get("published_at"))
                if published and (now - published).days <= 120:
                    recent_signal = True
                    break
            tier_bonus = {"flagship": 6, "growth": 2, "emerging": 0}[tier]
            recipient_bonus = 4 if named_recipient else (2 if role_inbox_eligible else 0)
            priority_score = min(110, fit_score + tier_bonus + recipient_bonus + (2 if recent_signal else 0))
            partner_type = _text(prospect.get("partner_type")).lower()
            score_components = prospect.get("score") or {}
            mission_component = int(score_components.get("mission_alignment") or 0)
            editorial_component = int(score_components.get("editorial_connection") or 0)
            evidence_component = int(score_components.get("evidence_quality") or 0)
            type_ready = partner_type in ALLOWED_PARTNER_TYPES - {"other"}
            alignment_ready = mission_component >= 14 and editorial_component >= 10
            evidence_ready = len(domains) >= 2 and evidence_component >= 8
            recommended = bool(
                recipient_eligible
                and evidence_ready
                and alignment_ready
                and type_ready
                and fit_score >= RECOMMENDED_MIN_FIT
                and _text(prospect.get("status")).lower() not in {
                    "suppressed", "rejected", "approved", "contacted", "responded", "booked",
                }
            )
            reasons: List[str] = []
            if named_recipient:
                reasons.append("Named recipient with verified email")
            elif role_inbox_eligible:
                reasons.append(
                    f"High-fit fallback to a verified team inbox (fit {ROLE_INBOX_FALLBACK_MIN_FIT}+)"
                )
            if len(domains) >= 2:
                reasons.append("Two or more independent public sources")
            if fit_score >= 80:
                reasons.append("Strong evidence-backed fit")
            elif fit_score >= RECOMMENDED_MIN_FIT:
                reasons.append("Fit above recommendation threshold")
            if tier == "flagship":
                reasons.append("Flagship reach opportunity")
            if recent_signal:
                reasons.append("Recent public signal")
            if not recipient_eligible:
                if recipient_kind == "role_inbox" and has_recipient:
                    reasons.append(
                        f"Team inbox fallback needs fit {ROLE_INBOX_FALLBACK_MIN_FIT}+; find a named recipient"
                    )
                else:
                    reasons.append("Needs a verified recipient")
            if not type_ready:
                reasons.append("Classify the partner type before recommending")
            if not alignment_ready:
                reasons.append("Needs clearer mission and editorial alignment")
            if not evidence_ready:
                if len(domains) < 2:
                    reasons.append("Needs a second independent source")
                else:
                    reasons.append("Needs stronger independent-source evidence")
            if fit_score < RECOMMENDED_MIN_FIT:
                reasons.append(f"Fit below recommendation threshold ({RECOMMENDED_MIN_FIT})")
            prospect["tier"] = tier
            prospect["tier_label"] = TIER_LABELS[tier]
            prospect["recipient_kind"] = recipient_kind
            prospect["priority_score"] = priority_score
            prospect["recommendation"] = {
                "recommended": recommended,
                "priority_score": priority_score,
                "reasons": reasons,
                "recipient_kind": recipient_kind,
                "has_recipient": has_recipient,
                "recipient_eligible": recipient_eligible,
                "role_inbox_fallback": role_inbox_eligible,
                "role_inbox_min_fit": ROLE_INBOX_FALLBACK_MIN_FIT,
                "recommended_min_fit": RECOMMENDED_MIN_FIT,
                "pitch_ready": pitch_ready,
            }
            return prospect

    def _refresh_rule_score(self, conn: sqlite3.Connection, prospect_id: int) -> Optional[Dict[str, int]]:
        """Recalculate the transparent rule score from current evidence and recipient state."""
        previous_factory = conn.row_factory
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT * FROM partner_prospects WHERE id = ?", (prospect_id,)).fetchone()
            if not row:
                return None
            evidence = [dict(item) for item in conn.execute(
                "SELECT * FROM partner_evidence WHERE prospect_id = ?", (prospect_id,)
            ).fetchall()]
            contact_research = [dict(item) for item in conn.execute(
                "SELECT * FROM partner_contact_research WHERE prospect_id = ?", (prospect_id,)
            ).fetchall()]
            score = self._score(
                evidence,
                row["partner_type"],
                row["website"] or "",
                row["contact_email"] or "",
                contact_name=row["contact_name"] or "",
                contact_research=contact_research,
                research_summary=row["research_summary"] or "",
            )
            conn.execute(
                "UPDATE partner_prospects SET fit_score = ?, score_json = ? WHERE id = ?",
                (score["total"], json.dumps(score, sort_keys=True), prospect_id),
            )
            return score
        finally:
            conn.row_factory = previous_factory

    @staticmethod
    def _rule_confidence(score: Dict[str, Any]) -> str:
        evidence_quality = int(score.get("evidence_quality") or 0)
        mission = int(score.get("mission_alignment") or 0)
        editorial = int(score.get("editorial_connection") or 0)
        if evidence_quality >= 8 and mission >= 20 and editorial >= 12:
            return "high"
        if evidence_quality >= 4 and mission >= 14:
            return "medium"
        return "low"

    def rescore_prospects(self, *, actor: str, dry_run: bool = False) -> Dict[str, Any]:
        """Recompute transparent rule scores for every prospect, optionally previewing only."""
        before = self.list_prospects()
        before_recommended = sum(
            1 for item in before if (item.get("recommendation") or {}).get("recommended")
        )
        summary: Dict[str, Any] = {
            "dry_run": bool(dry_run),
            "total": len(before),
            "changed": 0,
            "updated": 0,
            "recommended_before": before_recommended,
            "recommended_after": None,
            "items": [],
        }
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            for prospect in before:
                prospect_id = int(prospect["id"])
                score = self._score(
                    prospect.get("evidence") or [],
                    prospect.get("partner_type") or "",
                    prospect.get("website") or "",
                    prospect.get("contact_email") or "",
                    contact_name=prospect.get("contact_name") or "",
                    contact_research=prospect.get("contact_research") or [],
                    research_summary=prospect.get("research_summary") or "",
                )
                confidence = self._rule_confidence(score)
                old_fit = int(prospect.get("fit_score") or 0)
                old_confidence = _text(prospect.get("confidence"))
                old_score = prospect.get("score") or {}
                old_score_total = int(old_score.get("total") or 0)
                changed = old_fit != score["total"] or old_confidence != confidence or old_score != score
                if changed:
                    summary["changed"] += 1
                summary["items"].append({
                    "id": prospect_id,
                    "organisation_name": _text(prospect.get("organisation_name")),
                    "partner_type": _text(prospect.get("partner_type")),
                    "old_fit_score": old_fit,
                    "new_fit_score": score["total"],
                    "old_confidence": old_confidence,
                    "new_confidence": confidence,
                    "old_score_total": old_score_total,
                    "new_score_total": score["total"],
                    "changed": changed,
                })
                if not dry_run:
                    conn.execute(
                        """UPDATE partner_prospects
                           SET fit_score = ?, score_json = ?, confidence = ?,
                               updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1
                           WHERE id = ?""",
                        (score["total"], json.dumps(score, sort_keys=True), confidence, prospect_id),
                    )
                    if changed:
                        self.database._append_audit_event_conn(
                            conn,
                            entity_type="partner_prospect",
                            entity_id=prospect_id,
                            event_type="prospect_rescored",
                            actor=actor,
                            source="partner_intelligence",
                            before={"fit_score": old_fit, "confidence": old_confidence, "score": old_score},
                            after={"fit_score": score["total"], "confidence": confidence, "score": score},
                        )
                    summary["updated"] += 1
            if not dry_run:
                conn.commit()
        if not dry_run:
            after = self.list_prospects()
            summary["recommended_after"] = sum(
                1 for item in after if (item.get("recommendation") or {}).get("recommended")
            )
            tier_counts: Dict[str, int] = {}
            fit_buckets = {"0-49": 0, "50-69": 0, "70-84": 0, "85+": 0}
            for item in after:
                tier = _text(item.get("tier")) or "unknown"
                tier_counts[tier] = tier_counts.get(tier, 0) + 1
                fit = int(item.get("fit_score") or 0)
                bucket = "0-49" if fit < 50 else "50-69" if fit < 70 else "70-84" if fit < 85 else "85+"
                fit_buckets[bucket] += 1
            summary["tier_counts_after"] = tier_counts
            summary["fit_buckets_after"] = fit_buckets
        return summary

    def recommended_prospects(
        self, prospects: Optional[List[Dict[str, Any]]] = None
    ) -> List[Dict[str, Any]]:
        """Return only recommended partners (recipient + evidence + fit), highest priority first."""
        items = prospects if prospects is not None else self.list_prospects()
        recommended = [
            item for item in items
            if (item.get("recommendation") or {}).get("recommended")
        ]
        recommended.sort(
            key=lambda item: (
                -int((item.get("recommendation") or {}).get("priority_score") or 0),
                -int(item.get("fit_score") or 0),
                _text(item.get("organisation_name")).casefold(),
                int(item.get("id") or 0),
            )
        )
        return recommended

    def enrich_from_free_sources(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        """Run bounded public providers and normalize their results into retained evidence."""
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        website = _text(prospect.get("website"))
        if not website:
            raise PartnerIntelligenceError("Add the organisation website before running public-source enrichment.")
        client = self.public_source_factory()
        orcid_ids: List[str] = []
        provider_calls = (
            ("first_party", lambda: client.first_party(prospect["organisation_name"], website)),
            ("media_feeds", lambda: client.media_feeds(prospect["organisation_name"], website)),
            ("wikidata", lambda: client.wikidata(prospect["organisation_name"])),
            ("openalex", lambda: client.openalex(prospect["organisation_name"])),
            ("crossref", lambda: client.crossref(prospect["organisation_name"])),
            ("gdelt", lambda: client.gdelt(prospect["organisation_name"])),
            ("orcid", lambda: client.orcid(orcid_ids, prospect["organisation_name"])),
        )
        for provider, operation in provider_calls:
            result_count, status, error_code = 0, "empty", ""
            try:
                result = operation()
                orcid_ids.extend(result.discovered_orcid_ids)
                website_host = (urlparse(website).hostname or "").casefold().removeprefix("www.")
                for item in result.evidence:
                    provider_name = _text(item.provider).lower()
                    item_host = (urlparse(_text(item.source_url)).hostname or "").casefold().removeprefix("www.")
                    if provider_name in {"first_party", "first_party_jsonld", "media_feeds"} and website_host:
                        if not (item_host == website_host or item_host.endswith(f".{website_host}") or website_host.endswith(f".{item_host}")):
                            continue
                    if provider_name in AUTOMATED_EVIDENCE_PROVIDERS and not _is_clean_evidence_fact(item.fact_text):
                        continue
                    try:
                        self.add_evidence(prospect_id, {
                            "source_url": item.source_url, "source_title": item.source_title,
                            "fact_text": item.fact_text, "published_at": item.published_at,
                            "provider": item.provider, "evidence_type": item.evidence_type,
                            "confidence": item.confidence,
                        }, actor=actor)
                        result_count += 1
                    except PartnerIntelligenceError:
                        pass
                for item in result.contacts:
                    if item.contact_email and not is_plausible_contact_email(item.contact_email):
                        continue
                    source_url = item.source_url
                    if not item.contact_email:
                        suffix = hashlib.sha256(f"{item.contact_name}|{item.role_title}".encode()).hexdigest()[:10]
                        source_url = f"{source_url}#contact-{suffix}"
                    with self.database._connect() as conn:
                        if item.contact_email and conn.execute("SELECT 1 FROM partner_suppressions WHERE normalized_contact = ?", (_normalise_contact(item.contact_email),)).fetchone():
                            continue
                        cursor = conn.execute(
                            """INSERT OR IGNORE INTO partner_contact_candidates
                               (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                                evidence_text, provider, verification_status)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (prospect_id, item.contact_name, item.contact_email, item.role_title, item.confidence,
                             source_url, item.evidence_text, item.provider, item.verification_status),
                        )
                        result_count += int(bool(cursor.rowcount)); conn.commit()
                status = "completed"
                error_code = "" if result_count else "no_results"
            except (PartnerSourceError, ValueError, TypeError):
                status, error_code = "failed", "provider_unavailable"
            with self.database._connect() as conn:
                conn.execute("""INSERT INTO partner_enrichment_runs
                    (prospect_id, provider, status, result_count, error_code) VALUES (?, ?, ?, ?, ?)""",
                    (prospect_id, provider, status, result_count, error_code))
                conn.commit()
        self.database.append_audit_event(entity_type="partner_prospect", entity_id=prospect_id,
            event_type="public_sources_enriched", actor=actor, source="partner_intelligence",
            after={"providers": list(default_public_providers())})
        return self.get_prospect(prospect_id) or {}

    def enrich_from_public_web(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        """Research an organisation and retain only source-backed public facts and emails."""
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        errors: List[str] = []
        try:
            research = research_guest_from_google_search({
                "full_name": prospect["organisation_name"], "website": prospect.get("website", "")
            })
            existing = {item["source_hash"] for item in prospect["evidence"]}
            for source in research.get("sources", []):
                fact = _text(source.get("description")) or _text((source.get("evidence") or [""])[0])
                url = _text(source.get("url"))
                digest = hashlib.sha256(f"{url}|{fact}".encode()).hexdigest()
                if url and len(fact) >= 20 and digest not in existing:
                    try:
                        self.add_evidence(prospect_id, {
                            "source_url": url, "source_title": source.get("title") or url, "fact_text": fact,
                            "provider": "public_web", "evidence_type": "public_web_result", "confidence": "medium",
                        }, actor=actor)
                        existing.add(digest)
                    except PartnerIntelligenceError:
                        pass
        except Exception as exc:
            errors.append(str(exc))
        website = _text(prospect.get("website"))
        if website:
            try:
                self._discover_public_contacts(prospect_id, website, actor=actor)
            except Exception as exc:
                errors.append(str(exc))
        try:
            self._discover_public_articles(prospect_id, prospect, actor=actor)
        except Exception as exc:
            errors.append(str(exc))
        updated = self.get_prospect(prospect_id) or {}
        if errors and not updated.get("evidence") and not updated.get("contact_candidates"):
            raise PartnerIntelligenceError(
                "Public research could not find reliable sources: " + "; ".join(errors)
            )
        return updated

    @staticmethod
    def _decode_cloudflare_email(encoded: str) -> str:
        value = _text(encoded)
        if len(value) < 4 or len(value) % 2:
            return ""
        try:
            raw = bytes.fromhex(value)
        except ValueError:
            return ""
        if len(raw) < 2:
            return ""
        key = raw[0]
        return "".join(chr(byte ^ key) for byte in raw[1:])

    @staticmethod
    def _page_evidence_fact(title: str, plain: str, page_html: str = "") -> str:
        """Build a clean, attributable first-party page fact from metadata or clean sentences."""
        title = re.sub(r"\s+", " ", _text(title)).strip()
        meta = ""
        for pattern in (
            r"<meta[^>]+(?:name|property)\s*=\s*[\"'](?:description|og:description)[\"'][^>]*content\s*=\s*[\"']([^\"']+)[\"']",
            r"<meta[^>]+content\s*=\s*[\"']([^\"']+)[\"'][^>]*(?:name|property)\s*=\s*[\"'](?:description|og:description)[\"']",
        ):
            match = re.search(pattern, str(page_html or ""), flags=re.I)
            if match:
                meta = re.sub(r"\s+", " ", html_unescape(match.group(1))).strip()
                break
        candidates: List[str] = []
        if meta:
            candidates.append((f"{title}: {meta}" if title else meta)[:480])
        sentences = [
            sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", str(plain or ""))
            if 30 <= len(sentence.strip()) <= 260
        ]
        clean_sentences = [sentence for sentence in sentences if _is_clean_evidence_fact(sentence)][:3]
        if clean_sentences:
            body = " ".join(clean_sentences)
            candidates.append((f"{title}: {body}" if title and title.casefold() not in body.casefold() else body)[:480])
        for candidate in candidates:
            cleaned = re.sub(r"\s+", " ", candidate).strip()
            if len(cleaned) >= 20 and _is_clean_evidence_fact(cleaned):
                return cleaned[:480].rstrip()
        return ""

    @staticmethod
    def _normalize_page_html(raw_html: str) -> str:
        """Decode embedded JavaScript/JSON unicode escapes so contact markup can be parsed."""
        text = str(raw_html or "")
        if "\\u" in text or "u003" in text:
            text = re.sub(
                r"\\+u([0-9a-fA-F]{4})",
                lambda match: chr(int(match.group(1), 16)),
                text,
            )
            text = text.replace('\\"', '"').replace("\\/", "/")
        return text

    @staticmethod
    def _published_contact_emails(html: str) -> Dict[str, str]:
        """Extract published contact emails, including mailto and Cloudflare-protected ones."""
        page = html_unescape(str(html or ""))
        page = re.sub(r"(?:\\+u003[ce]|u003[ce])", "", page, flags=re.I)
        found: Dict[str, str] = {}
        for encoded in re.findall(r"data-cfemail=[\"']([0-9a-fA-F]+)[\"']", page):
            decoded = PartnerIntelligence._decode_cloudflare_email(encoded).strip()
            if "@" in decoded:
                found[decoded.casefold()] = decoded
        for encoded in re.findall(r"/cdn-cgi/l/email-protection#([0-9a-fA-F]+)", page):
            decoded = PartnerIntelligence._decode_cloudflare_email(encoded).strip()
            if "@" in decoded:
                found[decoded.casefold()] = decoded
        mailto_values = re.findall(r"href=[\"']mailto:([^\"']+)[\"']", page, re.I)
        for value in mailto_values:
            target = unquote(value).split("?", 1)[0]
            for email in re.split(r"[,;\s]+", target):
                if "@" in email:
                    found[email.strip("<>()[]\"'.,;: ").casefold()] = email.strip("<>()[]\"'.,;: ")
        for email in re.findall(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", page, re.I):
            found[email.casefold()] = email
        query = parse_qs(urlparse(page).query)
        for values in query.values():
            for value in values:
                if "@" in value and "." in value.rsplit("@", 1)[-1]:
                    found[value.casefold()] = value
        return found

    @staticmethod
    def _visible_text(fragment: str) -> str:
        text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", str(fragment or ""))
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        return re.sub(r"\s+", " ", html_unescape(text)).strip()

    @staticmethod
    def _looks_like_person_name(value: Any) -> bool:
        name = re.sub(r"\s+", " ", _text(value)).strip(" ,.-")
        name = re.sub(r"^(?:(?:Dr|Mr|Mrs|Ms|Prof)\.?\s+)", "", name, flags=re.I)
        if not name or _is_generic_contact_name(name):
            return False
        if any(term in name.casefold() for term in (
            "press", "publishing", "group", "team", "department", "office", "contact",
            "privacy", "policy", "terms", "support", "founder", "director", "chief",
            "executive", "manager", "head", "officer", "lead", "president", "chair",
            "trustee", "board", "partnership", "communications", "marketing", "advisory",
            "council", "counsel", "committee", "program", "programme", "institute", "school",
            "university", "college", "media", "news", "magazine", "journal", "agency",
            "studios", "company", "organisation", "organization", "association", "society",
        )):
            return False
        parts = name.split()
        if not 2 <= len(parts) <= 3:
            return False
        if any(part.isupper() for part in parts):
            return False
        return all(re.fullmatch(r"[A-Z][A-Za-z'’\-]+", part) for part in parts)

    @staticmethod
    def _looks_like_role(value: Any) -> bool:
        role = re.sub(r"\s+", " ", _text(value)).strip(" ,.-")
        if not 2 <= len(role) <= 65:
            return False
        lowered = role.casefold()
        if role.count(",") > 1 or "|" in role and len(role) > 55:
            return False
        if re.search(
            r"\b(?:joined|became|part of|has been|have been|is a|was a|works? (?:as|at)|"
            r"serves as|team in|since|graduated|brings|provides|oversees|reports? to|"
            r"that provides|who (?:is|was|has|leads|joined))\b",
            lowered,
        ):
            return False
        if role.endswith((" in", " and", " of", " the", " a", " an", " to", " for", " with")):
            return False
        return any(term in lowered for term in ROLE_TITLE_TERMS)

    @staticmethod
    def _email_role_from_local(local: str) -> str:
        value = re.sub(r"[^a-z0-9]", "", str(local or "").casefold())
        if not value:
            return ""
        if value.startswith("corporate"):
            return "Corporate partnerships team"
        if any(term in value for term in ("press", "media", "journal")):
            return "Press / media team"
        if "partner" in value or "collaborat" in value or "sponsor" in value:
            return "Partnerships team"
        if any(term in value for term in ("communication", "comms", "publicrelation")):
            return "Communications team"
        if "marketing" in value:
            return "Marketing team"
        if "fundrais" in value:
            return "Fundraising team"
        if "supporter" in value or value in {"friends"}:
            return "Supporter care team"
        if value in {"education", "schools", "training"}:
            return "Education team"
        if value in {"clinic", "clinical", "counselling", "counseling"}:
            return "Clinical team"
        if value in {"donations", "donate", "giving"}:
            return "Donations team"
        if value in {"research", "policy", "campaigns", "campaign"}:
            return f"{value.title()} team"
        if value in {"orders", "events", "volunteers", "volunteer"}:
            return f"{value.title()} team"
        if value in {"wales", "scotland", "ni", "northernireland"}:
            return f"{'Northern Ireland' if value in {'ni', 'northernireland'} else value.title()} team"
        if value in {"founder", "cofounder"}:
            return "Founder"
        if value in {
            "hello", "info", "information", "contact", "enquiries", "enquiry", "general",
            "admin", "office", "reception", "team", "mail", "email", "connect", "support",
            "help", "ask",
        }:
            return "General enquiries"
        return ""

    @staticmethod
    def _wordpress_contact_pages(api_root: str, host: str) -> List[tuple[str, str, str]]:
        """Read a bounded set of WordPress REST pages that may hold public contact details."""
        pages: List[tuple[str, str, str]] = []
        seen: set[str] = set()
        root = _text(api_root).rstrip("/")
        if not root or not root.startswith(("http://", "https://")):
            return pages
        if not root.endswith("/wp/v2/pages"):
            root = f"{root}/wp/v2/pages"
        queries = ("contact", "partnerships", "media enquiries", "press", "leadership")
        for term in queries:
            if len(pages) >= 8:
                break
            url = (
                f"{root}?search={quote_plus(term)}&per_page=2"
                "&_fields=link,title,content,excerpt,acf,modified"
            )
            try:
                request = Request(
                    url,
                    headers={"User-Agent": "MirrorTalkPartnerResearch/1.0", "Accept": "application/json"},
                )
                with urlopen(request, timeout=6) as response:
                    raw = response.read(600_000).decode("utf-8", errors="ignore")
                items = json.loads(raw)
                if not isinstance(items, list):
                    continue
            except Exception:
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                link = _text(item.get("link"))
                parsed = urlparse(link)
                if (
                    parsed.scheme not in {"http", "https"}
                    or (parsed.hostname or "").casefold().removeprefix("www.") != host
                    or link in seen
                ):
                    continue
                lower_link = link.casefold()
                if any(term in lower_link for term in (
                    "sample-page", "hello-world", "privacy-policy", "cookie-policy",
                    "terms-and-conditions", "terms-of-use", "disclaimer", "wp-login",
                )):
                    continue
                seen.add(link)
                pieces: List[str] = []

                def collect(value: Any) -> None:
                    if isinstance(value, dict):
                        for child in value.values():
                            collect(child)
                    elif isinstance(value, list):
                        for child in value:
                            collect(child)
                    elif isinstance(value, str) and len(value.strip()) > 2:
                        pieces.append(value)

                content = item.get("content")
                if isinstance(content, dict):
                    pieces.append(str(content.get("rendered") or ""))
                excerpt = item.get("excerpt")
                if isinstance(excerpt, dict):
                    pieces.append(str(excerpt.get("rendered") or ""))
                collect(item.get("acf"))
                fragment = "\n".join(pieces)[:180_000]
                if not fragment.strip():
                    continue
                title_value = item.get("title")
                title_text = (
                    title_value.get("rendered", "") if isinstance(title_value, dict) else str(title_value or "")
                )
                pages.append((link, fragment, PartnerIntelligence._visible_text(title_text)))
        return pages

    @staticmethod
    def _candidate_quality(candidate: Dict[str, Any]) -> tuple:
        confidence = {"high": 3, "medium": 2, "low": 1}
        role = _text(candidate.get("role_title")).casefold()
        role_rank = 2 if any(term in role for term in DECISION_MAKER_ROLE_TERMS) else (
            1 if role and role not in {"published organisation contact", "published contact", "general enquiries"} else 0
        )
        return (
            1 if candidate.get("selected_at") else 0,
            confidence.get(_text(candidate.get("confidence")).lower(), 0),
            1 if _text(candidate.get("contact_name")) else 0,
            role_rank,
            1 if _text(candidate.get("provider")).lower() in {"public_web", "first_party_jsonld"} else 0,
            len(_text(candidate.get("evidence_text"))),
            int(candidate.get("id") or 0),
        )

    def _upsert_public_candidate(
        self,
        conn: sqlite3.Connection,
        prospect_id: int,
        *,
        contact_name: str,
        contact_email: str,
        role_title: str,
        confidence: str,
        source_url: str,
        evidence_text: str,
    ) -> int:
        """Consolidate one published email into a single best candidate row."""
        conn.row_factory = sqlite3.Row
        rows = [
            dict(row) for row in conn.execute(
                """SELECT * FROM partner_contact_candidates
                   WHERE prospect_id = ? AND lower(trim(contact_email)) = ?""",
                (prospect_id, contact_email.casefold()),
            ).fetchall()
        ]
        incoming = {
            "prospect_id": prospect_id,
            "contact_name": contact_name,
            "contact_email": contact_email,
            "role_title": role_title,
            "confidence": confidence,
            "source_url": source_url,
            "evidence_text": evidence_text,
            "provider": "public_web",
            "verification_status": "published",
            "selected_at": None,
        }
        if not rows:
            cursor = conn.execute(
                """INSERT INTO partner_contact_candidates
                   (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                    evidence_text, provider, verification_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'public_web', 'published')""",
                (prospect_id, contact_name, contact_email, role_title, confidence, source_url, evidence_text),
            )
            return int(bool(cursor.rowcount))
        winner = max(rows, key=self._candidate_quality)
        incoming_quality = self._candidate_quality(incoming)
        winner_quality = self._candidate_quality(winner)
        merged = dict(winner)
        if incoming_quality > winner_quality:
            merged.update({
                "contact_name": contact_name or _text(winner.get("contact_name")),
                "role_title": role_title or _text(winner.get("role_title")),
                "confidence": confidence,
                "source_url": source_url,
                "evidence_text": evidence_text,
                "provider": "public_web",
            })
        else:
            if not _text(winner.get("contact_name")) and _text(contact_name):
                merged["contact_name"] = contact_name
            if _text(winner.get("role_title")).casefold() in {
                "", "published contact", "published organisation contact", "general enquiries",
            } and role_title:
                merged["role_title"] = role_title
        changed = any(str(merged.get(key) or "") != str(winner.get(key) or "") for key in (
            "contact_name", "role_title", "confidence", "source_url", "evidence_text", "provider",
        ))
        conn.execute(
            """UPDATE partner_contact_candidates
               SET contact_name = ?, role_title = ?, confidence = ?, source_url = ?,
                   evidence_text = ?, provider = ?
               WHERE id = ?""",
            (
                merged.get("contact_name") or "", merged.get("role_title") or "",
                merged.get("confidence") or "medium", merged.get("source_url") or "",
                merged.get("evidence_text") or "", merged.get("provider") or "public_web",
                int(winner["id"]),
            ),
        )
        for row in rows:
            if row["id"] != winner["id"]:
                conn.execute("DELETE FROM partner_contact_candidates WHERE id = ?", (int(row["id"]),))
        return 1 if changed or len(rows) > 1 else 0

    @classmethod
    def _extract_public_contact_context(cls, page_html: str, email: str) -> tuple[str, str]:
        """Extract a named contact and role only when clearly tied to the published email."""
        page = html_unescape(str(page_html or ""))
        email_key = _text(email).casefold()
        if not email_key:
            return "", ""
        marker = page.casefold().find(email_key)
        if marker >= 0:
            segment = page[max(0, marker - 800):marker]
            headings = [
                heading for heading in re.finditer(
                    r"(?is)<(?:h[2-4]|strong|b)[^>]*>\s*([^<]{3,70}?)\s*</(?:h[2-4]|strong|b)>",
                    segment,
                )
                if marker - (max(0, marker - 800) + heading.end()) <= 500
            ]
            for heading in reversed(headings):
                name = cls._visible_text(heading.group(1))
                if not cls._looks_like_person_name(name):
                    continue
                after = segment[heading.end():]
                role_match = re.search(
                    r"(?is)<(?:p|span|em)[^>]*>\s*([^<]{3,90}?)\s*</(?:p|span|em)>",
                    after,
                )
                role = cls._visible_text(role_match.group(1)) if role_match else ""
                if role and cls._looks_like_role(role):
                    return name, role
        for raw in re.findall(r"(?is)<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", page):
            try:
                data = json.loads(html_unescape(raw).strip())
            except (TypeError, ValueError):
                continue
            stack: List[Any] = data if isinstance(data, list) else [data]
            while stack:
                obj = stack.pop()
                if isinstance(obj, list):
                    stack.extend(obj)
                    continue
                if not isinstance(obj, dict):
                    continue
                graph = obj.get("@graph")
                if isinstance(graph, list):
                    stack.extend(graph)
                obj_email = _text(obj.get("email")).removeprefix("mailto:").casefold()
                if obj_email == email_key:
                    name = _text(obj.get("name"))
                    role = _text(obj.get("jobTitle"))
                    if cls._looks_like_person_name(name):
                        return name, role
        for match in re.finditer(r"(?is)<a\b[^>]*href=[\"']mailto:([^\"']+)[\"'][^>]*>(.*?)</a>", page):
            href_email = unquote(match.group(1)).split("?", 1)[0].strip().casefold()
            if href_email != email_key:
                continue
            label = cls._visible_text(match.group(2))
            label = re.sub(r"^(?:e-?mail|contact|write to|reach)\s+", "", label, flags=re.I).strip(" ,.-")
            if cls._looks_like_person_name(label):
                return label, "Published contact"
            named = re.match(r"^(.{2,60}?)\s*[,\-–—|·]\s*(.{2,60})$", label)
            if named and cls._looks_like_person_name(named.group(1)) and cls._looks_like_role(named.group(2)):
                return named.group(1).strip(), named.group(2).strip()
        plain = cls._visible_text(page)
        for match in re.finditer(re.escape(email_key), plain, re.I):
            window = plain[max(0, match.start() - 240):match.end() + 240]
            for candidate in re.finditer(
                r"([A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’\-]+){1,2})\s*"
                r"(?:[,\-–—|·]|\s+is\s+|\s+serves as\s+|\s+leads\s+)\s*"
                r"([A-Za-z][A-Za-z &/–\-]{2,60})",
                window,
            ):
                name, role = candidate.group(1).strip(), candidate.group(2).strip()
                if cls._looks_like_person_name(name) and cls._looks_like_role(role):
                    return name, role
            for candidate in re.finditer(
                r"([A-Z][A-Za-z ]{2,50}(?:Director|Manager|Lead|Head|Officer|Founder|Partner|Publicist|Agent|President|Chief)[A-Za-z ]{0,25})"
                r"\s*[,\-–—|]\s*([A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’\-]+){1,2})",
                window,
            ):
                role, name = candidate.group(1).strip(), candidate.group(2).strip()
                if cls._looks_like_person_name(name) and cls._looks_like_role(role):
                    return name, role
        if plain:
            plain_key = email_key
            idx = plain.casefold().find(plain_key)
            if idx >= 0:
                before = plain[max(0, idx - 220):idx]
                role_match = re.search(
                    r"(?:contact|email|e-mail)\s+(founder|co-founder|chief executive|ceo|executive director|director|head of [a-z &]{2,40}|partnerships|press|media)\s*[:：-]?\s*$",
                    before, flags=re.I,
                )
                if role_match:
                    role_label = role_match.group(1).strip()
                    role_label = role_label if any(ch.isupper() for ch in role_label[1:]) else role_label.title()
                    local = email_key.split("@", 1)[0]
                    generic_locals = {"info", "hello", "contact", "team", "admin", "office", "press", "media", "partnerships", "partners"}
                    name = local.split(".", 1)[0].title() if re.fullmatch(r"[A-Za-z]{3,18}", local) and local.casefold() not in generic_locals else ""
                    return name, role_label
                near = plain[max(0, idx - 110):idx]
                if re.search(
                    r"(?:press|media)\s+(?:enquir|inquir|contact|office|request|team|release)|"
                    r"for\s+(?:press|media|journalists)|journalists?\b|imprensa|prensa|presse|"
                    r"pressekontakt|pressestelle|medienkontakt",
                    near, flags=re.I,
                ):
                    return "", "Press / media team"
        return "", ""

    @staticmethod
    def _sitemap_contact_urls(origin: str, host: str) -> List[str]:
        """Read public sitemaps (bounded) to find people, partnerships, press, and contact pages."""
        queue = [f"{origin}/{name}" for name in (
            "sitemap.xml", "sitemap_index.xml", "wp-sitemap.xml", "sitemap-index.xml", "sitemap1.xml",
        )]
        seen_maps: set[str] = set()
        found: List[str] = []
        maps_read = 0
        strong_terms = (
            "contact", "get-in-touch", "partner", "press", "media", "newsroom", "team",
            "people", "leadership", "board", "governance", "trustee", "management",
            "executive", "our-organisation", "who-we-are", "founder", "staff", "directory",
            "imprensa", "contato", "prensa", "presse", "kontakt", "contacto",
        )
        while queue and maps_read < 4 and len(found) < 12:
            sitemap_url = queue.pop(0)
            if sitemap_url in seen_maps:
                continue
            seen_maps.add(sitemap_url)
            maps_read += 1
            try:
                request = Request(
                    sitemap_url,
                    headers={
                        "User-Agent": "MirrorTalkPartnerResearch/1.0",
                        "Accept": "application/xml,text/xml",
                    },
                )
                with urlopen(request, timeout=5) as response:
                    raw = response.read(400_000).decode("utf-8", errors="ignore")
            except Exception:
                continue
            locs = [html_unescape(item).strip() for item in re.findall(
                r"<loc[^>]*>\s*(.*?)\s*</loc>", raw, flags=re.I | re.S
            )]
            for loc in locs[:200]:
                if not loc.startswith(("http://", "https://")):
                    continue
                parsed = urlparse(loc)
                link_host = (parsed.hostname or "").casefold().removeprefix("www.")
                if link_host != host:
                    continue
                lower_path = parsed.path.casefold()
                if loc.casefold().endswith(".xml") or "sitemap" in lower_path:
                    if len(queue) < 4 and loc not in seen_maps and loc not in queue:
                        queue.append(loc)
                    continue
                if any(term in lower_path for term in strong_terms) and loc not in found:
                    found.append(loc)
        return found[:12]

    @staticmethod
    def _page_contact_links(final_url: str, page_html: str, host: str) -> List[tuple[int, str]]:
        """Find internal contact/people/partnership/press links, promoting likely pages."""
        strong_terms = (
            "contact", "contact-us", "contacto", "contato", "get-in-touch", "partner",
            "partnership", "team", "people", "our-people", "leadership", "press", "media",
            "newsroom", "media-centre", "media-center", "board", "directors", "trustee",
            "governance", "management", "executive", "communications", "spokes", "expert",
            "staff", "directory", "ambassador", "founder", "who-we-are", "our-organisation",
            "imprensa", "prensa", "presse", "kontakt", "equipe", "quem-somos",
        )
        support_terms = ("about", "our-story", "mission", "impact", "what-we-do", "who we are")
        skip_terms = (
            "/privacy", "/cookie", "/terms", "/login", "/sign-in", "/signup", "/cart",
            "/checkout", "/donate", "/shop", "/wp-admin", "/wp-login", "/wp-json",
            "/wp-content", "/account", "/search", "/feed", "/tag/", "/category/",
            "/author/", "/comments", "/share", "/print", "javascript:",
        )
        skip_extensions = (
            ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".pdf", ".zip", ".mp4",
            ".mp3", ".webm", ".css", ".js", ".xml", ".json", ".doc", ".docx", ".xls", ".xlsx",
        )
        best: Dict[str, tuple[int, str]] = {}
        for match in re.finditer(r"(?is)<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", page_html):
            value = html_unescape(match.group(1)).strip()
            if not value or value.startswith(("mailto:", "tel:", "javascript:", "#")):
                continue
            link = urljoin(final_url, value).split("#", 1)[0]
            parsed = urlparse(link)
            if parsed.scheme not in {"http", "https"}:
                continue
            link_host = (parsed.hostname or "").casefold().removeprefix("www.")
            if link_host != host:
                continue
            path = parsed.path.casefold()
            if not path or path == "/":
                continue
            if any(path.endswith(ext) for ext in skip_extensions):
                continue
            if any(term in path for term in skip_terms):
                continue
            anchor = re.sub(r"\s+", " ", html_unescape(re.sub(r"(?s)<[^>]+>", " ", match.group(2) or ""))).strip().casefold()
            haystack = f"{path} {anchor}"
            if any(term in haystack for term in strong_terms):
                score = 9
            elif any(term in haystack for term in support_terms):
                score = 5
            else:
                continue
            key = link.rstrip("/")
            existing = best.get(key)
            if existing is None or score > existing[0]:
                best[key] = (score, key)
        ranked = sorted(((score, link) for score, link in best.values()), key=lambda item: -item[0])
        return ranked[:18]

    def _discover_public_contacts(self, prospect_id: int, website: str, *, actor: str) -> int:
        """Crawl public contact/team/partnership pages and WordPress REST pages for recipients."""
        from urllib.robotparser import RobotFileParser

        parsed = urlparse(website)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return 0
        origin = f"{parsed.scheme}://{parsed.netloc}"
        host = (parsed.hostname or "").casefold().removeprefix("www.")
        robots = RobotFileParser()
        try:
            robots.set_url(f"{origin}/robots.txt")
            with urlopen(Request(f"{origin}/robots.txt", headers={"User-Agent": "MirrorTalkPartnerResearch/1.0"}), timeout=5) as response:
                robots.parse(response.read(100_000).decode("utf-8", errors="ignore").splitlines())
        except Exception:
            robots = None

        queue: List[tuple[int, int, str]] = []
        queued_keys: set[str] = set()
        sequence = 0

        def add(link: str, score: int) -> None:
            nonlocal sequence
            clean = str(link or "").split("#", 1)[0].strip()
            if not clean.startswith(("http://", "https://")):
                return
            parsed_link = urlparse(clean)
            if parsed_link.scheme not in {"http", "https"}:
                return
            if (parsed_link.hostname or "").casefold().removeprefix("www.") != host:
                return
            path = parsed_link.path.casefold()
            if any(path.endswith(ext) for ext in (".jpg", ".png", ".svg", ".pdf", ".zip", ".mp4", ".css", ".js")):
                return
            if any(term in path for term in ("/wp-admin", "/wp-login", "/wp-content", "/wp-json", "/login", "/sign-in", "/cart", "/checkout")):
                return
            key = clean.rstrip("/") or clean
            if key in queued_keys:
                return
            queued_keys.add(key)
            sequence += 1
            queue.append((-int(score), sequence, clean))

        add(website, 12)
        for path, score in (
            ("contact", 8), ("contact-us", 8), ("contactus", 8), ("get-in-touch", 8),
            ("corporate-partnerships", 7), ("partnerships", 7), ("partner-with-us", 7),
            ("press", 7), ("press-office", 7), ("media", 7), ("media-centre", 7),
            ("media-center", 7), ("newsroom", 7), ("team", 6), ("our-team", 6),
            ("people", 6), ("our-people", 6), ("leadership", 6), ("leadership-team", 6),
            ("board", 6), ("board-of-directors", 6), ("trustees", 6), ("governance", 6),
            ("our-organisation", 5), ("who-we-are", 5), ("about", 3), ("about-us", 3),
        ):
            add(urljoin(origin + "/", path), score)
        for sitemap_link in self._sitemap_contact_urls(origin, host):
            add(sitemap_link, 4)

        max_pages = 26
        visited: set[str] = set()
        pages: List[Dict[str, Any]] = []
        wp_api = ""
        while queue and len(visited) < max_pages:
            queue.sort()
            _, _, url = queue.pop(0)
            key = url.casefold()
            if key in visited:
                continue
            visited.add(key)
            parsed_url = urlparse(url)
            if parsed_url.scheme not in {"http", "https"} or (parsed_url.hostname or "").casefold().removeprefix("www.") != host:
                continue
            if robots is not None and not robots.can_fetch("MirrorTalkPartnerResearch/1.0", url):
                continue
            try:
                request = Request(
                    url,
                    headers={
                        "User-Agent": "MirrorTalkPartnerResearch/1.0",
                        "Accept": "text/html,application/xhtml+xml",
                    },
                )
                with urlopen(request, timeout=6) as response:
                    raw = response.read(450_000)
                    final_url = str(getattr(response, "geturl", lambda: url)() or url)
                final_parsed = urlparse(final_url)
                if (final_parsed.hostname or "").casefold().removeprefix("www.") != host:
                    continue
                page_html = self._normalize_page_html(raw.decode("utf-8", errors="ignore"))
            except Exception:
                continue
            if not page_html or len(page_html) < 80:
                continue
            if not wp_api:
                wp_match = re.search(
                    r'<link[^>]+rel=["\']https://api\.w\.org/["\'][^>]+href=["\']([^"\']+)["\']',
                    page_html, re.I,
                ) or re.search(
                    r'<link[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\']https://api\.w\.org/["\']',
                    page_html, re.I,
                )
                if wp_match:
                    wp_api = html_unescape(wp_match.group(1)).strip()
            title_match = re.search(r"(?is)<title[^>]*>(.*?)</title>", page_html)
            page_title = re.sub(r"\s+", " ", html_unescape(
                re.sub(r"(?s)<[^>]+>", " ", title_match.group(1) if title_match else "")
            )).strip()
            plain = self._visible_text(page_html)
            pages.append({"url": final_url, "html": page_html, "title": page_title, "plain": plain})
            for score, child in self._page_contact_links(final_url, page_html, host):
                add(child, score)

        if wp_api:
            for link, fragment, title in self._wordpress_contact_pages(wp_api, host):
                page_html = self._normalize_page_html(fragment)
                plain = self._visible_text(page_html)
                if plain or "@" in fragment:
                    pages.append({"url": link, "html": page_html, "title": title or link, "plain": plain})

        def path_rank(url: str) -> int:
            path = urlparse(url).path.casefold().rstrip("/")
            if not path:
                return 0
            if any(term in path for term in ("contact", "get-in-touch", "contato", "contacto")):
                return 4
            if any(term in path for term in (
                "partner", "press", "media", "newsroom", "team", "people", "leadership",
                "board", "governance", "trustee", "our-organisation", "who-we-are",
                "imprensa", "prensa", "presse", "kontakt", "equipe", "quem-somos",
            )):
                return 3
            return 1

        representatives: Dict[str, Dict[str, Any]] = {}
        for page in pages:
            plain = re.sub(r"\s+", " ", page.get("plain") or "").strip()
            if not plain and not _text(page.get("html")):
                continue
            page["plain"] = plain
            fingerprint = plain[:30000] or str(page.get("html") or "")[:30000]
            content_key = hashlib.sha256(fingerprint.casefold().encode("utf-8")).hexdigest()
            existing = representatives.get(content_key)
            if existing is None or (path_rank(page["url"]), -len(page["url"])) > (
                path_rank(existing["url"]), -len(existing["url"])
            ):
                representatives[content_key] = page
        unique_pages = sorted(
            representatives.values(), key=lambda item: (-path_rank(item["url"]), len(item["url"]))
        )

        added = 0
        seen_facts: set[str] = set()
        for page in unique_pages:
            if len(seen_facts) >= 8:
                break
            if any(term in page["url"].casefold() for term in (
                "sample-page", "hello-world", "privacy-policy", "cookie-policy",
                "terms-and-conditions", "terms-of-use", "disclaimer", "wp-login",
            )):
                continue
            fact = self._page_evidence_fact(page.get("title") or "", page.get("plain") or "", page.get("html") or "")
            if not fact:
                continue
            fact_key = fact.casefold()[:220]
            if fact_key in seen_facts:
                continue
            seen_facts.add(fact_key)
            try:
                self.add_evidence(prospect_id, {
                    "source_url": page["url"],
                    "source_title": page.get("title") or page["url"],
                    "fact_text": fact,
                    "provider": "first_party",
                    "evidence_type": "first_party_profile",
                    "confidence": "high",
                }, actor=actor)
                added += 1
            except PartnerIntelligenceError:
                pass

        prospect = self.get_prospect(prospect_id) or {}
        org_name = _text(prospect.get("organisation_name"))
        acronym_match = re.search(r"\(([A-Za-z0-9&.\-]{2,12})\)", org_name)
        org_tokens = {
            token for token in re.findall(r"[a-z0-9]+", f"{org_name} {website}".casefold())
            if len(token) >= 4 and token not in {
                "https", "http", "www", "com", "org", "net", "the", "and", "for", "with",
                "group", "foundation", "institute", "organisation", "organization",
            }
        }
        if acronym_match:
            org_tokens.add(acronym_match.group(1).casefold())

        def domain_root(value: str) -> str:
            parts = [part for part in value.split(".") if part]
            if len(parts) >= 3 and parts[-2] in {"co", "com", "org", "net", "ac", "gov", "edu"}:
                return parts[-3]
            return parts[-2] if len(parts) >= 2 else value

        host_root = domain_root(host)
        skipped_local_parts = {
            "noreply", "no-reply", "donotreply", "do-not-reply", "postmaster", "mailer-daemon",
            "abuse", "privacy", "dmca", "unsubscribe", "bounce", "bounces", "webmaster",
        }
        email_payloads: Dict[str, Dict[str, Any]] = {}
        for page in unique_pages:
            page_url = page["url"]
            page_path = (urlparse(page_url).path + " " + page_url).casefold()
            official_page = any(term in page_path for term in (
                "contact", "partner", "press", "media", "newsroom", "team", "people",
                "leadership", "board", "governance", "trustee", "who-we-are",
                "our-organisation", "get-in-touch", "imprensa", "contato", "prensa", "presse",
                "kontakt", "equipe", "quem-somos",
            ))
            for raw_email in self._published_contact_emails(page["html"]).values():
                email = raw_email.strip().strip("<>()[]\"'.,;: ")
                if not email or not is_plausible_contact_email(email):
                    continue
                email_key = email.casefold()
                if email_key in email_payloads:
                    continue
                local, domain = email_key.rsplit("@", 1)
                if local in skipped_local_parts or local.startswith(("noreply", "no-reply", "bounce")):
                    continue
                blocked_email_domains = (
                    "example.com", "example.org", "example.net", "sentry.io", "sentry.wixpress.com",
                    "sentry-next.wixpress.com", "wixpress.com", "ingest.sentry.io", "wix.com",
                )
                if domain in blocked_email_domains or any(
                    domain.endswith(f".{blocked}") for blocked in blocked_email_domains
                ):
                    continue
                if re.fullmatch(r"[0-9a-f]{16,}", local):
                    continue
                contact_name, extracted_role = self._extract_public_contact_context(page["html"], email)
                local_role = self._email_role_from_local(local)
                email_root = domain_root(domain)
                official = domain == host or domain.endswith(f".{host}") or host.endswith(f".{domain}")
                related = (
                    not official and bool(host_root) and bool(email_root)
                    and min(len(host_root), len(email_root)) >= 5
                    and (host_root.startswith(email_root[:7]) or email_root.startswith(host_root[:7]))
                )
                if not (official or related):
                    local_matches = any(
                        token in local for token in org_tokens if len(token) >= 3
                    ) or bool(contact_name and extracted_role)
                    if not (official_page and local_matches):
                        continue
                if official:
                    confidence = "high"
                elif related:
                    confidence = "high" if local_role in {"Partnerships team", "Corporate partnerships team"} else "medium"
                else:
                    confidence = (
                        "high" if contact_name and extracted_role and extracted_role != "Published contact"
                        else "medium"
                    )
                if (
                    local_role in {"Partnerships team", "Corporate partnerships team"}
                    and contact_name and extracted_role and extracted_role != "Published contact"
                ):
                    role_title = extracted_role
                elif local_role:
                    contact_name = ""
                    role_title = local_role
                elif extracted_role and extracted_role != "Published contact":
                    role_title = extracted_role
                else:
                    role_title = "Published organisation contact"
                if contact_name:
                    evidence_text = (
                        f"The organisation publicly lists {contact_name} as {role_title} "
                        f"({email}) on this page."
                        if role_title != "Published organisation contact"
                        else f"The organisation publicly lists {contact_name} with {email} on this page."
                    )
                elif role_title != "Published organisation contact":
                    evidence_text = (
                        f"The organisation publicly lists {email} as a {role_title.lower()} contact on this page."
                    )
                else:
                    evidence_text = f"The organisation publicly lists {email} on this page."
                email_payloads[email_key] = {
                    "contact_name": contact_name,
                    "contact_email": email,
                    "role_title": role_title,
                    "confidence": confidence,
                    "source_url": page_url,
                    "evidence_text": evidence_text,
                }

        def email_scope(key: str) -> tuple[str, str, bool, bool]:
            local, domain = key.rsplit("@", 1)
            official = domain == host or domain.endswith(f".{host}") or host.endswith(f".{domain}")
            eroot = domain_root(domain)
            related = (
                not official and bool(host_root) and bool(eroot)
                and min(len(host_root), len(eroot)) >= 5
                and (host_root.startswith(eroot[:7]) or eroot.startswith(host_root[:7]))
            )
            return local, domain, official, related

        def role_is_malformed(role: str) -> bool:
            cleaned = _text(role)
            if not cleaned:
                return False
            lowered = cleaned.casefold()
            if len(cleaned) > 65:
                return True
            if re.search(
                r"\b(?:joined|became|part of|has been|have been|is a|was a|works? (?:as|at)|"
                r"serves as|team in|since|graduated|brings|provides|oversees|reports? to|"
                r"that provides|who (?:is|was|has|leads|joined))\b",
                lowered,
            ):
                return True
            return cleaned.endswith((" in", " and", " of", " the", " a", " an", " to", " for", " with"))

        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            for row in [dict(item) for item in conn.execute(
                "SELECT * FROM partner_contact_candidates WHERE prospect_id = ?", (prospect_id,)
            ).fetchall()]:
                if row.get("selected_at"):
                    continue
                key = _text(row.get("contact_email")).casefold()
                if "@" not in key:
                    continue
                local, domain, official, related = email_scope(key)
                provider = _text(row.get("provider")).lower()
                if (
                    domain in blocked_email_domains
                    or any(domain.endswith(f".{blocked}") for blocked in blocked_email_domains)
                    or re.fullmatch(r"[0-9a-f]{16,}", local)
                ):
                    conn.execute("DELETE FROM partner_contact_candidates WHERE id = ?", (int(row["id"]),))
                    continue
                if provider in {"public_web", "first_party", "first_party_jsonld"}:
                    name = _text(row.get("contact_name"))
                    role = _text(row.get("role_title"))
                    malformed = (
                        bool(name) and not _is_generic_contact_name(name) and not self._looks_like_person_name(name)
                    ) or role_is_malformed(role)
                    if malformed:
                        if key in email_payloads:
                            conn.execute("DELETE FROM partner_contact_candidates WHERE id = ?", (int(row["id"]),))
                            continue
                        conn.execute(
                            """UPDATE partner_contact_candidates
                               SET contact_name = '', role_title = 'Published organisation contact'
                               WHERE id = ?""",
                            (int(row["id"]),),
                        )
                        continue
                    if key not in email_payloads and not official and not related:
                        conn.execute("DELETE FROM partner_contact_candidates WHERE id = ?", (int(row["id"]),))
                        continue
            for payload in email_payloads.values():
                if conn.execute(
                    "SELECT 1 FROM partner_suppressions WHERE normalized_contact = ?",
                    (_normalise_contact(payload["contact_email"]),),
                ).fetchone():
                    continue
                added += self._upsert_public_candidate(conn, prospect_id, **payload)
            conn.execute(
                """DELETE FROM partner_evidence
                   WHERE prospect_id = ?
                     AND provider IN ('first_party', 'first_party_jsonld')
                     AND evidence_type = 'first_party_profile'
                     AND id NOT IN (
                         SELECT MIN(id) FROM partner_evidence
                         WHERE prospect_id = ?
                           AND provider IN ('first_party', 'first_party_jsonld')
                           AND evidence_type = 'first_party_profile'
                         GROUP BY lower(trim(fact_text))
                     )""",
                (prospect_id, prospect_id),
            )
            conn.commit()
        return added

    def _discover_public_articles(self, prospect_id: int, prospect: Dict[str, Any], *, actor: str) -> int:
        """Find fresh, organisation-specific coverage and purge unrelated article rows."""
        name = _text(prospect.get("organisation_name"))
        if not name:
            return 0
        base = re.sub(r"\s*\([^)]*\)\s*", " ", name).split(" — ")[0].strip() or name
        base_core = re.sub(r"^The\s+", "", base, flags=re.I).strip() or base
        acronym_match = re.search(r"\(([A-Z][A-Za-z0-9&.\-]{2,10})\)", name)
        acronym = acronym_match.group(1) if acronym_match else ""
        theme_terms = (
            "mental", "health", "wellbeing", "well-being", "wellness", "suicide", "depression",
            "anxiety", "resilience", "grief", "trauma", "recovery", "support", "campaign",
            "programme", "program", "grant", "funding", "partnership", "partner", "teams up",
            "awareness", "counselling", "counseling", "helpline", "charity", "community",
            "youth", "family", "faith", "purpose", "care", "launch", "announce", "initiative",
            "research", "study", "report", "donation", "fundraiser", "substance", "alcohol",
            "addiction", "volunteer", "workplace", "training", "crisis", "prevention",
            "saúde mental", "saude mental", "prevenção", "prevencao", "suicídio", "suicidio",
            "valorização da vida", "valorizacao da vida", "setembro amarelo", "voluntário",
            "voluntario", "acolhimento", "escuta", "apoio emocional", "bem-estar", "crise",
            "salud mental", "bienestar", "prevención", "prevencion", "suicidio", "acompañamiento",
            "santé mentale", "bien-être", "prévention", "suicide", "accompagnement",
            "psychische gesundheit", "wohlbefinden", "prävention", "suizid", "begleitung",
        )
        generic_org_words = {
            "the", "and", "for", "of", "mental", "health", "foundation", "institute", "group",
            "charity", "trust", "centre", "center", "care", "wellbeing", "wellness", "support",
            "community", "global", "international", "national", "australia", "australian",
            "africa", "african", "america", "american", "europe", "european", "asia", "asian",
            "india", "indian", "life", "live", "love", "laugh", "council", "society", "network",
            "alliance", "program", "programme", "services", "service", "inc", "ltd", "limited",
        }
        common_ambiguous = {
            "embrace", "hope", "care", "mind", "thrive", "bloom", "rise", "purpose", "renewal",
            "resilience", "unity", "connect", "smile", "joy", "peace", "grace", "heart", "soul",
            "voice", "story", "stories", "balance", "harmony", "wellness", "wellbeing",
            "beyond blue",
        }
        tokens = [token.casefold() for token in re.findall(r"[A-Za-zÀ-ÿ0-9]+", base_core)]
        ambiguous = (
            base_core.casefold() in common_ambiguous
            or (0 < len(tokens) <= 3 and all(token in generic_org_words for token in tokens))
        )
        region_context_terms = {
            "africa": (
                "south africa", "johannesburg", "cape town", "durban", "pretoria", "nigeria",
                "lagos", "abuja", "kenya", "nairobi", "ghana", "accra", "uganda", "tanzania",
                "rwanda", "zambia", "zimbabwe", "botswana", "namibia", "africa",
            ),
            "asia": (
                "india", "mumbai", "delhi", "new delhi", "bengaluru", "bangalore", "chennai",
                "kolkata", "hyderabad", "singapore", "malaysia", "indonesia", "philippines",
                "pakistan", "bangladesh", "sri lanka", "nepal", "asia",
            ),
            "europe": (
                "uk", "u.k.", "united kingdom", "britain", "british", "england", "scotland",
                "wales", "northern ireland", "ireland", "dublin", "london", "manchester",
                "birmingham", "glasgow", "edinburgh", "europe", "france", "germany", "spain",
                "italy", "netherlands", "belgium", "sweden", "norway", "denmark", "finland",
                "portugal", "poland", "switzerland", "austria",
            ),
            "latin_america": (
                "brazil", "brasil", "são paulo", "sao paulo", "rio de janeiro", "brasília",
                "latin america", "mexico", "argentina", "chile", "colombia", "peru",
            ),
            "middle_east": (
                "lebanon", "lebanese", "beirut", "uae", "dubai", "abu dhabi", "saudi", "jordan",
                "amman", "palestine", "israel", "egypt", "cairo", "qatar", "kuwait", "bahrain",
                "oman", "iraq", "middle east", "arab",
            ),
            "north_america": (
                "canada", "canadian", "toronto", "vancouver", "montreal", "ottawa",
                "united states", "usa", "u.s.", "america", "new york", "california", "texas",
            ),
            "oceania": (
                "australia", "australian", "sydney", "melbourne", "brisbane", "perth",
                "adelaide", "canberra", "new zealand", "auckland", "wellington", "oceania",
            ),
        }
        website = _text(prospect.get("website"))
        parsed_site = urlparse(website)
        site_host = (parsed_site.hostname or "").casefold().removeprefix("www.")
        region = normalize_region(prospect.get("region"))
        region_terms = region_context_terms.get(region, ())
        context_terms: set[str] = set(region_terms)
        for label in re.split(r"[^a-z0-9]+", site_host):
            if len(label) >= 4 and label not in {"www", "com", "org", "net", "health", "institute", "foundation"}:
                context_terms.add(label)
        context_anchor = next((term for term in region_terms if term and term in site_host), "")
        if not context_anchor:
            context_anchor = next((
                term for term in region_terms if term and any(term in label for label in context_terms)
            ), "")

        queries: List[str] = []
        def add_query(value: str) -> None:
            normalized = re.sub(r"\s+", " ", value).strip()
            if normalized and normalized not in queries:
                queries.append(normalized)

        if ambiguous:
            suffix = " ".join(part for part in (context_anchor, "mental health") if part)
            add_query(f'"{base}" {suffix}')
            if context_anchor:
                add_query(f'"{base}" {context_anchor}')
        else:
            add_query(f'"{base}"')
            if len(tokens) == 1:
                add_query(f'"{base}" mental health')
        if acronym and len(acronym) >= 4 and acronym.casefold() not in common_ambiguous:
            add_query(f'"{acronym}"')

        local_news_editions = {
            "br": ("BR:pt-419", "BR", "pt-BR"),
            "pt": ("PT:pt-150", "PT", "pt-PT"),
            "es": ("ES:es", "ES", "es"),
            "mx": ("MX:es-419", "MX", "es-419"),
            "ar": ("AR:es-419", "AR", "es-419"),
            "de": ("DE:de", "DE", "de"),
            "fr": ("FR:fr", "FR", "fr"),
            "it": ("IT:it", "IT", "it"),
            "nl": ("NL:nl", "NL", "nl"),
        }
        targets: List[tuple[str, Any]] = []
        def add_target(region_key: str, edition: str, local: tuple[str, str, str] | None = None) -> None:
            key = (region_key, edition, local)
            if key not in targets:
                targets.append(key)
        tld = site_host.rsplit(".", 1)[-1] if site_host else ""
        if tld in local_news_editions:
            add_target("", "", local_news_editions[tld])
        if region in DISCOVERY_REGION_EDITIONS:
            add_target(region, DISCOVERY_REGION_EDITIONS[region]["editions"][0][0], None)
        else:
            add_target("global", "US:en", None)
        add_target("global", "US:en", None)

        def build_feed_url(query: str, target: tuple[str, Any]) -> str:
            region_key, edition, local = target
            search_query = query if "when:" in query.casefold() else f"{query} when:180d"
            if local:
                ceid, gl, hl = local
                return (
                    "https://news.google.com/rss/search?q=" + quote_plus(search_query)
                    + f"&hl={hl}&gl={gl}&ceid={ceid}"
                )
            return discovery_feed_url(search_query, region=region_key or "global", edition=edition)

        def article_relevant(title: str, summary: str, publisher: str, source_url: str) -> bool:
            text = f"{title} {summary}".strip()
            if not text:
                return False
            lower = text.casefold()
            if not any(term in lower for term in theme_terms):
                return False
            matched = False
            start = 0
            prefix_allow = {
                "The", "A", "An", "At", "In", "On", "For", "To", "Of", "And", "With", "From",
                "By", "As", "Is", "After", "Before", "New", "UK", "US", "Our", "Their", "His",
                "Her", "This", "That", "We", "When", "While", "If", "It", "Its",
            }
            while True:
                position = text.find(base_core, start)
                if position < 0:
                    break
                prefix = text[max(0, position - 48):position]
                preceding = re.search(r"([A-Z][A-Za-z&.'’-]+)\s*$", prefix)
                if preceding and preceding.group(1) not in prefix_allow:
                    start = position + 1
                    continue
                matched = True
                break
            if not matched and acronym and len(acronym) >= 4:
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(acronym)}(?![A-Za-z0-9])", text):
                    matched = True
            if not matched:
                return False
            if ambiguous:
                context_haystack = f"{lower} {publisher.casefold()} {source_url.casefold()}"
                has_context = any(term and term in context_haystack for term in context_terms)
                if not has_context:
                    source_host = (urlparse(source_url).hostname or "").casefold()
                    region_tlds = {
                        "africa": (".za", ".ng", ".ke", ".gh", ".ug", ".tz", ".rw", ".zm", ".zw", ".bw", ".na"),
                        "asia": (".in", ".sg", ".my", ".id", ".ph", ".pk", ".bd", ".lk", ".np"),
                        "europe": (".uk", ".ie", ".de", ".fr", ".es", ".it", ".nl", ".be", ".se", ".no", ".dk", ".fi", ".pt", ".pl", ".ch", ".at"),
                        "latin_america": (".br", ".mx", ".ar", ".cl", ".co", ".pe"),
                        "middle_east": (".lb", ".ae", ".sa", ".jo", ".ps", ".il", ".eg", ".qa", ".kw", ".bh", ".om", ".iq"),
                        "north_america": (".ca",),
                        "oceania": (".au", ".nz"),
                    }.get(region, ())
                    has_context = any(source_host.endswith(suffix) for suffix in region_tlds)
                if not has_context:
                    return False
            return True

        def source_is_own_domain(source_url: str) -> bool:
            host = (urlparse(source_url).hostname or "").casefold().removeprefix("www.")
            if not host or not site_host:
                return False
            return host == site_host or host.endswith(f".{site_host}") or site_host.endswith(f".{host}")

        # First remove unrelated or first-party article rows previously added for this organisation.
        existing_titles: set[str] = set()
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            old_rows = [dict(row) for row in conn.execute(
                """SELECT id, source_title, source_url, fact_text FROM partner_evidence
                   WHERE prospect_id = ? AND evidence_type = 'news_article'""",
                (prospect_id,),
            ).fetchall()]
            for row in old_rows:
                title = _text(row.get("source_title"))
                summary = _text(row.get("fact_text"))
                source_url = _text(row.get("source_url"))
                if source_is_own_domain(source_url) or not article_relevant(
                    title, summary, "", source_url
                ):
                    conn.execute("DELETE FROM partner_evidence WHERE id = ?", (int(row["id"]),))
                else:
                    existing_titles.add(title.casefold())
            conn.commit()

        found: Dict[str, Dict[str, Any]] = {}
        for query in queries[:4]:
            for target in targets[:3]:
                if len(found) >= 40:
                    break
                try:
                    items = fetch_discovery_feed(build_feed_url(query, target))
                except Exception:
                    continue
                for item in items:
                    link = _text(item.get("link"))
                    title = self._visible_text(item.get("title"))
                    summary = self._visible_text(item.get("summary"))
                    publisher = self._visible_text(item.get("publisher"))
                    source_url = _text(item.get("source_url")) or link
                    if not link or not title:
                        continue
                    if article_relevant(title, summary, publisher, source_url):
                        found.setdefault(link, item)

        ranked = sorted(
            ((_parse_date(item.get("published_at")) or datetime(1970, 1, 1, tzinfo=timezone.utc), item)
             for item in found.values()),
            key=lambda pair: pair[0],
            reverse=True,
        )
        added = 0
        now = datetime.now(timezone.utc)
        seen_facts: set[str] = set()
        for published, item in ranked:
            if added >= 4:
                break
            if (now - published).days > 365:
                continue
            publisher = self._visible_text(item.get("publisher"))
            source_url = _text(item.get("source_url")) or _text(item.get("link"))
            if source_is_own_domain(source_url):
                continue
            title = self._visible_text(item.get("title"))
            summary = self._visible_text(item.get("summary"))
            if title.casefold() in existing_titles:
                continue
            if not article_relevant(title, summary, publisher, source_url):
                continue
            fact = f"{publisher or 'Public coverage'} reported “{title}”"
            if summary and summary.casefold() != title.casefold():
                fact += f": {summary}"
            fact = fact[:797].rstrip() + ("..." if len(fact) > 800 else "")
            if len(fact) < 20 or fact.casefold() in seen_facts:
                continue
            seen_facts.add(fact.casefold())
            try:
                self.add_evidence(prospect_id, {
                    "source_url": source_url,
                    "source_title": title or source_url,
                    "published_at": _text(item.get("published_at")),
                    "fact_text": fact,
                    "provider": "media_feeds",
                    "evidence_type": "news_article",
                    "confidence": "medium",
                }, actor=actor)
                added += 1
                existing_titles.add(title.casefold())
            except PartnerIntelligenceError:
                continue
        return added

    def discover_contacts_with_apollo(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        """Find a bounded shortlist of real decision-makers for the organisation domain."""
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        website = _text(prospect.get("website"))
        domain = urlparse(website).netloc.casefold().removeprefix("www.")
        client = self.apollo_factory() if self.apollo_factory else None
        if not client:
            raise PartnerIntelligenceError("Apollo enrichment is not configured.")
        try:
            candidates = client.search_decision_makers(domain)
        except ApolloClientError as exc:
            raise PartnerIntelligenceError(str(exc)) from exc
        with self.database._connect() as conn:
            for item in candidates:
                email = _text(item.get("contact_email"))
                provider_id = _text(item.get("provider_record_id"))
                source_url = _text(item.get("source_url")) or f"{website.rstrip('/')}#apollo-{provider_id or 'candidate'}"
                if email and conn.execute(
                    "SELECT 1 FROM partner_suppressions WHERE normalized_contact = ?", (_normalise_contact(email),)
                ).fetchone():
                    continue
                evidence = "Apollo identified this person as a possible organisation decision-maker. Verify role and recipient before approval."
                conn.execute(
                    """INSERT INTO partner_contact_candidates
                       (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                        evidence_text, provider, provider_record_id, verification_status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'apollo', ?, ?)
                       ON CONFLICT(prospect_id, contact_email, source_url) DO UPDATE SET
                         contact_name=excluded.contact_name, role_title=excluded.role_title,
                         confidence=excluded.confidence, evidence_text=excluded.evidence_text,
                         provider_record_id=excluded.provider_record_id,
                         verification_status=excluded.verification_status""",
                    (prospect_id, _text(item.get("contact_name")), email, _text(item.get("role_title")),
                     item.get("confidence") if item.get("confidence") in {"low", "medium", "high"} else "low",
                     source_url, evidence, provider_id, _text(item.get("verification_status"))),
                )
            self.database._append_audit_event_conn(conn, entity_type="partner_prospect", entity_id=prospect_id,
                event_type="apollo_contacts_enriched", actor=actor, source="partner_intelligence",
                after={"candidate_count": len(candidates)})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def select_contact_candidate(self, prospect_id: int, candidate_id: int, *, actor: str) -> Dict[str, Any]:
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            candidate = conn.execute(
                "SELECT * FROM partner_contact_candidates WHERE id = ? AND prospect_id = ?", (candidate_id, prospect_id)
            ).fetchone()
        if not candidate:
            raise PartnerIntelligenceError("Contact candidate not found.")
        name = _text(candidate["contact_name"])
        if not name:
            role = _text(candidate["role_title"])
            lower_role = role.casefold()
            if "corporate" in lower_role and "partner" in lower_role:
                name = "Corporate partnerships team"
            elif "partner" in lower_role:
                name = "Partnerships team"
            elif "press" in lower_role or "media" in lower_role:
                name = "Press / media team"
            elif role and re.search(r"\b(team|office|desk|department|enquiries|relations|inbox)\b", lower_role) and "organisation" not in lower_role:
                name = role
            else:
                name = "Partnerships team"
        result = self.set_contact(prospect_id, {"contact_name": name, "contact_email": candidate["contact_email"]}, actor=actor)
        with self.database._connect() as conn:
            conn.execute("UPDATE partner_contact_candidates SET selected_at = CURRENT_TIMESTAMP WHERE id = ?", (candidate_id,))
            conn.commit()
        return result

    def select_best_contact_candidate(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        """Select the best recipient candidate, preferring named decision-makers over team inboxes."""
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        candidates = [
            candidate for candidate in prospect.get("contact_candidates", [])
            if _text(candidate.get("contact_email"))
            and is_plausible_contact_email(candidate["contact_email"])
        ]
        if not candidates:
            raise PartnerIntelligenceError("No recipient candidates are available yet. Run public research first.")
        confidence_rank = {"high": 3, "medium": 2, "low": 1}
        verified_status = {"verified", "valid", "published"}

        def candidate_key(candidate: Dict[str, Any]) -> tuple:
            name = _text(candidate.get("contact_name"))
            is_named = bool(name) and not _is_generic_contact_name(name)
            role = _text(candidate.get("role_title")).casefold()
            partnership_rank = 3 if any(
                term in role for term in ("partnership", "partner", "sponsorship", "business development", "collaboration")
            ) else (2 if any(term in role for term in DECISION_MAKER_ROLE_TERMS) else (1 if role else 0))
            return (
                1 if is_named else 0,
                confidence_rank.get(_text(candidate.get("confidence")).lower(), 0),
                partnership_rank,
                1 if _text(candidate.get("verification_status")).lower() in verified_status else 0,
                1 if _text(candidate.get("provider")).lower() in {"public_web", "first_party", "first_party_jsonld", "apollo"} else 0,
                int(candidate.get("id") or 0),
            )

        best = max(candidates, key=candidate_key)
        return self.select_contact_candidate(prospect_id, int(best["id"]), actor=actor)

    @staticmethod
    def preview_apollo_csv(csv_text: str) -> Dict[str, Any]:
        contacts = parse_apollo_contacts_csv(csv_text)
        return {
            "usable_contacts": len(contacts),
            "organisations": len({item["organisation_name"].casefold() for item in contacts}),
            "high_confidence": sum(item["confidence"] == "high" for item in contacts),
            "catch_all": sum(item["verification_status"] == "verified_catch_all" for item in contacts),
            "contacts": contacts,
        }

    def import_apollo_csv(self, csv_text: str, *, actor: str) -> Dict[str, Any]:
        """Import export rows as review candidates, never as approved recipients."""
        contacts = parse_apollo_contacts_csv(csv_text)
        created, added, skipped = 0, 0, 0
        for item in contacts:
            prospects = self.list_prospects()
            prospect = next((value for value in prospects if _text(value.get("organisation_name")).casefold() == item["organisation_name"].casefold()), None)
            if not prospect:
                industry = item["industry"].casefold()
                partner_type = "author_publisher" if any(word in industry for word in ("publish", "media", "e-learning")) else ("wellbeing" if "wellness" in industry else "other")
                prospect = self.create_prospect({
                    "organisation_name": item["organisation_name"], "website": item["website"],
                    "partner_type": partner_type,
                    "research_summary": f"Apollo export candidate: {item['role_title']} in {item['industry'] or 'an unclassified industry'}. Organisation fit still requires public-source research.",
                }, actor=actor)
                created += 1
            with self.database._connect() as conn:
                if conn.execute("SELECT 1 FROM partner_suppressions WHERE normalized_contact = ?", (_normalise_contact(item["contact_email"]),)).fetchone():
                    skipped += 1
                    continue
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO partner_contact_candidates
                       (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                        evidence_text, provider, provider_record_id, verification_status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'apollo_export', ?, ?)""",
                    (prospect["id"], item["contact_name"], item["contact_email"], item["role_title"],
                     item["confidence"], item["source_url"],
                     f"Apollo export lists this contact; primary email last verified {item['last_verified_at'] or 'at an unspecified time'}.",
                     item["provider_record_id"], item["verification_status"]),
                )
                added += int(bool(cursor.rowcount))
                skipped += int(not cursor.rowcount)
                if cursor.rowcount:
                    self.database._append_audit_event_conn(conn, entity_type="partner_prospect", entity_id=int(prospect["id"]),
                        event_type="apollo_export_candidate_added", actor=actor, source="partner_intelligence",
                        after={"candidate_id": int(cursor.lastrowid), "provider_record_id": item["provider_record_id"],
                               "verification_status": item["verification_status"]})
                conn.commit()
        return {"created_prospects": created, "added_candidates": added, "skipped": skipped,
                "total_rows": len(contacts), "prospects": self.list_prospects()}

    def analyze_fit(self, prospect_id: int, *, actor: str, episode_context: Optional[List[Dict[str, Any]]] = None,
                    pitch_preferences: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Build an explainable semantic strategy, falling back to transparent rules."""
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        with self.database._connect() as conn:
            outcome_history = [dict(zip(("outcome", "count"), row)) for row in conn.execute(
                "SELECT outcome, COUNT(*) FROM partner_outreach_outcomes GROUP BY outcome ORDER BY COUNT(*) DESC"
            ).fetchall()]
            review_feedback = [dict(zip(("status", "reason"), row)) for row in conn.execute(
                """SELECT status, review_reason FROM partner_pitch_drafts
                   WHERE review_reason IS NOT NULL AND TRIM(review_reason) != ''
                   ORDER BY created_at DESC LIMIT 20"""
            ).fetchall()]
        fit_evidence = _fit_evidence(prospect["evidence"])
        context = {
            "organisation": prospect["organisation_name"], "partner_type": prospect["partner_type"],
            "website": prospect.get("website"), "recipient": prospect.get("contact_name"),
            "evidence": [{"id": item["id"], "fact": item["fact_text"], "source": item["source_url"],
                          "provider": item.get("provider"), "confidence": item.get("confidence"),
                          "evidence_type": item.get("evidence_type")} for item in fit_evidence],
            "recipient_research": [{"fact": item["fact_text"], "source": item["source_url"]} for item in prospect["contact_research"]],
            "recent_mirror_talk_episodes": (episode_context or [])[:8],
            "reach_proof": self.reach_proof(),
            "aggregate_outreach_outcomes": outcome_history,
            "recent_editorial_feedback": review_feedback,
            "pitch_preferences": pitch_preferences or {},
        }
        strategy = None
        assistant = self.ai_factory() if self.ai_factory else None
        if assistant:
            strategy = assistant.generate_partner_strategy(context)
        if not strategy:
            score = self._score(
                prospect["evidence"],
                prospect["partner_type"],
                prospect.get("website", ""),
                prospect.get("contact_email", ""),
                contact_name=prospect.get("contact_name", ""),
                contact_research=prospect.get("contact_research", []),
                research_summary=prospect.get("research_summary", ""),
            )
            strategy = {"score": score["total"], "confidence": "medium" if len(prospect["evidence"]) >= 2 else "low",
                        "rationale": "Transparent rules-based assessment; AI semantic analysis is not configured.",
                        "risks": ["Review the source evidence before outreach."], "angles": [], "emails": []}
        score = max(0, min(100, int(strategy.get("score") or 0)))
        confidence = strategy.get("confidence") if strategy.get("confidence") in {"low", "medium", "high"} else "low"
        with self.database._connect() as conn:
            conn.execute("UPDATE partner_prospects SET fit_score = ?, confidence = ?, strategy_json = ?, updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?",
                         (score, confidence, json.dumps(strategy, ensure_ascii=False), prospect_id))
            self.database._append_audit_event_conn(conn, entity_type="partner_prospect", entity_id=prospect_id,
                event_type="fit_analyzed", actor=actor, source="partner_intelligence", after={"score": score, "confidence": confidence})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def list_prospects(self) -> List[Dict[str, Any]]:
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM partner_prospects ORDER BY fit_score DESC, updated_at DESC, id DESC").fetchall()
        return [self.get_prospect(int(row["id"])) for row in rows if row]

    def set_contact(self, prospect_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        name, email = _text(payload.get("contact_name")), _text(payload.get("contact_email"))
        if not name or not is_plausible_contact_email(email):
            raise PartnerIntelligenceError("A contact name and valid email address are required.")
        if _recipient_kind(name, email) == "role_inbox" and int(prospect.get("fit_score") or 0) < ROLE_INBOX_FALLBACK_MIN_FIT:
            raise PartnerIntelligenceError(
                f"A team inbox is only a fallback for a strong-fit prospect (fit {ROLE_INBOX_FALLBACK_MIN_FIT}+). "
                "Find a named decision-maker or strengthen the evidence-backed fit first."
            )
        if _normalise_contact(email) != _normalise_contact(prospect.get("contact_email")):
            with self.database._connect() as conn:
                if conn.execute("SELECT 1 FROM partner_suppressions WHERE normalized_contact = ?", (_normalise_contact(email),)).fetchone():
                    raise PartnerIntelligenceError("This contact has opted out and cannot be used for outreach.")
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            before = dict(conn.execute("SELECT * FROM partner_prospects WHERE id = ?", (prospect_id,)).fetchone())
            conn.execute("UPDATE partner_prospects SET contact_name = ?, contact_email = ?, updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?", (name, email, prospect_id))
            score = self._refresh_rule_score(conn, prospect_id)
            self.database._append_audit_event_conn(conn, entity_type="partner_prospect", entity_id=prospect_id, event_type="contact_set", actor=actor, source="partner_intelligence", before=before, after={"contact_name": name, "contact_email": email, "recipient_kind": _recipient_kind(name, email), "score": score})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def close_prospect(self, prospect_id: int, *, reason: str, actor: str) -> Dict[str, Any]:
        """Close/reject a prospect with a required human reason and audit trail."""
        reason_text = _text(reason)
        if not reason_text:
            raise PartnerIntelligenceError("A reason is required to reject or close a partner prospect.")
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            before = conn.execute("SELECT * FROM partner_prospects WHERE id = ?", (int(prospect_id),)).fetchone()
            if not before:
                raise PartnerIntelligenceError("Prospect not found.")
            conn.execute(
                """UPDATE partner_prospects SET status = 'rejected', updated_at = CURRENT_TIMESTAMP,
                       row_version = row_version + 1 WHERE id = ?""",
                (int(prospect_id),),
            )
            conn.execute(
                """UPDATE partner_pitch_drafts SET status = 'retired'
                   WHERE prospect_id = ? AND status IN ('draft', 'approved') AND outbox_id IS NULL""",
                (int(prospect_id),),
            )
            after = dict(conn.execute("SELECT * FROM partner_prospects WHERE id = ?", (int(prospect_id),)).fetchone())
            self.database._append_audit_event_conn(
                conn, entity_type="partner_prospect", entity_id=int(prospect_id),
                event_type="prospect_closed", actor=actor, source="partner_intelligence",
                reason=reason_text[:500], before=dict(before), after=after,
            )
            conn.commit()
        return self.get_prospect(int(prospect_id)) or {}

    def review_evidence(
        self, prospect_id: int, evidence_id: int, *, decision: str, actor: str, note: str = "",
    ) -> Dict[str, Any]:
        """Explicitly verify, reject or re-queue one piece of evidence."""
        decision = _text(decision).lower()
        if decision not in {"verified", "rejected", "review_required"}:
            raise PartnerIntelligenceError("Evidence decision must be verified, rejected or review_required.")
        note = _text(note)[:500]
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            prospect = conn.execute("SELECT id FROM partner_prospects WHERE id = ?", (int(prospect_id),)).fetchone()
            if not prospect:
                raise PartnerIntelligenceError("Prospect not found.")
            before = conn.execute(
                "SELECT * FROM partner_evidence WHERE id = ? AND prospect_id = ?",
                (int(evidence_id), int(prospect_id)),
            ).fetchone()
            if not before:
                raise PartnerIntelligenceError("Evidence not found for this prospect.")
            now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            if decision == "verified":
                verification_note = note or "Verified by a human reviewer."
                verified_at = now
                expires_at = before["expires_at"] or ""
            elif decision == "rejected":
                verification_note = note or "Rejected by a human reviewer; excluded from fit and outreach."
                verified_at = None
                expires_at = before["expires_at"] or ""
            else:
                verification_note = note or "Returned to the review queue."
                verified_at = None
                expires_at = ""
            cursor = conn.execute(
                """UPDATE partner_evidence
                   SET verification_status = ?, verification_note = ?, verified_at = ?, expires_at = ?
                   WHERE id = ? AND prospect_id = ?""",
                (decision, verification_note, verified_at, expires_at, int(evidence_id), int(prospect_id)),
            )
            if cursor.rowcount != 1:
                raise PartnerIntelligenceError("Evidence could not be updated.")
            after = dict(conn.execute("SELECT * FROM partner_evidence WHERE id = ?", (int(evidence_id),)).fetchone())
            self.database._append_audit_event_conn(
                conn, entity_type="partner_evidence", entity_id=int(evidence_id),
                event_type=f"evidence_{decision}", actor=actor, source="partner_intelligence",
                reason=note, before=dict(before), after=after,
            )
            self._refresh_rule_score(conn, int(prospect_id))
            conn.commit()
        return self.get_prospect(int(prospect_id)) or {}

    def add_evidence(self, prospect_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        fact = _text(payload.get("fact_text"))
        title = _text(payload.get("source_title"))
        url = _safe_url(payload.get("source_url"))
        if len(fact) < 20:
            raise PartnerIntelligenceError("Evidence must contain a concise, attributable factual summary.")
        if any(term in fact.casefold() for term in BLOCKED_TERMS):
            raise PartnerIntelligenceError("Blocked-category content cannot be added as pitch evidence.")
        digest = hashlib.sha256(f"{url}|{fact}".encode()).hexdigest()
        provider = _text(payload.get("provider")) or "manual"
        if provider.lower() in AUTOMATED_EVIDENCE_PROVIDERS and not _is_clean_evidence_fact(fact):
            raise PartnerIntelligenceError("Automated evidence must be clean, human-readable, and attributable.")
        now = datetime.now(timezone.utc)
        verification_status = _text(payload.get("verification_status")).lower()
        if verification_status not in {"", "verified", "review_required"}:
            raise PartnerIntelligenceError("Unsupported evidence verification status.")
        if not verification_status:
            verification_status = "review_required" if provider.lower() in AUTOMATED_FUZZY_PROVIDERS else "verified"
        verification_note = _text(payload.get("verification_note"))
        if verification_status == "review_required" and not verification_note:
            verification_note = "Automated signal requires human verification before it can support fit or outreach."
        verified_at = _text(payload.get("verified_at"))
        if verification_status == "verified" and not verified_at:
            verified_at = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        expires_at = _text(payload.get("expires_at"))
        if not expires_at and provider.lower() in AUTOMATED_EVIDENCE_PROVIDERS and verification_status == "verified":
            expires_at = (now + timedelta(days=AUTOMATED_EVIDENCE_MAX_AGE_DAYS)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            evidence_type = _text(payload.get("evidence_type")) or "organisation_fact"
            confidence = _text(payload.get("confidence")).lower() or "medium"
            if confidence not in {"low", "medium", "high"}:
                raise PartnerIntelligenceError("Evidence confidence must be low, medium, or high.")
            cursor = conn.execute(
                """INSERT OR IGNORE INTO partner_evidence
                   (prospect_id, source_url, source_title, published_at, fact_text, source_hash,
                    provider, evidence_type, confidence, verification_status, verification_note,
                    verified_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (prospect_id, url, title or url, _text(payload.get("published_at")), fact, digest,
                 provider, evidence_type, confidence, verification_status, verification_note,
                 verified_at or None, expires_at or None),
            )
            if not cursor.rowcount:
                raise PartnerIntelligenceError("This evidence has already been recorded.")
            score = self._refresh_rule_score(conn, prospect_id)
            conn.execute("UPDATE partner_prospects SET updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?",
                         (prospect_id,))
            self.database._append_audit_event_conn(conn, entity_type="partner_prospect", entity_id=prospect_id,
                event_type="evidence_added", actor=actor, source="partner_intelligence", before=None,
                after={"source_url": url, "score": score, "verification_status": verification_status})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def add_contact_research(self, prospect_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        """Record an attributable public fact about the intended recipient only."""
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        name = _text(payload.get("contact_name"))
        if not name or name.casefold() != _text(prospect.get("contact_name")).casefold():
            raise PartnerIntelligenceError("Contact research must match the named prospect contact.")
        fact = _text(payload.get("fact_text"))
        if len(fact) < 20:
            raise PartnerIntelligenceError("Contact research needs a concise public factual summary.")
        url = _safe_url(payload.get("source_url"))
        digest = hashlib.sha256(f"{name}|{url}|{fact}".encode()).hexdigest()
        with self.database._connect() as conn:
            conn.execute("""INSERT OR IGNORE INTO partner_contact_research
                         (prospect_id, contact_name, source_url, source_title, fact_text, source_hash)
                         VALUES (?, ?, ?, ?, ?, ?)""",
                         (prospect_id, name, url, _text(payload.get("source_title")) or url, fact, digest))
            self._refresh_rule_score(conn, prospect_id)
            self.database._append_audit_event_conn(conn, entity_type="partner_prospect", entity_id=prospect_id,
                event_type="contact_research_added", actor=actor, source="partner_intelligence", before=None,
                after={"contact_name": name, "source_url": url})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def research_contact_from_public_web(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        """Collect public, attributable context for the chosen recipient on demand."""
        prospect = self.get_prospect(prospect_id)
        if not prospect or not _text(prospect.get("contact_name")):
            raise PartnerIntelligenceError("Set the intended contact before researching them.")
        target_email = _text(prospect.get("contact_email")).casefold()
        target_name = _text(prospect.get("contact_name")).casefold()
        candidates = [
            candidate for candidate in (prospect.get("contact_candidates") or [])
            if _safe_url(candidate.get("source_url"))
            and (
                (target_email and _text(candidate.get("contact_email")).casefold() == target_email)
                or _text(candidate.get("contact_name")).casefold() == target_name
            )
        ]
        if candidates:
            candidate = sorted(
                candidates,
                key=lambda item: (
                    0 if _text(item.get("provider")) == "apollo_export" else 1,
                    -({"high": 3, "medium": 2}.get(_text(item.get("confidence")).lower(), 1)),
                ),
            )[0]
            role = _text(candidate.get("role_title")) or "a named contact"
            evidence_text = _text(candidate.get("evidence_text"))
            fact = (
                f"Public contact record lists {_text(prospect.get('contact_name'))} as {role} "
                f"at {_text(prospect.get('organisation_name'))}."
                + (f" {evidence_text}" if evidence_text else "")
            )
            return self.add_contact_research(
                prospect_id,
                {
                    "contact_name": prospect["contact_name"],
                    "source_url": _text(candidate.get("source_url")),
                    "source_title": _text(candidate.get("source_url")),
                    "fact_text": fact,
                },
                actor=actor,
            )
        try:
            research = research_guest_from_google_search({"full_name": prospect["contact_name"], "website": prospect.get("website", "")})
        except ValueError as exc:
            raise PartnerIntelligenceError(f"Contact research could not find a reliable public source: {exc}") from exc
        source = next((item for item in research.get("sources", []) if item.get("url")), None)
        fact = _text(research.get("summary")) or _text((research.get("evidence") or [""])[0])
        if not source or len(fact) < 20:
            raise PartnerIntelligenceError("Contact research did not produce a usable public factual summary.")
        return self.add_contact_research(prospect_id, {"contact_name": prospect["contact_name"], "source_url": source["url"], "source_title": source.get("title") or source["url"], "fact_text": fact}, actor=actor)

    @staticmethod
    def _sanitize_recipient_hook(value: Any) -> str:
        """Keep recipient context concise and never repeat the recipient's email in the body."""
        text = _text(value)
        if not text:
            return ""
        text = re.sub(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", "", text)
        text = re.sub(r"\(\s*[,;:\-–—]*\s*\)", "", text)
        text = re.sub(r"\s+([,.;:])", r"\1", text)
        text = re.sub(r"\s+", " ", text).strip(" ,.;:-–—")
        return text[:280]

    @staticmethod
    def _draft_recipient_fields(
        draft: Optional[Dict[str, Any]], prospect: Optional[Dict[str, Any]] = None
    ) -> tuple[str, str, str]:
        """Return the recipient stored on a draft, falling back for legacy rows."""
        name = _text((draft or {}).get("recipient_name"))
        email = _text((draft or {}).get("recipient_email"))
        role = _text((draft or {}).get("recipient_role"))
        if prospect:
            if not name:
                name = _text(prospect.get("contact_name"))
            if not email:
                email = _text(prospect.get("contact_email"))
        return name, email, role

    def draft_pitch(self, prospect_id: int, *, actor: str, preferences: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        fit_evidence = _fit_evidence(prospect["evidence"])
        evidence_domains = {_source_domain(item["source_url"]) for item in fit_evidence}
        if len(evidence_domains) < 2:
            raise PartnerIntelligenceError("At least two independent public sources with fresh verification are required before drafting a pitch.")
        if prospect["fit_score"] < 50:
            raise PartnerIntelligenceError("This prospect needs a stronger, source-backed fit before drafting.")
        preferences = preferences or {}
        candidate: Optional[Dict[str, Any]] = None
        candidate_id_value = preferences.get("candidate_id")
        if candidate_id_value not in (None, ""):
            try:
                requested_candidate_id = int(candidate_id_value)
            except (TypeError, ValueError) as exc:
                raise PartnerIntelligenceError("Invalid recipient candidate id.") from exc
            with self.database._connect() as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT * FROM partner_contact_candidates WHERE id = ? AND prospect_id = ?",
                    (requested_candidate_id, prospect_id),
                ).fetchone()
            if not row:
                raise PartnerIntelligenceError("Recipient candidate not found for this prospect.")
            candidate = dict(row)
        requested_email = _normalise_contact(preferences.get("recipient_email"))
        if candidate is None and requested_email:
            with self.database._connect() as conn:
                conn.row_factory = sqlite3.Row
                for row in conn.execute(
                    "SELECT * FROM partner_contact_candidates WHERE prospect_id = ?", (prospect_id,)
                ).fetchall():
                    if _normalise_contact(row["contact_email"]) == requested_email:
                        candidate = dict(row)
                        break
        if candidate is not None:
            contact_email = _text(candidate.get("contact_email"))
            contact_name = _text(candidate.get("contact_name")) or _text(candidate.get("role_title")) or "Partnerships team"
        else:
            contact_email = _text(preferences.get("recipient_email")) or _text(prospect.get("contact_email"))
            contact_name = _text(preferences.get("recipient_name")) or _text(prospect.get("contact_name"))
            if contact_email and not contact_name:
                pass
        contact_research = prospect["contact_research"]
        if not contact_email or not is_plausible_contact_email(contact_email):
            raise PartnerIntelligenceError("A verified recipient email is required before drafting.")
        if not contact_name:
            raise PartnerIntelligenceError("Choose a named decision-maker or eligible team inbox before drafting.")
        recipient_kind = _recipient_kind(contact_name, contact_email)
        if recipient_kind == "role_inbox":
            if prospect["fit_score"] < ROLE_INBOX_FALLBACK_MIN_FIT:
                raise PartnerIntelligenceError(
                    f"A team inbox is only a fallback for a strong-fit prospect (fit {ROLE_INBOX_FALLBACK_MIN_FIT}+). "
                    "Find a named decision-maker before drafting."
                )
        elif not contact_research and not (candidate and _text(candidate.get("evidence_text"))) and contact_name != "Partnerships team":
            raise PartnerIntelligenceError("Add source-backed public research about the named contact before personalizing a pitch.")
        recipient_role = _text((candidate or {}).get("role_title")) or _text(preferences.get("recipient_role")) or ("Team inbox" if recipient_kind == "role_inbox" else "Named recipient")
        candidate_evidence_text = _text((candidate or {}).get("evidence_text"))
        requested_template = _text(preferences.get("template_id"))
        template = get_pitch_template(requested_template)
        learning_note = ""
        if not requested_template:
            performance = self.pitch_performance()
            best_angle = next(
                (
                    row for row in performance
                    if int(row.get("sample_size") or 0) >= 3
                    and (row.get("meeting_rate_pct") or 0) > 0
                ),
                None,
            )
            if best_angle:
                template = get_pitch_template(_text(best_angle.get("template_id")))
                learning_note = (
                    f"Selected because {best_angle.get('angle_title') or template['name']} has the strongest "
                    f"recorded meeting rate ({best_angle['meeting_rate_pct']}% across "
                    f"{best_angle['sample_size']} sends)."
                )
        tone = _text(preferences.get("tone")).lower() or "warm"
        if tone not in {"warm", "conversational", "concise", "bold"}:
            raise PartnerIntelligenceError("Choose a supported pitch tone.")
        factual_hook = _text(fit_evidence[0]["fact_text"]).rstrip(".")
        recipient_hook_source = ""
        if candidate_evidence_text:
            if recipient_kind == "named_person" and _text(candidate.get("contact_name")):
                recipient_hook_source = candidate_evidence_text
        if not recipient_hook_source and contact_research:
            matching_research = [
                item for item in contact_research
                if _text(item.get("contact_name")).casefold() in {
                    contact_name.casefold(), _text((candidate or {}).get("contact_name")).casefold()
                }
            ]
            if not matching_research and candidate is None and _normalise_contact(contact_email) == _normalise_contact(prospect.get("contact_email")):
                matching_research = contact_research
            if matching_research:
                recipient_hook_source = _text(matching_research[0].get("fact_text"))
        recipient_hook = self._sanitize_recipient_hook(recipient_hook_source).rstrip(".")
        themes = "faith, resilience, purpose, relationships, healing, and personal growth"
        reach = self.reach_proof()
        proof_line = ""
        lifetime = reach.get("lifetime_downloads_plays_views")
        if lifetime:
            proof_parts = [f"{int(lifetime):,} lifetime downloads, plays and views"]
            hours = reach.get("listening_watch_hours")
            countries = reach.get("countries_reached")
            platforms = reach.get("platforms_available")
            episodes = reach.get("released_episodes")
            if hours:
                proof_parts.append(f"{float(hours):,.0f} listening and watch hours")
            if countries:
                proof_parts.append(f"listeners in {int(countries)} countries")
            if platforms:
                proof_parts.append(f"{int(platforms)} confirmed listening and watching destinations")
            if episodes:
                proof_parts.append(f"{int(episodes)} released episodes")
            proof_line = (
                "For context, Mirror Talk's connected sources currently report "
                + ", ".join(proof_parts)
                + ". I am happy to share the source-backed summary rather than make unsupported claims."
            )
        subject = f"A thoughtful Mirror Talk conversation on {prospect['organisation_name']}’s work"
        body = (
            f"Hello {contact_name or 'there'},\n\n"
            f"I came across {prospect['organisation_name']}’s work and noted that {factual_hook}.\n\n"
        ) + (f"I also saw that {recipient_hook}.\n\n" if recipient_hook else "") + (
            f"Mirror Talk: Soulful Conversations creates thoughtful conversations around {themes}. "
            "We believe there may be an audience-first conversation here that gives listeners practical clarity while allowing your work to be understood in depth.\n\n"
        ) + (f"{proof_line}\n\n" if proof_line else "") + (
            "Would you be open to exploring a 30–45 minute conversation focused on the human problem your work addresses, what is timely now, and the insight you most want people to carry forward?\n\n"
            "Warm regards,\nTobi\nMirror Talk: Soulful Conversations"
        )
        strategy_emails = prospect.get("strategy", {}).get("emails") or []
        fallback_angles = (
            ("Shared mission", "Connect the partner's verified work to a listener need."),
            ("Timely editorial moment", "Lead with the most current source-backed development."),
            ("Practical audience value", "Focus on the useful insight listeners can carry forward."),
        )
        fallback_subjects = (
            f"A shared mission opportunity for {prospect['organisation_name']} and Mirror Talk",
            f"A timely Mirror Talk idea inspired by {prospect['organisation_name']}",
            "Could we create something useful for our audiences together?",
        )
        fallback_openings = (
            f"The connection I see is simple: {factual_hook}. That aligns naturally with Mirror Talk's focus on {themes}.",
            f"I noticed a timely reason to reach out: {factual_hook}. It feels like the right moment for a thoughtful conversation rather than a generic promotion.",
            f"What stood out to me is the practical value behind this work: {factual_hook}. I believe our listeners would benefit from exploring what it means in real life.",
        )
        fallback_asks = (
            "Would you be open to a short conversation about whether our missions and audiences genuinely overlap?",
            "Would a brief exploratory call be worthwhile while this work is timely?",
            "Could we compare notes on a useful, audience-first collaboration and see whether there is a natural next step?",
        )
        variants = []
        for index, (title, rationale) in enumerate(fallback_angles):
            variant_body = (
                f"Hello {contact_name or 'there'},\n\n{fallback_openings[index]}\n\n"
                + (f"I also saw that {recipient_hook}.\n\n" if recipient_hook else "")
                + f"I have {template['name'].lower()} in mind: {template['objective']} "
                  f"The value, if the fit is genuine, would be {template['value'][0].lower() + template['value'][1:]}\n\n"
                + (f"{proof_line}\n\n" if proof_line else "")
                + f"{fallback_asks[index]}\n\nWarm regards,\nTobi\nMirror Talk: Soulful Conversations"
            )
            variants.append((fallback_subjects[index], variant_body, title, rationale))
        if strategy_emails:
            variants = [(_text(item.get("subject")), _text(item.get("body")), _text(item.get("angle_title")), _text(item.get("angle_rationale")))
                        for item in strategy_emails[:3] if _text(item.get("subject")) and _text(item.get("body"))]
        while len(variants) < 3:
            title, rationale = fallback_angles[len(variants)]
            variants.append((subject, body, title, rationale))
        if learning_note and variants:
            variant_subject, variant_body, angle_title, angle_rationale = variants[0]
            variants[0] = (
                variant_subject,
                variant_body,
                angle_title,
                f"{angle_rationale} {learning_note}".strip(),
            )
        variants = [
            (
                variant_subject,
                self._finalize_pitch_body(variant_body, prospect),
                angle_title,
                angle_rationale,
            )
            for variant_subject, variant_body, angle_title, angle_rationale in variants
        ]
        recipient_email_key = _normalise_contact(contact_email)
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            version = int(conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM partner_pitch_drafts WHERE prospect_id = ?", (prospect_id,)).fetchone()[0])
            for existing_draft in conn.execute(
                "SELECT id, recipient_email FROM partner_pitch_drafts WHERE prospect_id = ? AND status = 'draft'",
                (prospect_id,),
            ).fetchall():
                existing_email = _normalise_contact(existing_draft["recipient_email"]) or _normalise_contact(prospect.get("contact_email"))
                if existing_email == recipient_email_key:
                    conn.execute("UPDATE partner_pitch_drafts SET status = 'retired' WHERE id = ?", (int(existing_draft["id"]),))
            draft_ids = []
            candidate_id = int(candidate["id"]) if candidate and candidate.get("id") is not None else None
            for offset, (variant_subject, variant_body, angle_title, angle_rationale) in enumerate(variants):
                cursor = conn.execute("""INSERT INTO partner_pitch_drafts
                    (prospect_id, version, subject, body, evidence_ids_json, generated_by, angle_title,
                     angle_rationale, template_id, tone, objective, recipient_name, recipient_email,
                     recipient_role, recipient_candidate_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (prospect_id, version + offset, variant_subject, variant_body,
                     json.dumps([item["id"] for item in fit_evidence]), actor, angle_title, angle_rationale,
                     template["id"], tone, template["objective"], contact_name, contact_email,
                     recipient_role, candidate_id))
                draft_ids.append(int(cursor.lastrowid))
            conn.execute("UPDATE partner_prospects SET status = 'draft', updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?", (prospect_id,))
            self.database._append_audit_event_conn(conn, entity_type="partner_pitch", entity_id=draft_ids[0],
                event_type="pitch_drafted", actor=actor, source="partner_intelligence", before=None,
                after={"prospect_id": prospect_id, "draft_ids": draft_ids, "recipient_name": contact_name,
                       "recipient_email": contact_email, "evidence_ids": [item["id"] for item in fit_evidence],
                       "contact_research_ids": [item["id"] for item in contact_research]})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def draft_pitch_for_recipients(
        self, prospect_id: int, *, actor: str, candidate_ids: List[Any],
        preferences: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Create separate, personalised draft variants for several gathered recipients."""
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        ids: List[int] = []
        for value in candidate_ids or []:
            try:
                candidate_id = int(value)
            except (TypeError, ValueError):
                continue
            if candidate_id > 0 and candidate_id not in ids:
                ids.append(candidate_id)
        if not ids:
            raise PartnerIntelligenceError("Select at least one verified recipient candidate.")
        ids = ids[:12]
        drafted: List[Dict[str, Any]] = []
        errors: List[str] = []
        for candidate_id in ids:
            try:
                updated = self.draft_pitch(
                    prospect_id, actor=actor,
                    preferences={**(preferences or {}), "candidate_id": candidate_id},
                )
                drafted.append({"candidate_id": candidate_id, "draft_count": 3})
                prospect = updated or self.get_prospect(prospect_id) or prospect
            except PartnerIntelligenceError as exc:
                errors.append(f"Candidate {candidate_id}: {exc}")
        if not drafted:
            raise PartnerIntelligenceError("No recipient drafts could be created. " + " ".join(errors[:3]))
        result = self.get_prospect(prospect_id) or prospect
        result["recipient_draft_batch"] = {"drafted": drafted, "errors": errors[:12]}
        return result

    def select_draft(self, draft_id: int, *, actor: str) -> Dict[str, Any]:
        """Select one comparison variant and retire its unapproved alternatives."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute("SELECT * FROM partner_pitch_drafts WHERE id = ?", (draft_id,)).fetchone()
            if not draft or draft["status"] != "draft":
                raise PartnerIntelligenceError("Only an active draft can be selected.")
            prospect_id = int(draft["prospect_id"])
            recipient_email = _normalise_contact(draft["recipient_email"])
            if not recipient_email:
                prospect_row = conn.execute("SELECT contact_email FROM partner_prospects WHERE id = ?", (prospect_id,)).fetchone()
                recipient_email = _normalise_contact(prospect_row["contact_email"] if prospect_row else "")
            conn.execute(
                """UPDATE partner_pitch_drafts SET status = 'retired'
                   WHERE prospect_id = ? AND status = 'draft' AND id != ?
                     AND lower(trim(COALESCE(NULLIF(TRIM(recipient_email), ''),
                         (SELECT COALESCE(contact_email, '') FROM partner_prospects WHERE id = ?), ''))) = ?""",
                (prospect_id, draft_id, prospect_id, recipient_email),
            )
            conn.execute("UPDATE partner_pitch_drafts SET selected_at = CURRENT_TIMESTAMP, selected_by = ? WHERE id = ?", (actor, draft_id))
            self.database._append_audit_event_conn(conn, entity_type="partner_pitch", entity_id=draft_id,
                event_type="pitch_selected", actor=actor, source="partner_intelligence", before=dict(draft), after={"selected": True})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def pitch_performance(self) -> List[Dict[str, Any]]:
        """Attribute downstream outcomes to the exact template and angle used."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = [dict(row) for row in conn.execute(
                """SELECT d.template_id, d.angle_title,
                          COUNT(DISTINCT CASE WHEN d.outbox_id IS NOT NULL THEN d.id END) AS sent,
                          COUNT(DISTINCT CASE WHEN o.outcome = 'handed_off' THEN d.id END) AS handed_off,
                          COUNT(DISTINCT CASE WHEN o.outcome = 'replied' THEN d.id END) AS replies,
                          COUNT(DISTINCT CASE WHEN o.outcome = 'meeting' THEN d.id END) AS meetings,
                          COUNT(DISTINCT CASE WHEN o.outcome = 'booked' THEN d.id END) AS bookings,
                          COUNT(DISTINCT CASE WHEN o.outcome = 'declined' THEN d.id END) AS declined,
                          COUNT(DISTINCT CASE WHEN o.outcome = 'bounced' THEN d.id END) AS bounced,
                          COUNT(DISTINCT CASE WHEN o.outcome = 'complained' THEN d.id END) AS complained,
                          COUNT(DISTINCT CASE WHEN o.outcome = 'opted_out' THEN d.id END) AS opted_out
                   FROM partner_pitch_drafts d
                   LEFT JOIN partner_outreach_outcomes o ON o.pitch_draft_id = d.id
                   WHERE (d.selected_at IS NOT NULL OR d.status = 'approved')
                     AND d.follow_up_of_draft_id IS NULL
                   GROUP BY d.template_id, d.angle_title
                   ORDER BY bookings DESC, meetings DESC, replies DESC, sent DESC"""
            ).fetchall()]

        def wilson(successes: int, total: int) -> tuple[float | None, float | None]:
            if total <= 0:
                return None, None
            z = 1.96
            p = successes / total
            denom = 1 + z * z / total
            center = (p + z * z / (2 * total)) / denom
            half = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / denom
            return round(max(0.0, center - half) * 100, 1), round(min(1.0, center + half) * 100, 1)

        for item in rows:
            sent = int(item.get("sent") or 0)
            item["sample_size"] = sent
            for key, count_key in (
                ("reply_rate_pct", "replies"), ("meeting_rate_pct", "meetings"),
                ("booking_rate_pct", "bookings"), ("decline_rate_pct", "declined"),
                ("bounce_rate_pct", "bounced"), ("complaint_rate_pct", "complained"),
                ("opt_out_rate_pct", "opted_out"),
            ):
                successes = int(item.get(count_key) or 0)
                item[key] = round(successes * 100 / sent, 1) if sent else None
                low, high = wilson(successes, sent)
                item[f"{key}_ci_low"] = low
                item[f"{key}_ci_high"] = high
        return rows

    def update_draft(self, draft_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        """Save operator edits before approval; approved drafts are immutable."""
        subject, body = _text(payload.get("subject")), _text(payload.get("body"))
        if not subject or len(body) < 40:
            raise PartnerIntelligenceError("A subject and complete email body are required.")
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute("SELECT * FROM partner_pitch_drafts WHERE id = ?", (draft_id,)).fetchone()
            if not draft:
                raise PartnerIntelligenceError("Pitch draft not found.")
            if draft["status"] != "draft":
                raise PartnerIntelligenceError("Only unreviewed drafts can be edited.")
            conn.execute("UPDATE partner_pitch_drafts SET subject = ?, body = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (subject, body, draft_id))
            self.database._append_audit_event_conn(conn, entity_type="partner_pitch", entity_id=draft_id,
                event_type="pitch_edited", actor=actor, source="partner_intelligence", before=dict(draft), after={"subject": subject})
            conn.commit()
        return self.get_prospect(int(draft["prospect_id"])) or {}

    def queue_approved_draft(self, draft_id: int, *, actor: str) -> Dict[str, Any]:
        """Hand one approved recipient draft to the reliable outbox exactly once."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute("SELECT * FROM partner_pitch_drafts WHERE id = ?", (draft_id,)).fetchone()
            if not draft or draft["status"] != "approved":
                raise PartnerIntelligenceError("Approve this draft before handing it to email.")
            prospect = conn.execute("SELECT * FROM partner_prospects WHERE id = ?", (draft["prospect_id"],)).fetchone()
        draft_dict = dict(draft) if draft else {}
        prospect_dict = dict(prospect) if prospect else {}
        recipient_name, recipient_email, recipient_role = self._draft_recipient_fields(draft_dict, prospect_dict)
        if not prospect or not recipient_email or not is_plausible_contact_email(recipient_email):
            raise PartnerIntelligenceError("A verified recipient email is required for handoff.")
        recipient_norm = _normalise_contact(recipient_email)
        with self.database._connect() as conn:
            active_rows = conn.execute(
                """SELECT d.id, p.organisation_name
                   FROM partner_pitch_drafts d
                   JOIN email_outbox o ON o.id = d.outbox_id
                   JOIN partner_prospects p ON p.id = d.prospect_id
                   WHERE d.id != ?
                     AND lower(trim(COALESCE(NULLIF(TRIM(d.recipient_email), ''), p.contact_email, ''))) = ?
                     AND o.status IN ('pending', 'sending', 'retrying', 'sent')
                     AND lower(COALESCE(p.status, '')) NOT IN ('rejected', 'suppressed')
                   LIMIT 8""",
                (int(draft_id), recipient_norm),
            ).fetchall()
            allowed_original_id = int(draft_dict.get("follow_up_of_draft_id") or 0)
            active_conflicts = [
                row for row in active_rows
                if not (allowed_original_id and int(row[0]) == allowed_original_id)
            ]
            if active_conflicts:
                names = ", ".join(_text(row[1]) for row in active_conflicts[:3])
                raise PartnerIntelligenceError(
                    "This recipient already has active outreach from "
                    f"{names}. Close that outreach or use a different contact before sending another email."
                )
            if conn.execute(
                "SELECT 1 FROM partner_suppressions WHERE normalized_contact = ?",
                (recipient_norm,),
            ).fetchone():
                raise PartnerIntelligenceError("This contact has opted out and cannot be handed off.")
        key = f"partner-pitch:{draft_id}:v1"
        outbox_id = self.database.enqueue_email_outbox(
            interview_id=None, email_type="partner_outreach", sent_to=recipient_email,
            subject=draft["subject"], body=draft["body"], idempotency_key=key,
            correlation_id=f"partner:{prospect['id']}:draft:{draft_id}",
        )
        with self.database._connect() as conn:
            conn.execute("UPDATE partner_pitch_drafts SET outbox_id = ? WHERE id = ?", (outbox_id, draft_id))
            self.database._append_audit_event_conn(conn, entity_type="partner_pitch", entity_id=draft_id,
                event_type="pitch_handed_off", actor=actor, source="partner_intelligence",
                after={"outbox_id": outbox_id, "recipient_email": recipient_email})
            conn.commit()
        self.record_outcome(int(prospect["id"]), {"outcome": "handed_off", "pitch_draft_id": draft_id}, actor=actor)
        return self.get_prospect(int(prospect["id"])) or {}

    def review_draft(self, draft_id: int, decision: str, *, actor: str, reason: str = "") -> Dict[str, Any]:
        if decision not in {"approved", "rejected"}:
            raise PartnerIntelligenceError("Draft decision must be approved or rejected.")
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute("SELECT * FROM partner_pitch_drafts WHERE id = ?", (draft_id,)).fetchone()
            if not draft:
                raise PartnerIntelligenceError("Pitch draft not found.")
            prospect_id = int(draft["prospect_id"])
            recipient_email = _normalise_contact(draft["recipient_email"])
            if not recipient_email:
                prospect_row = conn.execute("SELECT contact_email FROM partner_prospects WHERE id = ?", (prospect_id,)).fetchone()
                recipient_email = _normalise_contact(prospect_row["contact_email"] if prospect_row else "")
            if decision == "approved":
                conn.execute(
                    """UPDATE partner_pitch_drafts SET status = 'retired'
                       WHERE prospect_id = ? AND status = 'approved' AND id != ?
                         AND lower(trim(COALESCE(NULLIF(TRIM(recipient_email), ''),
                             (SELECT COALESCE(contact_email, '') FROM partner_prospects WHERE id = ?), ''))) = ?""",
                    (prospect_id, draft_id, prospect_id, recipient_email),
                )
            conn.execute("UPDATE partner_pitch_drafts SET status = ?, review_reason = ?, approved_by = ?, approved_at = CASE WHEN ? = 'approved' THEN CURRENT_TIMESTAMP ELSE NULL END WHERE id = ?",
                         (decision, _text(reason), actor if decision == "approved" else None, decision, draft_id))
            conn.execute("UPDATE partner_prospects SET status = ?, updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?",
                         (decision, prospect_id))
            self.database._append_audit_event_conn(conn, entity_type="partner_pitch", entity_id=draft_id,
                event_type=f"pitch_{decision}", actor=actor, source="partner_intelligence", reason=_text(reason), before=dict(draft), after={"status": decision})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def record_outcome(self, prospect_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        outcome = _text(payload.get("outcome")).lower()
        if outcome not in OUTCOMES:
            raise PartnerIntelligenceError("Unsupported outreach outcome.")
        prospect = self.get_prospect(prospect_id)
        if not prospect:
            raise PartnerIntelligenceError("Prospect not found.")
        if outcome in {"handed_off", "contacted", "bounced", "complained"} and not any(draft["status"] == "approved" for draft in prospect["drafts"]):
            raise PartnerIntelligenceError("A human-approved pitch is required before a handoff or contact outcome.")
        draft_id = payload.get("pitch_draft_id")
        primary_email = _normalise_contact(prospect.get("contact_email"))
        target_email = primary_email
        matching = None
        if draft_id not in (None, ""):
            matching = next((item for item in prospect.get("drafts", []) if int(item.get("id") or 0) == int(draft_id)), None)
            if not matching:
                raise PartnerIntelligenceError("The pitch draft does not belong to this prospect.")
            _, draft_email, _ = self._draft_recipient_fields(matching, prospect)
            target_email = _normalise_contact(draft_email) or primary_email
        progression = {"handed_off": 1, "contacted": 2, "replied": 3, "meeting": 4, "booked": 5}
        terminal_negative = {"declined", "opted_out", "bounced", "complained"}
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            prior_rows = conn.execute(
                """SELECT outcome FROM partner_outreach_outcomes
                   WHERE prospect_id = ? AND COALESCE(pitch_draft_id, 0) = COALESCE(?, 0)
                     AND lower(COALESCE(recipient_email, '')) = ?
                   ORDER BY id DESC""",
                (int(prospect_id), draft_id, target_email),
            ).fetchall()
            prior = [str(row["outcome"] or "").lower() for row in prior_rows]
            if prior:
                if prior[0] == outcome:
                    return self.get_prospect(prospect_id) or {}
                if any(item in terminal_negative for item in prior):
                    raise PartnerIntelligenceError("This outreach is already closed with a terminal outcome.")
                if outcome in progression and prior[0] in progression and progression[outcome] < progression[prior[0]]:
                    raise PartnerIntelligenceError("Outreach outcomes cannot move backwards in the relationship lifecycle.")
            status = "suppressed" if outcome in SUPPRESSING_OUTCOMES else ({
                "handed_off": "approved", "replied": "responded", "meeting": "responded",
                "booked": "booked", "declined": "rejected",
            }.get(outcome, outcome))
            if outcome in SUPPRESSING_OUTCOMES and target_email and primary_email and target_email != primary_email:
                status = _text(prospect.get("status")) or "research"
            notes = _text(payload.get("notes"))
            cursor = conn.execute(
                """INSERT INTO partner_outreach_outcomes
                   (prospect_id, pitch_draft_id, outcome, notes, actor, recipient_email)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (prospect_id, draft_id, outcome, notes, actor, target_email),
            )
            if outcome in SUPPRESSING_OUTCOMES:
                contact = target_email or _normalise_contact(prospect.get("website"))
                if contact:
                    reason = {
                        "opted_out": notes or "opted out",
                        "bounced": notes or "bounced",
                        "complained": notes or "complained",
                    }[outcome]
                    conn.execute("INSERT OR IGNORE INTO partner_suppressions (normalized_contact, reason, actor) VALUES (?, ?, ?)", (contact, reason[:240], actor))
            conn.execute("UPDATE partner_prospects SET status = ?, updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?", (status, prospect_id))
            self.database._append_audit_event_conn(conn, entity_type="partner_prospect", entity_id=prospect_id,
                event_type=f"outcome_{outcome}", actor=actor, source="partner_intelligence", after={"outcome_id": int(cursor.lastrowid)})
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    @staticmethod
    def _follow_up_body(prospect: Dict[str, Any], recipient_name: str = "") -> str:
        salutation = _salutation_name(recipient_name or prospect.get("contact_name"))
        organisation = _text(prospect.get("organisation_name")) or "your work"
        return (
            f"Hi {salutation},\n\n"
            "I wanted to gently bring this back to the top of your inbox in case it slipped through during a busy week.\n\n"
            "I still think there’s a thoughtful conversation here between Mirror Talk’s listeners and "
            f"{organisation}’s work, and I’d be glad to explore it whenever the timing is right.\n\n"
            "If it isn’t a fit right now, just let me know and I’ll close the loop.\n\n"
            "Warm regards,\nTobi\nMirror Talk: Soulful Conversations"
        )

    def draft_follow_up(self, draft_id: int, *, actor: str, force: bool = False) -> Dict[str, Any]:
        """Draft one short, grounded follow-up for a sent pitch with no recorded reply."""
        draft_id = int(draft_id or 0)
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            original = conn.execute(
                "SELECT * FROM partner_pitch_drafts WHERE id = ?", (draft_id,)
            ).fetchone()
            if not original:
                raise PartnerIntelligenceError("Pitch draft not found.")
            if original["follow_up_of_draft_id"]:
                raise PartnerIntelligenceError("Follow-ups can only be drafted from the original pitch.")
            outbox_row = conn.execute(
                "SELECT * FROM email_outbox WHERE id = ?", (int(original["outbox_id"] or 0),)
            ).fetchone() if original["outbox_id"] else None
            if not outbox_row or outbox_row["status"] != "sent":
                raise PartnerIntelligenceError(
                    "A follow-up can only be drafted after the original email has been sent."
                )
            prospect_id = int(original["prospect_id"])
            prospect = conn.execute(
                "SELECT * FROM partner_prospects WHERE id = ?", (prospect_id,)
            ).fetchone()
            if not prospect:
                raise PartnerIntelligenceError("Prospect not found.")
            recipient_name, recipient_email, recipient_role = self._draft_recipient_fields(
                dict(original), dict(prospect)
            )
            recipient_norm = _normalise_contact(recipient_email)
            same_recipient_drafts = []
            for candidate_draft in conn.execute(
                "SELECT * FROM partner_pitch_drafts WHERE prospect_id = ?", (prospect_id,)
            ).fetchall():
                candidate_dict = dict(candidate_draft)
                _, candidate_email, _ = self._draft_recipient_fields(candidate_dict, dict(prospect))
                if _normalise_contact(candidate_email) == recipient_norm:
                    same_recipient_drafts.append(candidate_dict)
            same_recipient_draft_ids = [int(item["id"]) for item in same_recipient_drafts]
            outcome_rows = conn.execute(
                "SELECT outcome, pitch_draft_id FROM partner_outreach_outcomes WHERE prospect_id = ?",
                (prospect_id,),
            ).fetchall()
            outcomes = [
                row["outcome"] for row in outcome_rows
                if row["pitch_draft_id"] is None or int(row["pitch_draft_id"]) in same_recipient_draft_ids
            ]
            if any(outcome in TERMINAL_OUTCOMES for outcome in outcomes):
                raise PartnerIntelligenceError(
                    "This outreach already has a final outcome; no follow-up is needed."
                )
            follow_ups = [dict(row) for row in conn.execute(
                """SELECT d.*, o.status AS outbox_status
                   FROM partner_pitch_drafts d LEFT JOIN email_outbox o ON o.id = d.outbox_id
                   WHERE d.prospect_id = ? AND d.follow_up_of_draft_id IS NOT NULL
                     AND d.status != 'retired' AND d.outbox_id IS NOT NULL
                     AND o.status IN ('pending', 'sending', 'retrying', 'sent')""",
                (prospect_id,),
            ).fetchall() if _normalise_contact(self._draft_recipient_fields(dict(row), dict(prospect))[1]) == recipient_norm]
            if follow_ups:
                raise PartnerIntelligenceError(
                    "A follow-up has already been queued or sent for this outreach."
                )
            pending_rows = conn.execute(
                """SELECT * FROM partner_pitch_drafts
                   WHERE prospect_id = ? AND follow_up_of_draft_id IS NOT NULL
                     AND status != 'retired' AND outbox_id IS NULL
                     AND status IN ('draft', 'approved')
                   ORDER BY id DESC""",
                (prospect_id,),
            ).fetchall()
            pending = next((
                row for row in pending_rows
                if _normalise_contact(self._draft_recipient_fields(dict(row), dict(prospect))[1]) == recipient_norm
            ), None)
            if pending and not force:
                return self.get_prospect(prospect_id) or {}
            if conn.execute(
                "SELECT 1 FROM partner_suppressions WHERE normalized_contact = ?",
                (recipient_norm,),
            ).fetchone():
                raise PartnerIntelligenceError("This contact is suppressed and cannot receive a follow-up.")
            sent_at = _parse_date(
                outbox_row["sent_at"] or outbox_row["updated_at"] or outbox_row["created_at"]
            )
            threshold = _follow_up_after_days()
            elapsed = (datetime.now(timezone.utc) - sent_at).days if sent_at else 0
            if not force and elapsed < threshold:
                raise PartnerIntelligenceError(
                    f"Follow-ups are suggested after {threshold} days without a reply. "
                    f"This email was sent {max(0, elapsed)} day(s) ago."
                )
            subject = _text(original["subject"])
            follow_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
            body = self._finalize_pitch_body(
                self._follow_up_body(dict(prospect), recipient_name), None
            )
            version = int(conn.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM partner_pitch_drafts WHERE prospect_id = ?",
                (prospect_id,),
            ).fetchone()[0])
            if pending:
                conn.execute(
                    "UPDATE partner_pitch_drafts SET status = 'retired' WHERE id = ?",
                    (int(pending["id"]),),
                )
            cursor = conn.execute(
                """INSERT INTO partner_pitch_drafts
                   (prospect_id, version, subject, body, evidence_ids_json, generated_by,
                    angle_title, angle_rationale, template_id, tone, objective,
                    selected_at, selected_by, follow_up_of_draft_id,
                    recipient_name, recipient_email, recipient_role, recipient_candidate_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?, ?, ?, ?)""",
                (
                    prospect_id, version, follow_subject, body,
                    _text(original["evidence_ids_json"]) or "[]", actor,
                    _text(original["angle_title"]) or "Partnership follow-up",
                    _text(original["angle_rationale"]) or "Short follow-up to the earlier pitch.",
                    _text(original["template_id"]) or "editorial_conversation",
                    _text(original["tone"]) or "warm",
                    "Polite follow-up to the earlier conversation", actor, int(original["id"]),
                    recipient_name, recipient_email, recipient_role, original["recipient_candidate_id"],
                ),
            )
            new_id = int(cursor.lastrowid)
            self.database._append_audit_event_conn(
                conn, entity_type="partner_pitch", entity_id=new_id,
                event_type="follow_up_drafted", actor=actor, source="partner_intelligence",
                before=None, after={"prospect_id": prospect_id, "follow_up_of_draft_id": int(original["id"])},
            )
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def handle_delivery_failure(
        self, *, provider_message_id: str, event_type: str, recipient: str = "",
        detail: str = "", actor: str = "resend-webhook",
    ) -> Dict[str, Any]:
        """Suppress a partner contact and record the outcome when delivery bounces or complains."""
        outcome = {"email.bounced": "bounced", "email.complained": "complained"}.get(
            _text(event_type).lower()
        )
        provider_message_id = _text(provider_message_id)
        if not outcome or not provider_message_id:
            return {"partner_matched": False}
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            outbox = conn.execute(
                "SELECT id FROM email_outbox WHERE provider_message_id = ? ORDER BY id DESC LIMIT 1",
                (provider_message_id,),
            ).fetchone()
            if not outbox:
                return {"partner_matched": False}
            draft = conn.execute(
                "SELECT * FROM partner_pitch_drafts WHERE outbox_id = ? ORDER BY id DESC LIMIT 1",
                (int(outbox["id"]),),
            ).fetchone()
            if not draft:
                return {"partner_matched": False}
            prospect = conn.execute(
                "SELECT * FROM partner_prospects WHERE id = ?", (int(draft["prospect_id"]),)
            ).fetchone()
            if not prospect:
                return {"partner_matched": False}
            _, recipient_email, _ = self._draft_recipient_fields(dict(draft), dict(prospect))
            recipient_email_norm = _normalise_contact(recipient_email)
            primary_email = _normalise_contact(prospect["contact_email"])
            given_email = _sender_address(recipient)
            if given_email and recipient_email_norm and given_email != recipient_email_norm:
                return {"partner_matched": False}
            existing = conn.execute(
                "SELECT 1 FROM partner_outreach_outcomes WHERE pitch_draft_id = ? AND outcome = ? LIMIT 1",
                (int(draft["id"]), outcome),
            ).fetchone()
            if existing:
                return {
                    "partner_matched": True, "partner_outcome": outcome,
                    "partner_suppressed": False, "partner_duplicate": True,
                }
            notes = _text(detail)[:240] or (
                "Delivery bounced" if outcome == "bounced" else "Spam complaint recorded"
            )
            conn.execute(
                """INSERT INTO partner_outreach_outcomes
                   (prospect_id, pitch_draft_id, outcome, notes, actor) VALUES (?, ?, ?, ?, ?)""",
                (int(prospect["id"]), int(draft["id"]), outcome, notes, actor),
            )
            address = recipient_email_norm or primary_email or given_email
            if address:
                conn.execute(
                    "INSERT OR IGNORE INTO partner_suppressions (normalized_contact, reason, actor) VALUES (?, ?, ?)",
                    (address, f"resend_{outcome}", actor),
                )
            if address == primary_email or not primary_email:
                conn.execute(
                    "UPDATE partner_prospects SET status = 'suppressed', updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?",
                    (int(prospect["id"]),),
                )
            conn.execute(
                """UPDATE partner_pitch_drafts SET status = 'retired'
                   WHERE prospect_id = ? AND status IN ('draft', 'approved') AND outbox_id IS NULL
                     AND lower(trim(COALESCE(NULLIF(TRIM(recipient_email), ''), ?))) = ?""",
                (int(prospect["id"]), _text(prospect["contact_email"]), address),
            )
            if address:
                conn.execute(
                    """UPDATE email_outbox SET status = 'cancelled',
                           last_error = 'Recipient suppressed after delivery failure.', updated_at = CURRENT_TIMESTAMP
                       WHERE email_type = 'partner_outreach' AND status IN ('pending', 'retrying')
                         AND lower(trim(sent_to)) = ?""",
                    (address,),
                )
            self.database._append_audit_event_conn(
                conn, entity_type="partner_prospect", entity_id=int(prospect["id"]),
                event_type=f"outcome_{outcome}", actor=actor, source="resend-webhook",
                after={"outcome": outcome, "outbox_id": int(outbox["id"]), "recipient_email": recipient_email},
            )
            conn.commit()
        return {
            "partner_matched": True, "partner_outcome": outcome,
            "partner_suppressed": True, "prospect_id": int(prospect["id"]),
        }

    def outreach_send_block_reason(self, outbox_id: int) -> str:
        """Final send-time suppression check for a partner outreach outbox entry."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            entry = conn.execute(
                "SELECT sent_to, email_type FROM email_outbox WHERE id = ?", (int(outbox_id),)
            ).fetchone()
            if not entry or _text(entry["email_type"]) != "partner_outreach":
                return ""
            recipient = _normalise_contact(entry["sent_to"])
            draft = conn.execute(
                """SELECT d.id, d.recipient_email, p.contact_email, p.status AS prospect_status
                   FROM partner_pitch_drafts d
                   JOIN partner_prospects p ON p.id = d.prospect_id
                   WHERE d.outbox_id = ? ORDER BY d.id DESC LIMIT 1""",
                (int(outbox_id),),
            ).fetchone()
            emails = {recipient}
            if draft:
                if _text(draft["prospect_status"]).lower() == "suppressed":
                    return "Prospect is suppressed."
                emails.add(_normalise_contact(draft["recipient_email"]))
                emails.add(_normalise_contact(draft["contact_email"]))
            emails.discard("")
            if not emails:
                return ""
            placeholders = ",".join("?" for _ in emails)
            suppressed = conn.execute(
                f"SELECT 1 FROM partner_suppressions WHERE normalized_contact IN ({placeholders}) LIMIT 1",
                tuple(sorted(emails)),
            ).fetchone()
            if suppressed:
                return "Recipient is suppressed and cannot receive partner outreach."
        return ""

    def record_opt_out(
        self, draft_id: int, outbox_id: int, *, actor: str = "partner-email-optout"
    ) -> Dict[str, Any]:
        """Record one recipient's opt-out; suppress only that recipient address."""
        draft_id, outbox_id = int(draft_id or 0), int(outbox_id or 0)
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute(
                "SELECT * FROM partner_pitch_drafts WHERE id = ? AND outbox_id = ?",
                (draft_id, outbox_id),
            ).fetchone()
            prospect = conn.execute(
                "SELECT * FROM partner_prospects WHERE id = ?",
                (int(draft["prospect_id"]),),
            ).fetchone() if draft else None
            if not draft or not prospect:
                raise PartnerIntelligenceError("Invalid opt-out link.")
            existing = conn.execute(
                "SELECT 1 FROM partner_outreach_outcomes WHERE pitch_draft_id = ? AND outcome = 'opted_out' LIMIT 1",
                (draft_id,),
            ).fetchone()
            if existing:
                return {"recorded": False, "already_opted_out": True}
            _, recipient_email, _ = self._draft_recipient_fields(dict(draft), dict(prospect))
            address = _normalise_contact(recipient_email) or _normalise_contact(prospect["contact_email"])
            conn.execute(
                """INSERT INTO partner_outreach_outcomes
                   (prospect_id, pitch_draft_id, outcome, notes, actor)
                   VALUES (?, ?, 'opted_out', ?, ?)""",
                (int(prospect["id"]), draft_id, "One-click opt-out from partner email", actor),
            )
            if address:
                conn.execute(
                    "INSERT OR IGNORE INTO partner_suppressions (normalized_contact, reason, actor) VALUES (?, 'one_click_opt_out', ?)",
                    (address, actor),
                )
            if address and address == _normalise_contact(prospect["contact_email"]):
                conn.execute(
                    "UPDATE partner_prospects SET status = 'suppressed', updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?",
                    (int(prospect["id"]),),
                )
            conn.execute(
                """UPDATE partner_pitch_drafts SET status = 'retired'
                   WHERE prospect_id = ? AND status IN ('draft', 'approved') AND outbox_id IS NULL
                     AND lower(trim(COALESCE(NULLIF(TRIM(recipient_email), ''), ?))) = ?""",
                (int(prospect["id"]), _text(prospect["contact_email"]), address),
            )
            if address:
                conn.execute(
                    """UPDATE email_outbox SET status = 'cancelled',
                           last_error = 'Recipient opted out before delivery.', updated_at = CURRENT_TIMESTAMP
                       WHERE email_type = 'partner_outreach' AND status IN ('pending', 'retrying')
                         AND lower(trim(sent_to)) = ?""",
                    (address,),
                )
            self.database._append_audit_event_conn(
                conn, entity_type="partner_prospect", entity_id=int(prospect["id"]),
                event_type="outcome_opted_out", actor=actor, source="partner-email-optout",
                after={"outcome": "opted_out", "draft_id": draft_id, "recipient_email": recipient_email},
            )
            conn.commit()
        return {"recorded": True, "already_opted_out": False}

    def process_inbound_message(
        self, payload: Dict[str, Any], *, actor: str = "inbound-email"
    ) -> Dict[str, Any]:
        """Match one inbound email to a partner outreach and record a human reply, ignoring auto-replies."""
        sender = _sender_address(
            payload.get("from") or payload.get("sender") or payload.get("email")
        )
        if not sender:
            return {"matched": False, "reason": "missing_sender"}
        subject = _text(payload.get("subject"))[:300]
        message_id = _text(
            payload.get("message_id") or payload.get("message-id") or payload.get("id")
        )
        headers = payload.get("headers") if isinstance(payload.get("headers"), dict) else {}
        auto_flag = payload.get("auto_submitted")
        auto = _looks_like_auto_reply(subject, headers)
        if auto_flag is not None and _text(auto_flag).casefold() not in {"", "no", "false", "0"}:
            auto = True
        received_at = _text(payload.get("received_at"))[:64]
        if message_id:
            key_source = f"mid|{message_id}"
        else:
            snippet = _text(payload.get("text") or payload.get("body"))[:400]
            key_source = f"msg|{sender}|{subject}|{received_at}|{snippet}"
        message_key = hashlib.sha256(key_source.encode("utf-8")).hexdigest()
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            existing = conn.execute(
                "SELECT * FROM partner_inbound_messages WHERE message_key = ?", (message_key,)
            ).fetchone()
            if existing:
                return {
                    "matched": True, "duplicate": True, "kind": existing["kind"],
                    "prospect_id": int(existing["prospect_id"] or 0),
                }
            rows = conn.execute(
                """SELECT p.id AS prospect_id, p.organisation_name, p.contact_email,
                          COALESCE(NULLIF(TRIM(d.recipient_email), ''), p.contact_email) AS recipient_email,
                          d.id AS draft_id, d.follow_up_of_draft_id, o.sent_at
                   FROM partner_prospects p
                   JOIN partner_pitch_drafts d ON d.prospect_id = p.id
                   JOIN email_outbox o ON o.id = d.outbox_id
                   WHERE o.status = 'sent'"""
            ).fetchall()
            candidates = [
                row for row in rows if _sender_address(row["recipient_email"]) == sender
            ]
            if not candidates:
                return {"matched": False, "reason": "no_sent_outreach_to_sender", "kind": "auto_reply" if auto else "reply"}
            candidates.sort(
                key=lambda row: (str(row["sent_at"] or ""), int(row["draft_id"] or 0)), reverse=True
            )
            match = candidates[0]
            prospect_id, draft_id = int(match["prospect_id"]), int(match["draft_id"])
            kind = "auto_reply" if auto else "reply"
            conn.execute(
                """INSERT INTO partner_inbound_messages
                   (message_key, prospect_id, pitch_draft_id, sender, subject, kind, received_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (message_key, prospect_id, draft_id, sender, subject, kind, received_at),
            )
            outcome = None
            if kind == "reply":
                already_replied = conn.execute(
                    "SELECT 1 FROM partner_outreach_outcomes WHERE pitch_draft_id = ? AND outcome = 'replied' LIMIT 1",
                    (draft_id,),
                ).fetchone()
                if not already_replied:
                    notes = f"Reply received: {subject}"[:240] if subject else "Reply received"
                    conn.execute(
                        """INSERT INTO partner_outreach_outcomes
                           (prospect_id, pitch_draft_id, outcome, notes, actor) VALUES (?, ?, 'replied', ?, ?)""",
                        (prospect_id, draft_id, notes, actor),
                    )
                    conn.execute(
                        "UPDATE partner_prospects SET status = 'responded', updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?",
                        (prospect_id,),
                    )
                    self.database._append_audit_event_conn(
                        conn, entity_type="partner_prospect", entity_id=prospect_id,
                        event_type="outcome_replied", actor=actor, source="inbound-email",
                        after={"sender": sender, "subject": subject, "auto_detected": True},
                    )
                    outcome = "replied"
            conn.commit()
        return {
            "matched": True, "duplicate": False, "kind": kind,
            "prospect_id": prospect_id, "outcome": outcome,
        }

    @staticmethod
    def partner_inbound_config() -> Dict[str, Any]:
        """Describe the Resend inbound reply path configured for partner outreach."""
        from email.utils import formataddr, parseaddr

        reply_to_raw = os.environ.get("MIRROR_TALK_PARTNER_REPLY_TO", "").strip()
        receiving = os.environ.get("MIRROR_TALK_PARTNER_REPLY_RECEIVING_ADDRESS", "").strip().casefold()
        if not is_plausible_contact_email(receiving):
            receiving = ""
        inbox_id = os.environ.get("MIRROR_TALK_PARTNER_REPLY_INBOX_ID", "").strip()
        forward_raw = os.environ.get("MIRROR_TALK_PARTNER_REPLY_FORWARD_TO", "").strip()
        forward_targets = [
            address.strip().casefold()
            for address in forward_raw.split(",")
            if address.strip() and is_plausible_contact_email(address.strip().casefold())
        ]
        enabled = os.environ.get("MIRROR_TALK_PARTNER_INBOUND_ENABLED", "false").strip().lower() == "true"
        try:
            interval = int(float(os.environ.get("MIRROR_TALK_PARTNER_REPLY_SYNC_INTERVAL_SECONDS", "600") or "600"))
        except (TypeError, ValueError):
            interval = 600
        reply_to = ""
        reply_to_address = ""
        if reply_to_raw:
            name, address = parseaddr(reply_to_raw)
            address = address.strip().casefold()
            clean_name = re.sub(r"[\r\n<>]", " ", name).strip()[:80]
            if is_plausible_contact_email(address):
                reply_to_address = address
                reply_to = formataddr((clean_name, address)) if clean_name else address
        api_key_present = bool(PartnerIntelligence._inbound_api_key())
        configured = bool(enabled and reply_to and receiving and api_key_present)
        return {
            "enabled": enabled,
            "configured": configured,
            "reply_to": reply_to,
            "reply_to_address": reply_to_address,
            "receiving_address": receiving,
            "inbox_id": inbox_id,
            "forward_to": forward_targets,
            "api_key_present": api_key_present,
            "interval_seconds": max(120, interval),
        }

    @staticmethod
    def _inbound_api_key() -> str:
        return (
            os.environ.get("MIRROR_TALK_PARTNER_INBOUND_API_KEY", "").strip()
            or os.environ.get("MIRROR_TALK_RESEND_BROADCASTS_API_KEY", "").strip()
        )

    def _resend_received_email(self, email_id: str) -> Dict[str, Any]:
        """Fetch full received-email metadata (headers and text) from Resend."""
        import requests

        api_key = self._inbound_api_key()
        email_id = _text(email_id)
        if not api_key or not email_id:
            return {}
        try:
            response = requests.get(
                f"https://api.resend.com/emails/receiving/{email_id}",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=20,
            )
        except Exception as exc:
            logger.warning("Resend received-email fetch failed: %s", exc.__class__.__name__)
            return {}
        if response.status_code != 200:
            logger.warning("Resend received-email fetch returned HTTP %s", response.status_code)
            return {}
        try:
            payload = response.json()
        except ValueError:
            return {}
        return payload if isinstance(payload, dict) else {}

    def _forward_partner_reply(
        self, *, config: Dict[str, Any], sender: str, subject: str, text_body: str,
        message_id: str, email_id: str = "",
    ) -> bool:
        """Send a clean plain-text copy of a matched reply to the operator's inbox."""
        import requests

        api_key = os.environ.get("MIRROR_TALK_RESEND_API_KEY", "").strip()
        forward_targets = list(config.get("forward_to") or [])
        from_email = os.environ.get("MIRROR_TALK_FROM_EMAIL", "").strip()
        sender_address = _sender_address(sender)
        if not api_key or not forward_targets or not from_email or not sender_address:
            return False
        from_name = os.environ.get("MIRROR_TALK_FROM_NAME", "").strip() or "Mirror Talk"
        body_text = _text(text_body)[:20000] or "(No plain-text body was provided. View the original reply in Resend.)"
        forward_subject = _text(subject) or "(no subject)"
        if not forward_subject.casefold().startswith(("fwd:", "fw:")):
            forward_subject = f"Fwd: {forward_subject}"
        note = (
            f"Forwarded reply from {_text(sender) or sender_address} for partner outreach.\n"
            f"Hit Reply to answer {sender_address} directly — your reply goes straight to them.\n\n"
            "---------- Original reply ----------\n"
        )
        payload = {
            "from": f"{from_name} <{from_email}>",
            "to": forward_targets,
            "reply_to": [sender_address],
            "subject": forward_subject,
            "text": note + body_text,
        }
        idem_source = f"partner-reply-forward|{email_id}|{message_id or sender_address}"
        idem = hashlib.sha256(idem_source.encode("utf-8")).hexdigest()[:48]
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Idempotency-Key": f"partner-reply-forward-{idem}"[:256],
        }
        try:
            response = requests.post(
                "https://api.resend.com/emails", headers=headers, json=payload, timeout=20
            )
        except Exception as exc:
            logger.warning("Partner reply forward failed: %s", exc.__class__.__name__)
            return False
        if 200 <= response.status_code < 300:
            return True
        logger.warning("Partner reply forward returned HTTP %s", response.status_code)
        return False

    def handle_resend_received_email(
        self, *, email_id: str, sender: str = "", subject: str = "", message_id: str = "",
        received_at: str = "", actor: str = "resend-inbound",
    ) -> Dict[str, Any]:
        """Match one Resend-received email as a partner reply and forward a copy if matched."""
        config = self.partner_inbound_config()
        if not config["configured"]:
            return {"matched": False, "reason": "not_configured"}
        full = self._resend_received_email(email_id) if email_id else {}
        headers: Dict[str, str] = {}
        text_body = ""
        if full:
            headers = {
                str(key).casefold(): _text(value)
                for key, value in (full.get("headers") or {}).items()
                if _text(key)
            }
            sender = _text(full.get("from")) or sender
            subject = _text(full.get("subject")) or subject
            message_id = _text(full.get("message_id")) or message_id
            text_body = _text(full.get("text")) or self._visible_text(_text(full.get("html")))
        result = self.process_inbound_message(
            {
                "from": sender, "subject": subject, "message_id": message_id,
                "received_at": received_at, "text": text_body, "headers": headers,
            },
            actor=actor,
        )
        forwarded = False
        if (
            result.get("matched")
            and not result.get("duplicate")
            and result.get("kind") == "reply"
        ):
            forwarded = self._forward_partner_reply(
                config=config, sender=sender, subject=subject,
                text_body=text_body, message_id=message_id, email_id=email_id,
            )
        return {**result, "forwarded": forwarded}

    def process_resend_inbound_event(
        self, event_type: str, data: Dict[str, Any], *, actor: str = "resend-inbound"
    ) -> Dict[str, Any]:
        """Process signed Resend email.received / inbox.email.received webhook data."""
        config = self.partner_inbound_config()
        if not config["configured"]:
            return {"matched": False, "reason": "not_configured"}
        event_type = _text(event_type).lower()
        data = data if isinstance(data, dict) else {}
        summary = data.get("email") if isinstance(data.get("email"), dict) else {}
        if event_type == "inbox.email.received":
            inbox_id = _text(data.get("inbox_id"))
            if config["inbox_id"] and inbox_id and inbox_id != config["inbox_id"]:
                return {"matched": False, "reason": "other_inbox"}
            if _text(summary.get("direction")).lower() == "outbound":
                return {"matched": False, "reason": "outbound"}
            email_id = _text(data.get("email_id") or summary.get("id"))
            sender = _text(summary.get("from"))
            subject = _text(summary.get("subject"))
            message_id = _text(summary.get("message_id"))
            received_at = _text(summary.get("received_at") or data.get("created_at"))
        elif event_type == "email.received":
            email_id = _text(data.get("email_id") or data.get("id"))
            raw_to = data.get("to") if isinstance(data.get("to"), list) else []
            recipients = {_sender_address(item) for item in raw_to}
            allowed_recipients = {
                item for item in (config["receiving_address"], config["reply_to_address"]) if item
            }
            if allowed_recipients and not (recipients & allowed_recipients):
                return {"matched": False, "reason": "other_recipient"}
            sender = _text(data.get("from"))
            subject = _text(data.get("subject"))
            message_id = _text(data.get("message_id"))
            received_at = _text(data.get("created_at"))
        else:
            return {"matched": False, "reason": "unsupported_event"}
        return self.handle_resend_received_email(
            email_id=email_id, sender=sender, subject=subject,
            message_id=message_id, received_at=received_at, actor=actor,
        )

    def sync_partner_replies_from_resend(
        self, *, actor: str = "partner-reply-sync", limit: int = 20
    ) -> Dict[str, Any]:
        """Poll recently received Resend emails as a safety net behind the webhook."""
        import requests

        config = self.partner_inbound_config()
        if not config["configured"]:
            raise PartnerIntelligenceError("Resend inbound reply detection is not configured.")
        api_key = self._inbound_api_key()
        summary: Dict[str, Any] = {
            "provider": "resend_inbound", "fetched": 0, "matched": 0, "replied": 0,
            "auto_replies": 0, "duplicates": 0, "forwarded": 0, "errors": [],
            "checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        }
        try:
            response = requests.get(
                "https://api.resend.com/emails/receiving",
                params={"limit": max(1, min(100, int(limit)))},
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=20,
            )
            response.raise_for_status()
            items = response.json().get("data") or []
        except Exception as exc:
            raise PartnerIntelligenceError(
                f"Could not list received Resend emails: {exc.__class__.__name__}"
            ) from exc
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_to = item.get("to") if isinstance(item.get("to"), list) else []
            recipients = {_sender_address(value) for value in raw_to}
            allowed = {value for value in (config["receiving_address"], config["reply_to_address"]) if value}
            if allowed and not (recipients & allowed):
                continue
            summary["fetched"] += 1
            try:
                result = self.handle_resend_received_email(
                    email_id=_text(item.get("id")),
                    sender=_text(item.get("from")),
                    subject=_text(item.get("subject")),
                    message_id=_text(item.get("message_id")),
                    received_at=_text(item.get("created_at")),
                    actor=actor,
                )
            except Exception as exc:
                summary["errors"].append(str(exc)[:200])
                continue
            if not result.get("matched"):
                continue
            summary["matched"] += 1
            if result.get("duplicate"):
                summary["duplicates"] += 1
            elif result.get("kind") == "reply":
                summary["replied"] += 1
            else:
                summary["auto_replies"] += 1
            if result.get("forwarded"):
                summary["forwarded"] += 1
        return summary

    @staticmethod
    def partner_reply_imap_config() -> Dict[str, Any]:
        try:
            port = int(os.environ.get("MIRROR_TALK_PARTNER_IMAP_PORT", "993") or "993")
        except (TypeError, ValueError):
            port = 993
        try:
            interval = int(float(os.environ.get("MIRROR_TALK_PARTNER_REPLY_SYNC_INTERVAL_SECONDS", "900") or "900"))
        except (TypeError, ValueError):
            interval = 900
        return {
            "enabled": os.environ.get("MIRROR_TALK_PARTNER_IMAP_ENABLED", "false").strip().lower() == "true",
            "host": os.environ.get("MIRROR_TALK_PARTNER_IMAP_HOST", "").strip(),
            "port": port,
            "username": os.environ.get("MIRROR_TALK_PARTNER_IMAP_USERNAME", "").strip(),
            "password": os.environ.get("MIRROR_TALK_PARTNER_IMAP_PASSWORD", ""),
            "mailbox": os.environ.get("MIRROR_TALK_PARTNER_IMAP_MAILBOX", "INBOX").strip() or "INBOX",
            "interval_seconds": max(120, interval),
        }

    def sync_partner_replies_from_imap(self, *, actor: str = "partner-reply-sync", limit: int = 50) -> Dict[str, Any]:
        """Poll a mailbox for unread partner replies without marking unrelated mail as read."""
        import email
        import imaplib
        from email.header import decode_header, make_header
        from email.utils import parsedate_to_datetime

        config = self.partner_reply_imap_config()
        if not config["host"] or not config["username"] or not config["password"]:
            raise PartnerIntelligenceError(
                "Reply sync is not configured. Set MIRROR_TALK_PARTNER_IMAP_HOST, _USERNAME, and _PASSWORD."
            )
        summary: Dict[str, Any] = {
            "fetched": 0, "matched": 0, "replied": 0, "auto_replies": 0,
            "duplicates": 0, "errors": [], "checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        }
        try:
            imap = imaplib.IMAP4_SSL(config["host"], config["port"], timeout=20)
        except Exception as exc:
            raise PartnerIntelligenceError(f"Could not connect to the reply mailbox: {exc}") from exc
        try:
            imap.login(config["username"], config["password"])
            status, _ = imap.select(config["mailbox"], readonly=False)
            if status != "OK":
                raise PartnerIntelligenceError("Could not open the reply mailbox folder.")
            since = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%d-%b-%Y")
            status, data = imap.uid("search", None, "UNSEEN", "SINCE", since)
            if status != "OK":
                raise PartnerIntelligenceError("Could not search the reply mailbox.")
            uids = [item for item in (data[0] or b"").split() if item][-max(1, min(200, int(limit))):]
            for uid in uids:
                status, message_data = imap.uid(
                    "fetch", uid,
                    "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID AUTO-SUBMITTED X-AUTOREPLY PRECEDENCE X-PRECEDENCE DATE)])",
                )
                if status != "OK" or not message_data:
                    continue
                raw = next((part[1] for part in message_data if isinstance(part, tuple)), b"")
                if not raw:
                    continue
                message = email.message_from_bytes(raw)

                def decoded_header(name: str) -> str:
                    value = message.get(name, "")
                    if not value:
                        return ""
                    try:
                        return str(make_header(decode_header(value)))
                    except Exception:
                        return str(value)

                received = ""
                if message.get("Date"):
                    try:
                        received = parsedate_to_datetime(message.get("Date")).astimezone(timezone.utc).isoformat()
                    except Exception:
                        received = ""
                payload = {
                    "from": decoded_header("From"),
                    "subject": decoded_header("Subject"),
                    "message_id": decoded_header("Message-ID"),
                    "received_at": received,
                    "headers": {
                        name: message.get(name, "")
                        for name in ("Auto-Submitted", "X-Autoreply", "Precedence", "X-Precedence")
                        if message.get(name)
                    },
                }
                summary["fetched"] += 1
                try:
                    result = self.process_inbound_message(payload, actor=actor)
                except Exception as exc:
                    summary["errors"].append(str(exc)[:200])
                    continue
                if not result.get("matched"):
                    continue
                if result.get("duplicate"):
                    summary["duplicates"] += 1
                elif result.get("kind") == "reply":
                    summary["matched"] += 1
                    summary["replied"] += 1
                else:
                    summary["matched"] += 1
                    summary["auto_replies"] += 1
        finally:
            try:
                imap.logout()
            except Exception:
                pass
        return summary

    def record_quality_review(self, draft_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        """Capture human review quality scores (1-5) for a pitch draft."""
        draft_id = int(draft_id or 0)
        if draft_id <= 0:
            raise PartnerIntelligenceError("Pitch draft not found.")
        scores: Dict[str, int] = {}
        for field in ("evidence_accuracy", "personalization", "clarity", "compliance"):
            raw = payload.get(field)
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise PartnerIntelligenceError("Quality review scores must be whole numbers from 1 to 5.")
            if not 1 <= value <= 5:
                raise PartnerIntelligenceError("Quality review scores must be whole numbers from 1 to 5.")
            scores[field] = value
        overall_raw = payload.get("overall")
        if overall_raw in (None, ""):
            scores["overall"] = int(round(sum(scores.values()) / 4))
        else:
            try:
                overall = int(overall_raw)
            except (TypeError, ValueError):
                raise PartnerIntelligenceError("Overall quality score must be a whole number from 1 to 5.")
            if not 1 <= overall <= 5:
                raise PartnerIntelligenceError("Overall quality score must be a whole number from 1 to 5.")
            scores["overall"] = overall
        notes = _text(payload.get("notes"))
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute("SELECT * FROM partner_pitch_drafts WHERE id = ?", (draft_id,)).fetchone()
            if not draft:
                raise PartnerIntelligenceError("Pitch draft not found.")
            prospect_id = int(draft["prospect_id"])
            cursor = conn.execute(
                """INSERT INTO partner_quality_reviews
                   (prospect_id, pitch_draft_id, reviewer, evidence_accuracy, personalization, clarity,
                    compliance, overall, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    prospect_id, draft_id, actor, scores["evidence_accuracy"], scores["personalization"],
                    scores["clarity"], scores["compliance"], scores["overall"], notes,
                ),
            )
            self.database._append_audit_event_conn(
                conn, entity_type="partner_pitch", entity_id=draft_id,
                event_type="quality_reviewed", actor=actor, source="partner_intelligence",
                before=None, after={"review_id": int(cursor.lastrowid), **scores, "notes": notes[:300]},
            )
            conn.commit()
        return self.get_prospect(prospect_id) or {}

    def quality_summary(self) -> Dict[str, Any]:
        """Aggregate human review quality by pitch template and angle."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = [dict(row) for row in conn.execute(
                """SELECT COALESCE(d.template_id, 'unknown') AS template_id,
                          COALESCE(d.angle_title, 'General') AS angle_title,
                          COUNT(*) AS review_count,
                          ROUND(AVG(r.evidence_accuracy), 2) AS evidence_accuracy,
                          ROUND(AVG(r.personalization), 2) AS personalization,
                          ROUND(AVG(r.clarity), 2) AS clarity,
                          ROUND(AVG(r.compliance), 2) AS compliance,
                          ROUND(AVG(r.overall), 2) AS overall,
                          MAX(r.created_at) AS latest_review_at
                   FROM partner_quality_reviews r
                   LEFT JOIN partner_pitch_drafts d ON d.id = r.pitch_draft_id
                   GROUP BY d.template_id, d.angle_title
                   ORDER BY review_count DESC, overall DESC"""
            ).fetchall()]
            total = int(conn.execute("SELECT COUNT(*) FROM partner_quality_reviews").fetchone()[0])
        return {"total_reviews": total, "by_template_angle": rows}

    def outcome_summary(self) -> Dict[str, Any]:
        """Return aggregate outreach outcomes without exposing prospect details."""
        with self.database._connect() as conn:
            counts = {
                _text(row[0]): int(row[1])
                for row in conn.execute(
                    "SELECT outcome, COUNT(*) FROM partner_outreach_outcomes GROUP BY outcome ORDER BY outcome"
                ).fetchall()
            }
            touched = int(conn.execute(
                "SELECT COUNT(DISTINCT COALESCE(pitch_draft_id, prospect_id)) FROM partner_outreach_outcomes"
            ).fetchone()[0] or 0)
        rates = {
            outcome: round(count * 100.0 / touched, 1) if touched else None
            for outcome, count in counts.items()
        }
        return {
            "counts": counts,
            "total": sum(counts.values()),
            "distinct_outreach_threads": touched,
            "rates_pct": rates,
            "by_template_angle": self.pitch_performance(),
        }

    def remove_unreviewed_discovery_prospects(
        self, prospect_ids: List[Any], *, actor: str, reason: str = ""
    ) -> Dict[str, Any]:
        """Remove discovery-only research records with no drafts, outcomes, or recipient research."""
        removed_ids: List[int] = []
        skipped: List[Dict[str, Any]] = []
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            for prospect_id in sorted({int(value) for value in (prospect_ids or []) if str(value).isdigit()})[:50]:
                prospect = conn.execute(
                    "SELECT * FROM partner_prospects WHERE id = ?", (prospect_id,)
                ).fetchone()
                if not prospect:
                    skipped.append({"id": prospect_id, "reason": "not_found"})
                    continue
                providers = {
                    _text(row[0]).lower()
                    for row in conn.execute(
                        "SELECT DISTINCT COALESCE(provider, '') FROM partner_evidence WHERE prospect_id = ?",
                        (prospect_id,),
                    ).fetchall()
                }
                discovery_item = conn.execute(
                    "SELECT 1 FROM partner_discovery_items WHERE prospect_id = ? AND status = 'imported' LIMIT 1",
                    (prospect_id,),
                ).fetchone()
                protected = any(
                    conn.execute(sql, (prospect_id,)).fetchone()
                    for sql in (
                        "SELECT 1 FROM partner_pitch_drafts WHERE prospect_id = ? LIMIT 1",
                        "SELECT 1 FROM partner_outreach_outcomes WHERE prospect_id = ? LIMIT 1",
                        "SELECT 1 FROM partner_contact_research WHERE prospect_id = ? LIMIT 1",
                        "SELECT 1 FROM partner_inbound_messages WHERE prospect_id = ? LIMIT 1",
                    )
                )
                if protected or not discovery_item or not providers or not providers <= {"discovery_feed"}:
                    skipped.append({"id": prospect_id, "reason": "not_unreviewed_discovery_record"})
                    continue
                conn.execute(
                    "UPDATE partner_discovery_items SET status = 'removed', prospect_id = NULL WHERE prospect_id = ?",
                    (prospect_id,),
                )
                conn.execute("DELETE FROM partner_prospects WHERE id = ?", (prospect_id,))
                self.database._append_audit_event_conn(
                    conn, entity_type="partner_prospect", entity_id=prospect_id,
                    event_type="prospect_removed", actor=actor, source="partner_intelligence",
                    before=dict(prospect), after={"reason": _text(reason)[:240]},
                )
                removed_ids.append(prospect_id)
            conn.commit()
        return {"removed_ids": removed_ids, "removed": len(removed_ids), "skipped": skipped}

    def refresh_discovery_queries(self, *, actor: str = "partner-discovery") -> Dict[str, Any]:
        """Ensure fresh current-year and lookalike discovery queries exist; never duplicates."""
        candidates = list(default_discovery_queries())
        flagship_queries = flagship_calibre_queries()
        candidates.extend(flagship_queries)
        try:
            brief = self.lookalike_brief()
            segments = list(brief.get("segments") or []) + list(brief.get("stretch_segments") or [])
            for segment in segments:
                partner_type = _text(segment.get("partner_type")).lower()
                if partner_type not in STRETCH_PARTNER_TYPES:
                    continue
                for query in segment.get("search_queries") or []:
                    candidates.append({
                        "query_text": _text(query),
                        "partner_type": partner_type,
                        "source": "lookalike_query",
                        "region": "global",
                        "edition": "US:en",
                    })
        except Exception:
            pass
        try:
            candidates.extend(regional_lookalike_queries())
        except Exception:
            pass
        inserted = 0
        deactivated = 0
        seen: set[str] = set()
        current_regional = {
            _text(item.get("query_text")).casefold()
            for item in candidates
            if normalize_region(item.get("region")) not in {"", "global"}
        }
        current_flagship = {
            _text(item.get("query_text")).casefold() for item in flagship_queries
        }
        with self.database._connect() as conn:
            for item in candidates:
                query_text = _text(item.get("query_text"))
                key = query_text.casefold()
                if not query_text or key in seen:
                    continue
                seen.add(key)
                region = normalize_region(item.get("region")) or "global"
                edition = _text(item.get("edition")) or "US:en"
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO partner_discovery_queries
                       (query_text, partner_type, source, region, edition, active)
                       VALUES (?, ?, ?, ?, ?, 1)""",
                    (
                        query_text, item.get("partner_type") or "public_figure",
                        item.get("source") or "news_rss", region, edition,
                    ),
                )
                inserted += int(bool(cursor.rowcount))
            if current_regional:
                stale_rows = conn.execute(
                    """SELECT id, query_text FROM partner_discovery_queries
                       WHERE active = 1 AND source IN ('regional_news_rss', 'regional_lookalike_query')"""
                ).fetchall()
                for row in stale_rows:
                    if _text(row[1]).casefold() not in current_regional:
                        conn.execute(
                            "UPDATE partner_discovery_queries SET active = 0, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                            (int(row[0]),),
                        )
                        deactivated += 1
            if current_flagship:
                stale_flagship = conn.execute(
                    """SELECT id, query_text FROM partner_discovery_queries
                       WHERE active = 1 AND source = 'flagship_calibre_query'"""
                ).fetchall()
                for row in stale_flagship:
                    if _text(row[1]).casefold() not in current_flagship:
                        conn.execute(
                            "UPDATE partner_discovery_queries SET active = 0, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                            (int(row[0]),),
                        )
                        deactivated += 1
            active = int(conn.execute(
                "SELECT COUNT(*) FROM partner_discovery_queries WHERE active = 1"
            ).fetchone()[0])
            conn.commit()
        if inserted or deactivated:
            self.database.append_audit_event(
                entity_type="partner_discovery", entity_id=0, event_type="queries_refreshed",
                actor=actor, source="partner_intelligence",
                after={"inserted": inserted, "deactivated": deactivated, "active_queries": active},
            )
        return {"inserted": inserted, "deactivated": deactivated, "active_queries": active}

    def discovery_status(self) -> Dict[str, Any]:
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            queries = [dict(row) for row in conn.execute(
                """SELECT id, query_text, partner_type, source, region, edition, active, last_run_at,
                          last_result_count
                   FROM partner_discovery_queries ORDER BY active DESC, COALESCE(last_run_at, '') ASC, id ASC LIMIT 80"""
            ).fetchall()]
            runs = [dict(row) for row in conn.execute(
                """SELECT id, provider, query_text, status, fetched_count, imported_count, skipped_count,
                          error_code, started_at, completed_at
                   FROM partner_discovery_runs ORDER BY id DESC LIMIT 15"""
            ).fetchall()]
            item_counts = {
                _text(row[0]): int(row[1])
                for row in conn.execute(
                    "SELECT status, COUNT(*) FROM partner_discovery_items GROUP BY status"
                ).fetchall()
            }
        return {"queries": queries, "recent_runs": runs, "item_counts": item_counts}

    @staticmethod
    def _balanced_discovery_queries(
        rows: List[Dict[str, Any]], max_queries: int
    ) -> List[Dict[str, Any]]:
        """Rotate regions fairly: least-recently-serviced regions first, then oldest query."""
        region_rows: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            region = _text(row.get("region")) or "global"
            region_rows.setdefault(region, []).append(row)

        def query_key(row: Dict[str, Any]) -> tuple[int, str, int]:
            flagship_waiting = (
                _text(row.get("source")) == "flagship_calibre_query"
                and not _text(row.get("last_run_at"))
            )
            return (0 if flagship_waiting else 1, str(row.get("last_run_at") or ""), int(row.get("id") or 0))

        def region_last_run(region: str) -> str:
            return max(str(row.get("last_run_at") or "") for row in region_rows[region])

        ordered_regions = sorted(
            region_rows,
            key=lambda region: (
                region_last_run(region),
                min(int(row.get("id") or 0) for row in region_rows[region]),
            ),
        )
        picked: List[Dict[str, Any]] = []
        for region in ordered_regions:
            if len(picked) >= max_queries:
                break
            picked.append(sorted(region_rows[region], key=query_key)[0])
        return picked

    def run_discovery_cycle(
        self,
        *,
        actor: str,
        max_queries: int = 2,
        max_imports: int = 5,
        max_age_days: int = 90,
        query_text: str = "",
        fetcher: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
        refresh_queries: bool = True,
    ) -> Dict[str, Any]:
        """Bounded, review-first high-profile discovery from approved public feeds."""
        summary: Dict[str, Any] = {
            "queries_run": 0,
            "fetched": 0,
            "imported": 0,
            "skipped": 0,
            "skipped_reasons": {},
            "errors": [],
            "imports": [],
        }
        refresh = self.refresh_discovery_queries(actor=actor) if refresh_queries else {"inserted": 0, "active_queries": 0}
        summary["queries_added"] = int(refresh.get("inserted") or 0)
        max_queries = max(1, min(12, int(max_queries or 2)))
        max_imports = max(1, min(20, int(max_imports or 5)))
        max_age_days = max(7, min(365, int(max_age_days or 90)))
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            if _text(query_text):
                rows = [dict(row) for row in conn.execute(
                    "SELECT * FROM partner_discovery_queries WHERE query_text = ? LIMIT 1", (_text(query_text),)
                ).fetchall()]
                if not rows:
                    rows = [{
                        "id": None, "query_text": _text(query_text), "partner_type": "public_figure",
                        "region": "global", "edition": "US:en",
                    }]
            else:
                all_rows = [dict(row) for row in conn.execute(
                    """SELECT * FROM partner_discovery_queries
                       WHERE active = 1 ORDER BY COALESCE(last_run_at, '') ASC, id ASC"""
                ).fetchall()]
                rows = self._balanced_discovery_queries(all_rows, max_queries)
        fetch = fetcher or fetch_discovery_feed
        existing_prospects = self.list_prospects()
        existing_token_sets = [
            (
                _text(item.get("organisation_name")),
                {
                    token for token in re.sub(r"[^a-z0-9 ]+", " ", _text(item.get("organisation_name")).casefold()).split()
                    if len(token) >= 2 and token not in {
                        "the", "and", "for", "with", "group", "inc", "llc", "ltd", "publishing",
                        "press", "media", "magazine", "company", "podcast", "productions", "limited",
                    }
                },
            )
            for item in existing_prospects
        ]

        for query_row in rows:
            query_value = _text(query_row.get("query_text"))
            partner_type_hint = _text(query_row.get("partner_type")) or "public_figure"
            started = datetime.now(timezone.utc)
            fetched_items: List[Dict[str, Any]] = []
            error_code = ""
            try:
                query_region = _text(query_row.get("region")) or "global"
                query_edition = _text(query_row.get("edition"))
                fetched_items = fetch(discovery_feed_url(
                    query_value, region=query_region, edition=query_edition
                ))
                if not isinstance(fetched_items, list):
                    raise PartnerDiscoveryError("Feed fetch returned an invalid payload.")
            except Exception:
                error_code = "fetch_failed"
                self._record_discovery_run(
                    query_value=query_value, status="failed", fetched_count=0, imported_count=0,
                    skipped_count=0, error_code=error_code, started=started,
                )
                summary["errors"].append({"query": query_value[:120], "error": error_code})
                if query_row.get("id"):
                    with self.database._connect() as conn:
                        conn.execute(
                            "UPDATE partner_discovery_queries SET last_run_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                            (int(query_row["id"]),),
                        )
                        conn.commit()
                continue
            summary["queries_run"] += 1
            fetched_count = len(fetched_items)
            summary["fetched"] += fetched_count
            imported_here = 0
            skipped_here = 0
            for item in fetched_items[:60]:
                if summary["imported"] >= max_imports:
                    skipped_here += 1
                    summary["skipped_reasons"]["max_imports"] = summary["skipped_reasons"].get("max_imports", 0) + 1
                    continue
                candidate, reason = classify_discovery_item(
                    item, partner_type_hint=partner_type_hint, max_age_days=max_age_days
                )
                if not candidate:
                    skipped_here += 1
                    summary["skipped_reasons"][reason] = summary["skipped_reasons"].get(reason, 0) + 1
                    continue
                fingerprint = hashlib.sha256(candidate["fingerprint_source"].encode("utf-8")).hexdigest()
                with self.database._connect() as conn:
                    already_seen = conn.execute(
                        "SELECT 1 FROM partner_discovery_items WHERE fingerprint = ?", (fingerprint,)
                    ).fetchone()
                if already_seen:
                    skipped_here += 1
                    summary["skipped_reasons"]["duplicate"] = summary["skipped_reasons"].get("duplicate", 0) + 1
                    continue
                candidate_tokens = {
                    token for token in re.sub(r"[^a-z0-9 ]+", " ", candidate["candidate_name"].casefold()).split()
                    if len(token) >= 2
                }
                duplicate_name = bool(candidate_tokens) and any(
                    candidate_tokens <= tokens for _, tokens in existing_token_sets
                )
                if duplicate_name:
                    with self.database._connect() as conn:
                        conn.execute(
                            """INSERT OR IGNORE INTO partner_discovery_items
                               (fingerprint, source_url, source_title, publisher, published_at,
                                candidate_name, partner_type, prospect_id, status)
                               VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'duplicate_existing')""",
                            (
                                fingerprint, candidate["source_url"], candidate["source_title"],
                                candidate["publisher"], candidate["published_at"], candidate["candidate_name"],
                                candidate["partner_type"],
                            ),
                        )
                        conn.commit()
                    skipped_here += 1
                    summary["skipped_reasons"]["duplicate_existing"] = summary["skipped_reasons"].get("duplicate_existing", 0) + 1
                    continue
                prospect_id = None
                try:
                    import_region = infer_discovery_region(
                        normalize_region(query_row.get("region")),
                        candidate.get("publisher") or "",
                        candidate.get("source_url") or "",
                    )
                    region_label = REGION_LABELS.get(import_region, "")
                    region_note = f" Region: {region_label}." if import_region and import_region != "global" else ""
                    prospect = self.create_prospect(
                        {
                            "organisation_name": candidate["candidate_name"],
                            "partner_type": candidate["partner_type"],
                            "region": import_region,
                            "research_summary": (
                                f"Auto-discovered public signal from {candidate['publisher'] or 'an approved public feed'}: "
                                f"{candidate['source_title']}.{region_note} A second independent source, source verification, and "
                                "named-recipient research are required before recommendation."
                            ),
                        },
                        actor=actor,
                    )
                    prospect_id = int(prospect["id"])
                    self.add_evidence(
                        prospect_id,
                        {
                            "source_url": candidate["source_url"],
                            "source_title": candidate["source_title"],
                            "published_at": candidate["published_at"],
                            "fact_text": candidate["fact_text"],
                            "provider": "discovery_feed",
                            "evidence_type": "discovery_signal",
                            "confidence": "medium",
                            "verification_status": "verified",
                            "verification_note": "Auto-discovered from an approved public feed; verify before outreach.",
                        },
                        actor=actor,
                    )
                    with self.database._connect() as conn:
                        conn.execute(
                            """INSERT OR IGNORE INTO partner_discovery_items
                               (fingerprint, source_url, source_title, publisher, published_at,
                                candidate_name, partner_type, prospect_id, status)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'imported')""",
                            (
                                fingerprint, candidate["source_url"], candidate["source_title"],
                                candidate["publisher"], candidate["published_at"], candidate["candidate_name"],
                                candidate["partner_type"], prospect_id,
                            ),
                        )
                        conn.commit()
                    existing_token_sets.append((candidate["candidate_name"], candidate_tokens))
                    imported_here += 1
                    summary["imported"] += 1
                    summary["imports"].append({
                        "prospect_id": prospect_id,
                        "name": candidate["candidate_name"],
                        "partner_type": candidate["partner_type"],
                        "publisher": candidate["publisher"],
                        "query": query_value,
                        "region": import_region,
                    })
                except Exception:
                    skipped_here += 1
                    summary["skipped_reasons"]["import_failed"] = summary["skipped_reasons"].get("import_failed", 0) + 1
                    summary["errors"].append({"query": query_value[:120], "error": "import_failed"})
                    if prospect_id:
                        with self.database._connect() as conn:
                            conn.execute(
                                "UPDATE partner_discovery_items SET status = 'failed' WHERE fingerprint = ?",
                                (fingerprint,),
                            )
                            conn.commit()
            if skipped_here:
                summary["skipped"] += skipped_here
            status = "completed" if not error_code else "partial"
            self._record_discovery_run(
                query_value=query_value, status=status, fetched_count=fetched_count,
                imported_count=imported_here, skipped_count=skipped_here, error_code=error_code,
                started=started,
            )
            if query_row.get("id"):
                with self.database._connect() as conn:
                    conn.execute(
                        """UPDATE partner_discovery_queries
                           SET last_run_at = CURRENT_TIMESTAMP, last_result_count = ?,
                               updated_at = CURRENT_TIMESTAMP
                           WHERE id = ?""",
                        (imported_here, int(query_row["id"])),
                    )
                    conn.commit()
        return summary

    def _record_discovery_run(
        self,
        *,
        query_value: str,
        status: str,
        fetched_count: int,
        imported_count: int,
        skipped_count: int,
        error_code: str,
        started: datetime,
    ) -> None:
        completed = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with self.database._connect() as conn:
            conn.execute(
                """INSERT INTO partner_discovery_runs
                   (provider, query_text, status, fetched_count, imported_count, skipped_count,
                    error_code, started_at, completed_at)
                   VALUES ('news_rss', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    query_value, status, int(fetched_count), int(imported_count), int(skipped_count),
                    error_code, started.replace(microsecond=0).isoformat().replace("+00:00", "Z"), completed,
                ),
            )
            conn.commit()

    @staticmethod
    def public_base_url() -> str:
        return (os.environ.get("MIRROR_TALK_PUBLIC_URL", "").strip().rstrip("/") or "https://mirrortalkpodcast.com")

    @staticmethod
    def _tracking_secret() -> str:
        for name in (
            "MIRROR_TALK_PARTNER_TRACKING_SECRET",
            "MIRROR_TALK_SOCIAL_TOKEN_KEY",
            "MIRROR_TALK_DASHBOARD_SESSION_SECRET",
        ):
            value = os.environ.get(name, "").strip()
            if value:
                return value
        if os.environ.get("MIRROR_TALK_ENV", "").strip().casefold() == "production":
            raise RuntimeError("MIRROR_TALK_PARTNER_TRACKING_SECRET must be configured in production.")
        return _DEV_TRACKING_SECRET

    def tracking_signature(self, kind: str, draft_id: int, outbox_id: int, target: str = "") -> str:
        message = f"partner|{kind}|{int(draft_id)}|{int(outbox_id)}|{str(target or '')}"
        return hmac.new(
            self._tracking_secret().encode("utf-8"), message.encode("utf-8"), hashlib.sha256
        ).hexdigest()[:40]

    def tracking_url(self, kind: str, draft_id: int, outbox_id: int, target: str = "") -> str:
        params: Dict[str, str] = {"d": str(int(draft_id)), "o": str(int(outbox_id))}
        if kind == "click":
            params["u"] = str(target or "")
        params["s"] = self.tracking_signature(kind, draft_id, outbox_id, target if kind == "click" else "")
        return f"{self.public_base_url()}/api/partner-outreach/track/{kind}?{urlencode(params)}"

    def opt_out_url(self, draft_id: int, outbox_id: int) -> str:
        params = {
            "d": str(int(draft_id)), "o": str(int(outbox_id)),
            "s": self.tracking_signature("optout", draft_id, outbox_id),
        }
        return f"{self.public_base_url()}/api/partner-outreach/opt-out?{urlencode(params)}"

    def outreach_headers(self, outbox_id: int) -> Dict[str, str]:
        """Return RFC 8058 one-click unsubscribe headers for an approved partner email."""
        with self.database._connect() as conn:
            row = conn.execute(
                "SELECT id FROM partner_pitch_drafts WHERE outbox_id = ? ORDER BY id DESC LIMIT 1",
                (int(outbox_id or 0),),
            ).fetchone()
        if not row:
            return {}
        url = self.opt_out_url(int(row[0]), int(outbox_id))
        headers = {
            "List-Unsubscribe": f"<{url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        }
        inbound = self.partner_inbound_config()
        if inbound.get("configured") and inbound.get("reply_to"):
            headers["Reply-To"] = inbound["reply_to"]
        return headers

    def verify_tracking_signature(
        self, kind: str, draft_id: int, outbox_id: int, signature: str, target: str = ""
    ) -> bool:
        if kind not in {"open", "click", "optout"}:
            return False
        expected = self.tracking_signature(
            kind, draft_id, outbox_id, target if kind == "click" else ""
        )
        return bool(signature) and hmac.compare_digest(expected, str(signature))

    @staticmethod
    def _tracking_bot(user_agent: str) -> bool:
        ua = str(user_agent or "").casefold()
        return any(marker in ua for marker in (
            "bot", "spider", "crawler", "headless", "preview", "facebookexternalhit",
            "slackbot", "twitterbot", "linkedinbot",
        ))

    def record_partner_tracking_event(
        self, kind: str, draft_id: int, outbox_id: int, *, target: str = "", user_agent: str = ""
    ) -> Optional[Dict[str, Any]]:
        """Record a partner-email open or link click without storing IP or personal data."""
        if kind not in {"open", "click"}:
            return None
        draft_id, outbox_id = int(draft_id or 0), int(outbox_id or 0)
        if draft_id <= 0 or outbox_id <= 0:
            return None
        target_url = _text(target)
        if kind == "click":
            parsed = urlparse(target_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                return None
            if self._tracking_bot(user_agent):
                return {"recorded": False, "reason": "bot"}
        else:
            target_url = ""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute(
                "SELECT id, prospect_id, outbox_id FROM partner_pitch_drafts WHERE id = ? AND outbox_id = ?",
                (draft_id, outbox_id),
            ).fetchone()
            if not draft:
                return None
            cursor = conn.execute(
                """INSERT INTO partner_outreach_events
                   (prospect_id, pitch_draft_id, outbox_id, event_type, target_url, user_agent)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    int(draft["prospect_id"]), draft_id, outbox_id, kind, target_url[:1000],
                    _text(user_agent)[:300],
                ),
            )
            conn.commit()
            return {"recorded": True, "id": int(cursor.lastrowid), "event_type": kind, "target_url": target_url}

    def outreach_html(self, outbox_id: int, body: str) -> str:
        """Render partner outreach as a clean, human-style HTML email with tracked links and an open pixel."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute(
                """SELECT d.id, d.prospect_id, p.organisation_name
                   FROM partner_pitch_drafts d JOIN partner_prospects p ON p.id = d.prospect_id
                   WHERE d.outbox_id = ? ORDER BY d.id DESC LIMIT 1""",
                (int(outbox_id or 0),),
            ).fetchone()
        if not draft:
            return ""
        return self._render_outreach_html(
            draft_id=int(draft["id"]), outbox_id=int(outbox_id), body=body, tracking=True
        )

    def preview_outreach_html(self, draft_id: int) -> Dict[str, Any]:
        """Return the exact visual email preview without pixel, tracking, or side effects."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            draft = conn.execute(
                """SELECT d.*, p.organisation_name,
                          COALESCE(NULLIF(TRIM(d.recipient_name), ''), p.contact_name) AS contact_name,
                          COALESCE(NULLIF(TRIM(d.recipient_email), ''), p.contact_email) AS contact_email,
                          COALESCE(NULLIF(TRIM(d.recipient_role), ''), '') AS resolved_recipient_role
                   FROM partner_pitch_drafts d JOIN partner_prospects p ON p.id = d.prospect_id
                   WHERE d.id = ?""",
                (int(draft_id or 0),),
            ).fetchone()
        if not draft:
            raise PartnerIntelligenceError("Pitch draft not found.")
        body = _text(draft["body"])
        return {
            "draft_id": int(draft["id"]),
            "prospect_id": int(draft["prospect_id"]),
            "organisation_name": _text(draft["organisation_name"]),
            "contact_name": _text(draft["contact_name"]),
            "contact_email": _text(draft["contact_email"]),
            "recipient_name": _text(draft["contact_name"]),
            "recipient_email": _text(draft["contact_email"]),
            "recipient_role": _text(draft["resolved_recipient_role"]),
            "subject": _text(draft["subject"]),
            "body": body,
            "html": self._render_outreach_html(
                draft_id=int(draft["id"]),
                outbox_id=int(draft["outbox_id"] or 0),
                body=body,
                tracking=False,
            ),
            "status": _text(draft["status"]),
            "outbox_id": int(draft["outbox_id"] or 0),
            "follow_up_of_draft_id": draft["follow_up_of_draft_id"],
        }

    def _render_outreach_html(self, *, draft_id: int, outbox_id: int, body: str, tracking: bool) -> str:
        base = self.public_base_url().rstrip("/")
        link_pattern = re.compile(r"https?://[^\s<>\"']+")

        def link_label(href: str, line: str) -> str:
            if href.rstrip("/").casefold() == base.casefold():
                return "Mirror Talk"
            if "/listen/" in href:
                title_match = re.search(r"[“\"]([^”\"]{2,90})[”\"]", line)
                if title_match:
                    return f"listen to “{title_match.group(1).strip()}”"
                return "listen to a related conversation"
            return "this link"

        def render_link_anchor(href: str, label: str) -> str:
            target = (
                self.tracking_url("click", draft_id, outbox_id, target=href)
                if tracking else href
            )
            return f'<a href="{html_escape(target, quote=True)}">{html_escape(label)}</a>'

        def render_line(line: str) -> str:
            stripped = line.strip()
            # Our closing link lines are already descriptive ("Label — URL"); show only the label as the hyperlink.
            full_line = re.match(r"^(.*?)\s+—\s+(https?://\S+)$", stripped)
            if full_line and full_line.group(1).strip():
                href = full_line.group(2).rstrip(".,;:!?)]}")
                trailing = full_line.group(2)[len(href):]
                return render_link_anchor(href, full_line.group(1).strip()) + html_escape(trailing)
            pieces: List[str] = []
            cursor = 0
            for match in link_pattern.finditer(line):
                raw = match.group(0)
                href = raw.rstrip(".,;:!?)]}")
                trailing = raw[len(href):]
                pieces.append(html_escape(line[cursor:match.start()]))
                pieces.append(render_link_anchor(href, link_label(href, line)))
                pieces.append(html_escape(trailing))
                cursor = match.end()
            pieces.append(html_escape(line[cursor:]))
            return "".join(pieces)

        paragraphs = [
            block for block in str(body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n\n")
            if block.strip()
        ]
        rendered_paragraphs = [
            '<p style="margin:0 0 14px;">'
            + "<br>".join(render_line(line) for line in paragraph.split("\n"))
            + "</p>"
            for paragraph in paragraphs
        ]
        pixel = (
            f'<img src="{html_escape(self.tracking_url("open", draft_id, outbox_id), quote=True)}" '
            'width="1" height="1" alt="" style="display:block;width:1px;height:1px;border:0;" />'
        ) if tracking and outbox_id > 0 else ""
        # Deliberately minimal, unstyled message HTML: no forced background, text color, font,
        # card, or footer, so the email client's own compose typography and light/dark theme apply
        # just as they would to a normally typed message.
        return (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="color-scheme" content="light dark">'
            '<meta name="supported-color-schemes" content="light dark">'
            '</head><body><div style="padding:16px 10px 20px;">'
            + "".join(rendered_paragraphs)
            + pixel
            + "</div></body></html>"
        )

    def _pitch_link_keywords(self, prospect: Dict[str, Any], *, context_text: str = "") -> List[str]:
        parts = [
            _text(prospect.get("organisation_name")),
            _text(prospect.get("research_summary")),
            _text(context_text),
        ]
        parts.extend(_text(item.get("fact_text")) for item in _fit_evidence(prospect.get("evidence") or []))
        parts.extend(_text(item.get("fact_text")) for item in (prospect.get("contact_research") or []))
        text = " ".join(parts).casefold()
        stop = {
            "that", "this", "with", "from", "have", "will", "your", "their", "about", "into",
            "they", "them", "were", "been", "also", "more", "than", "when", "what", "which",
            "would", "could", "should", "through", "after", "before", "over", "under", "between",
            "where", "there", "these", "those", "being", "such", "some", "other", "many", "most",
            "much", "very", "just", "like", "only", "even", "still", "well", "make", "made",
            "take", "taken", "takes", "work", "works", "working", "across", "including", "within",
            "without", "among", "along", "because", "while", "during", "since", "until", "against",
            "again", "further", "then", "once", "here", "does", "did", "doing", "done", "having",
            "current", "new", "announced", "published", "author", "book", "books",
            "mirror", "talk", "soulful", "conversation", "conversations", "podcast", "episode",
            "episodes", "listeners", "audience", "guest", "show", "interview", "discussion",
            "partner", "partnership", "partners", "programme", "program", "project", "initiative",
            "organization", "organisation", "company", "people", "person", "someone", "anyone",
            "mental", "health", "wellbeing", "well-being", "wellness", "care", "support",
            "community", "communities", "help", "hope", "life", "lives", "living", "faith",
            "love", "caregiver", "caregivers", "therapy", "therapist", "therapists", "counsel",
            "counselling", "counseling", "services", "service", "resources", "resource",
            "please", "email", "write", "warm", "regards", "hello", "thank", "thanks",
            "tobi", "outline", "proposed", "useful", "short", "time", "times", "today",
            "week", "weeks", "month", "months", "year", "years", "first", "last", "many",
            "discuss", "explore", "conversation", "understand", "understanding", "approach",
            "practical", "clear", "thoughtful", "important", "meaningful", "genuine", "natural",
            "possible", "potential", "share", "sharing", "learn", "learning", "experience",
        }
        words = re.findall(r"[a-zà-ÿ][a-zà-ÿ0-9'-]{3,}", text)
        seen: List[str] = []
        for word in words:
            if word in stop or word in seen:
                continue
            seen.append(word)
            if len(seen) >= 140:
                break
        return seen

    @staticmethod
    def _short_episode_title(title: str, limit: int = 140) -> str:
        text = re.sub(r"\s+", " ", _text(title)).strip()
        if len(text) <= limit:
            return text
        without_guest = re.sub(r"\s*\((?:with|featuring)\s+[^)]*\)\s*$", "", text, flags=re.I).strip()
        if without_guest and len(without_guest) <= limit:
            return without_guest
        source = without_guest or text
        cut = source[:max(1, limit - 1)]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        return cut.rstrip(" ,.;:-—") + "…"

    def _relevant_episode_links(
        self, prospect: Dict[str, Any], *, context_text: str = "", limit: int = 2
    ) -> List[tuple[str, str]]:
        try:
            episodes = self.database.list_episodes()
        except Exception:
            return []
        if not episodes:
            return []
        base = self.public_base_url()
        today = datetime.now(timezone.utc).date().isoformat()
        candidates: List[Dict[str, Any]] = []
        for episode in episodes:
            try:
                episode_id = int(episode.get("id") or 0)
            except (TypeError, ValueError):
                episode_id = 0
            if episode_id <= 0:
                continue
            title = _text(
                episode.get("published_title") or episode.get("working_title")
                or episode.get("episode_title") or episode.get("title")
            )
            if not title:
                continue
            release_date = _text(episode.get("release_date"))[:10]
            if release_date and release_date > today:
                continue
            if _text(episode.get("release_status")).lower() in {"cancelled", "archived"}:
                continue
            title_text = title.casefold()
            guest_text = _text(episode.get("guest_name")).casefold()
            body_text = " ".join([
                _text(episode.get("published_description") or episode.get("description")),
                _text(episode.get("topic")),
                _text(episode.get("category")),
                _text(episode.get("transcript_excerpt") or episode.get("transcript_text") or "")[:4000],
            ]).casefold()
            candidates.append({
                "id": episode_id,
                "title": title,
                "release_date": release_date,
                "title_text": title_text,
                "guest_text": guest_text,
                "body_text": body_text,
                "all_text": f"{title_text} {guest_text} {body_text}",
            })
        if not candidates:
            return []
        keywords = self._pitch_link_keywords(prospect, context_text=context_text)
        # Prefer distinctive terms. Words that appear across most episodes (for example
        # "mental", "faith" or "family") do not identify a useful companion episode.
        document_count = len(candidates)
        frequencies = {
            keyword: sum(1 for episode in candidates if keyword in episode["all_text"])
            for keyword in keywords
        }
        max_frequency = max(3, int(document_count * 0.25))
        distinctive = [keyword for keyword in keywords if 0 < frequencies.get(keyword, 0) <= max_frequency]
        if not distinctive:
            distinctive = sorted(
                (keyword for keyword in keywords if frequencies.get(keyword, 0) > 0),
                key=lambda keyword: frequencies[keyword],
            )[:13]
        context = str(context_text or "")
        explicit_names = []
        for match in re.finditer(
            r"(?:conversation|episode|podcast|interview|talk(?:ed)?)\s+(?:with|featuring)\s+"
            r"((?:Dr\.?|Pastor|Rev\.?|Professor)?\s*[A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){1,3})",
            context,
        ):
            name = match.group(1).strip(" .,")
            if name and name.casefold() not in explicit_names:
                explicit_names.append(name.casefold())
        for match in re.finditer(r"\b([A-Z][a-z]{2,}\s+[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})?)\b", context):
            phrase = match.group(1).casefold()
            if phrase not in explicit_names and not phrase.startswith(("our ", "the ", "this ")):
                explicit_names.append(phrase)
        scored = []
        for episode in candidates:
            keyword_score = 0
            for keyword in distinctive:
                if keyword in episode["guest_text"] or keyword in episode["title_text"]:
                    keyword_score += 3
                elif keyword in episode["body_text"]:
                    keyword_score += 1
            name_matches = sum(1 for name in explicit_names if name and name in episode["all_text"])
            score = name_matches * 100 + keyword_score
            scored.append((score, name_matches, episode["release_date"], episode["id"], episode["title"]))
        scored.sort(key=lambda row: (row[0], row[1], row[2], row[3]), reverse=True)
        selected = [row for row in scored if row[0] > 0][:limit]
        if not selected:
            selected = scored[:limit]
        links: List[tuple[str, str]] = []
        seen_titles: set[str] = set()
        for _, _, _, episode_id, title in selected:
            key = title.casefold()
            if key in seen_titles:
                continue
            seen_titles.add(key)
            links.append((self._short_episode_title(title), f"{base}/listen/{episode_id}"))
        return links

    def _pitch_links_block(self, prospect: Dict[str, Any], *, context_text: str = "") -> str:
        base = self.public_base_url()
        episodes = self._relevant_episode_links(prospect, context_text=context_text)
        lines = ["You can get a feel for the show here:", f"Mirror Talk — {base}"]
        for title, url in episodes:
            lines.append(f"Listen to “{title}” — {url}")
        return "\n".join(lines)

    @staticmethod
    def _strip_outline_offers(body: str) -> str:
        """Remove 'send an outline/one-pager/deck' offers from partner emails."""
        text = str(body or "").replace("\r\n", "\n").replace("\r", "\n")
        offer_terms = re.compile(r"(?i)\b(outline|one[- ]pager|one[- ]page|deck|brochure)\b")
        more_info = re.compile(r"(?i)\b(send|share|provide|email)\b[^.\n]{0,50}\b(more details|more information)\b")
        paragraphs = text.split("\n\n")
        cleaned_paragraphs: List[str] = []
        for paragraph in paragraphs:
            sentences = re.split(r"(?<=[.!?])\s+", paragraph.strip())
            kept: List[str] = []
            for sentence in sentences:
                if offer_terms.search(sentence) or more_info.search(sentence):
                    continue
                kept.append(sentence)
            cleaned = " ".join(kept).strip()
            if cleaned:
                cleaned_paragraphs.append(cleaned)
        return re.sub(r"\n{3,}", "\n\n", "\n\n".join(cleaned_paragraphs)).strip()

    @staticmethod
    def _normalize_pitch_signoff(body: str) -> str:
        text = str(body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        matches = list(re.finditer(
            r"(?im)^(Warmly|Warm regards|Best regards|Kind regards|Best|Sincerely|Regards|All the best|Thank you|Thanks|Cheers),?\s*$",
            text,
        ))
        signature = "Warm regards,\nTobi\nMirror Talk: Soulful Conversations"
        if matches:
            before = text[:matches[-1].start()].rstrip()
            return f"{before}\n\n{signature}" if before else signature
        return f"{text}\n\n{signature}" if text else signature

    @staticmethod
    def _insert_before_signoff(body: str, block: str) -> str:
        if not block:
            return body.strip()
        match = None
        for candidate in re.finditer(
            r"(?im)^(Warmly|Warm regards|Best regards|Kind regards|Best|Sincerely|Regards|All the best|Thank you),?\s*$",
            body,
        ):
            match = candidate
        if match:
            before = body[:match.start()].rstrip()
            after = body[match.start():].lstrip("\n")
            return f"{before}\n\n{block}\n\n{after}".strip()
        return f"{body.rstrip()}\n\n{block}".strip()

    def _finalize_pitch_body(self, body: str, prospect: Optional[Dict[str, Any]]) -> str:
        clean = self._strip_outline_offers(body)
        # Remove any previously generated link paragraph so repeated polishing is idempotent.
        paragraphs = []
        for paragraph in clean.split("\n\n"):
            lowered = paragraph.casefold()
            if (
                "useful links:" in lowered
                or "you can find mirror talk at" in lowered
                or "get a feel for the show" in lowered
            ):
                continue
            if paragraph.strip():
                paragraphs.append(paragraph.strip())
        clean = "\n\n".join(paragraphs).strip()
        clean = self._normalize_pitch_signoff(clean)
        if prospect:
            clean = self._insert_before_signoff(
                clean, self._pitch_links_block(prospect, context_text=clean[:4000])
            )
        return re.sub(r"\n{3,}", "\n\n", clean).strip()

    def polish_existing_drafts(self, *, actor: str, dry_run: bool = False) -> Dict[str, Any]:
        """Clean outline offers and add verified useful links to existing unapproved drafts."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = [dict(row) for row in conn.execute(
                "SELECT id, prospect_id, subject, body FROM partner_pitch_drafts WHERE status = 'draft' ORDER BY id"
            ).fetchall()]
        changed_ids: List[int] = []
        items: List[Dict[str, Any]] = []
        for row in rows:
            prospect = self.get_prospect(int(row["prospect_id"])) or {}
            updated_body = self._finalize_pitch_body(row["body"], prospect)
            changed = updated_body != row["body"]
            items.append({
                "id": int(row["id"]),
                "subject": _text(row["subject"]),
                "changed": changed,
                "removed_outline_offer": "outline" in _text(row["body"]).casefold() and "outline" not in updated_body.casefold(),
                "added_links": (
                    "get a feel for the show" in updated_body.casefold()
                    and "get a feel for the show" not in _text(row["body"]).casefold()
                    and "you can find mirror talk at" not in _text(row["body"]).casefold()
                    and "useful links:" not in _text(row["body"]).casefold()
                ),
            })
            if changed and not dry_run:
                with self.database._connect() as conn:
                    conn.execute(
                        "UPDATE partner_pitch_drafts SET body = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status = 'draft'",
                        (updated_body, int(row["id"])),
                    )
                    self.database._append_audit_event_conn(
                        conn, entity_type="partner_pitch", entity_id=int(row["id"]),
                        event_type="pitch_polished", actor=actor, source="partner_intelligence",
                        before=None,
                        after={"body_length_before": len(row["body"]), "body_length_after": len(updated_body),
                               "removed_outline_offer": items[-1]["removed_outline_offer"],
                               "added_links": items[-1]["added_links"]},
                    )
                    conn.commit()
            if changed:
                changed_ids.append(int(row["id"]))
        return {
            "dry_run": bool(dry_run), "total_drafts": len(rows),
            "changed": len(changed_ids), "changed_ids": changed_ids, "items": items[:100],
        }

    def outreach_overview(self) -> Dict[str, Any]:
        """Aggregate partner-email delivery, open, click, and link performance overview."""
        with self.database._connect() as conn:
            conn.row_factory = sqlite3.Row
            drafts = [dict(row) for row in conn.execute(
                """SELECT p.id AS prospect_id, p.organisation_name,
                          COALESCE(NULLIF(TRIM(d.recipient_name), ''), p.contact_name) AS contact_name,
                          COALESCE(NULLIF(TRIM(d.recipient_email), ''), p.contact_email) AS contact_email,
                          d.recipient_role,
                          p.status AS prospect_status, d.id AS draft_id, d.subject, d.body,
                          d.approved_at, d.outbox_id, o.status AS outbox_status, o.attempts,
                          o.created_at AS queued_at, o.sent_at, o.last_error, o.delivery_status
                   FROM partner_pitch_drafts d
                   JOIN partner_prospects p ON p.id = d.prospect_id
                   LEFT JOIN email_outbox o ON o.id = d.outbox_id
                   WHERE d.status = 'approved' OR d.outbox_id IS NOT NULL
                   ORDER BY COALESCE(o.sent_at, o.created_at, d.approved_at, '') DESC, d.id DESC"""
            ).fetchall()]
            event_rows = [dict(row) for row in conn.execute(
                """SELECT pitch_draft_id, event_type, COUNT(*) AS n, MAX(created_at) AS last_at
                   FROM partner_outreach_events GROUP BY pitch_draft_id, event_type"""
            ).fetchall()]
            click_rows = [dict(row) for row in conn.execute(
                """SELECT target_url, COUNT(*) AS clicks, COUNT(DISTINCT prospect_id) AS unique_prospects,
                          MAX(created_at) AS last_clicked_at
                   FROM partner_outreach_events
                   WHERE event_type = 'click' AND TRIM(target_url) != ''
                   GROUP BY target_url ORDER BY clicks DESC, last_clicked_at DESC"""
            ).fetchall()]
            draft_clicks = [dict(row) for row in conn.execute(
                """SELECT pitch_draft_id, target_url, COUNT(*) AS clicks, MAX(created_at) AS last_clicked_at
                   FROM partner_outreach_events
                   WHERE event_type = 'click' AND TRIM(target_url) != ''
                   GROUP BY pitch_draft_id, target_url"""
            ).fetchall()]
            outcome_rows = [dict(row) for row in conn.execute(
                """SELECT prospect_id, outcome, notes, created_at FROM partner_outreach_outcomes
                   ORDER BY id ASC"""
            ).fetchall()]
            recent_events = [dict(row) for row in conn.execute(
                """SELECT e.event_type, e.target_url, e.created_at, p.id AS prospect_id,
                          p.organisation_name, d.subject
                   FROM partner_outreach_events e
                   JOIN partner_prospects p ON p.id = e.prospect_id
                   LEFT JOIN partner_pitch_drafts d ON d.id = e.pitch_draft_id
                   ORDER BY e.id DESC LIMIT 25"""
            ).fetchall()]

        events_by_draft: Dict[int, Dict[str, Any]] = {}
        for row in event_rows:
            draft_id = int(row.get("pitch_draft_id") or 0)
            slot = events_by_draft.setdefault(draft_id, {"opens": 0, "clicks": 0, "last_at": None})
            if row.get("event_type") == "open":
                slot["opens"] = int(row.get("n") or 0)
            elif row.get("event_type") == "click":
                slot["clicks"] = int(row.get("n") or 0)
            slot["last_at"] = row.get("last_at") or slot.get("last_at")
        clicks_by_draft: Dict[int, List[Dict[str, Any]]] = {}
        for row in draft_clicks:
            clicks_by_draft.setdefault(int(row.get("pitch_draft_id") or 0), []).append({
                "url": row.get("target_url"), "clicks": int(row.get("clicks") or 0),
                "last_clicked_at": row.get("last_clicked_at"),
            })
        for links in clicks_by_draft.values():
            links.sort(key=lambda item: (int(item.get("clicks") or 0), str(item.get("last_clicked_at") or "")), reverse=True)
        latest_outcomes: Dict[int, Dict[str, Any]] = {}
        for row in outcome_rows:
            latest_outcomes[int(row.get("prospect_id") or 0)] = {
                "outcome": row.get("outcome"), "notes": row.get("notes"), "created_at": row.get("created_at"),
            }

        url_re = re.compile(r"https?://[^\s<>\"']+")
        sent_link_counts: Dict[str, int] = {}
        email_rows: List[Dict[str, Any]] = []
        sent = queued = failed = delivery_issues = 0
        total_opens = total_clicks = unique_opens = unique_clicks = 0
        for row in drafts:
            draft_id = int(row.get("draft_id") or 0)
            opens = int(events_by_draft.get(draft_id, {}).get("opens") or 0)
            clicks = int(events_by_draft.get(draft_id, {}).get("clicks") or 0)
            total_opens += opens
            total_clicks += clicks
            if opens:
                unique_opens += 1
            if clicks:
                unique_clicks += 1
            status = _text(row.get("outbox_status")).lower()
            if status == "sent":
                sent += 1
                for raw_url in url_re.findall(_text(row.get("body"))):
                    url = raw_url.rstrip(".,;:!?)]}")
                    if url:
                        sent_link_counts[url] = sent_link_counts.get(url, 0) + 1
            elif status in {"pending", "sending", "retrying"}:
                queued += 1
            elif status in {"failed", "dead_letter"}:
                failed += 1
            delivery_status = _text(row.get("delivery_status")).lower()
            needs_attention = status in {"failed", "dead_letter"} or delivery_status in {"bounced", "complained"}
            if needs_attention:
                delivery_issues += 1
            email_rows.append({
                "prospect_id": int(row.get("prospect_id") or 0),
                "organisation_name": _text(row.get("organisation_name")),
                "contact_name": _text(row.get("contact_name")),
                "contact_email": _text(row.get("contact_email")),
                "draft_id": draft_id,
                "subject": _text(row.get("subject")),
                "outbox_id": row.get("outbox_id"),
                "outbox_status": status or "not_queued",
                "attempts": int(row.get("attempts") or 0),
                "queued_at": row.get("queued_at"),
                "sent_at": row.get("sent_at"),
                "delivery_status": delivery_status,
                "needs_attention": needs_attention,
                "last_error": _text(row.get("last_error")),
                "opens": opens,
                "clicks": clicks,
                "last_activity_at": events_by_draft.get(draft_id, {}).get("last_at"),
                "clicked_urls": clicks_by_draft.get(draft_id, []),
                "latest_outcome": latest_outcomes.get(int(row.get("prospect_id") or 0)),
            })

        link_stats: List[Dict[str, Any]] = []
        clicks_by_url = {row.get("target_url"): row for row in click_rows}
        for url in sorted(set(sent_link_counts) | set(clicks_by_url), key=lambda value: (
            -int((clicks_by_url.get(value) or {}).get("clicks") or 0),
            -int(sent_link_counts.get(value) or 0),
            str(value),
        )):
            click_row = clicks_by_url.get(url) or {}
            link_stats.append({
                "url": url,
                "sent_count": int(sent_link_counts.get(url) or 0),
                "clicks": int(click_row.get("clicks") or 0),
                "unique_prospects": int(click_row.get("unique_prospects") or 0),
                "last_clicked_at": click_row.get("last_clicked_at"),
            })
        total_outreach = len(email_rows)
        return {
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "total_outreach": total_outreach,
            "sent": sent,
            "queued": queued,
            "failed": failed,
            "delivery_issues": delivery_issues,
            "total_opens": total_opens,
            "unique_opens": unique_opens,
            "total_clicks": total_clicks,
            "unique_clicks": unique_clicks,
            "open_rate_pct": round(unique_opens * 100 / sent, 1) if sent else None,
            "click_rate_pct": round(unique_clicks * 100 / sent, 1) if sent else None,
            "emails": email_rows,
            "links": link_stats,
            "recent_events": recent_events,
        }
