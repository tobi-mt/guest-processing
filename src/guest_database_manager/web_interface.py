"""Lightweight web interface with a static frontend and JSON API."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import requests
import secrets
import sqlite3
import tempfile
import webbrowser
import zipfile
from html import escape as html_escape
from csv import DictWriter
from base64 import b64decode, b64encode
from time import monotonic, time
from threading import Event, Lock, Thread
from email.parser import BytesParser
from email.policy import default
from http.cookies import SimpleCookie
from datetime import date, datetime, timedelta, timezone
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Sequence
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

from dotenv import load_dotenv
from openpyxl import Workbook
from PIL import Image

# Load environment variables from .env file
load_dotenv()

from guest_database_manager.ask_mirror_talk_client import AskMirrorTalkClient, AskMirrorTalkClientError
from guest_database_manager.accounts import AccountError, AccountStore
from guest_database_manager.apollo_client import ApolloClient
from guest_database_manager.constants import DEFAULT_DB_PATH
from guest_database_manager.database import GuestDatabase
from guest_database_manager.alerting import send_alert
from guest_database_manager.db_connection import connect_database
from guest_database_manager.email_manager import EmailManager
EMAIL_TEMPLATE_MANAGER_CLASS = EmailManager
from guest_database_manager.exception_center import build_exception_center
from guest_database_manager.episode_planner import (
    build_episode_copy_assist,
    build_promotion_readiness,
    build_release_recommendations,
    parse_episode_import_csv,
)
from guest_database_manager.guest_recommender import (
    build_guest_recommendation_stats,
    enrich_guests_with_recommendations,
    evaluate_guest_recommendations,
)
from guest_database_manager.growth_intelligence import GrowthIntelligence, GrowthIntelligenceError
from guest_database_manager.intake_receipt_pdf import build_intake_receipt_pdf
from guest_database_manager.guest_research import (
    build_release_timing_recommendation,
    research_guest_from_google_search,
    research_guest_from_public_web,
)
from guest_database_manager.google_calendar_sync import GoogleCalendarSyncError
from guest_database_manager.google_service_account_calendar import (
    GoogleCalendarServiceAccountError,
    GoogleServiceAccountCalendarClient,
)
from guest_database_manager.openai_scheduling_copilot import OpenAISchedulingCopilot, build_month_context
from guest_database_manager.security import LoginRateLimiter, SessionError, SessionSigner, SlidingWindowLimiter, role_allows
from guest_database_manager.maintenance import build_integrity_report, is_database_ready, prune_pre_deploy_backups
from guest_database_manager.metrics import build_operational_metrics
from guest_database_manager.partner_intelligence import (
    REGION_LABELS,
    REGION_ORDER,
    ROLE_INBOX_FALLBACK_MIN_FIT,
    PartnerIntelligence,
    PartnerIntelligenceError,
    normalize_region,
)
from guest_database_manager.partner_discovery import curated_signals
from guest_database_manager.partner_pitch_templates import list_pitch_templates
from guest_database_manager.podcast_insights import PodcastInsights
from guest_database_manager.content_amplification import ContentAmplification
from guest_database_manager.publish_reliability import (
    classify_publish_error,
    fit_platform_text,
    is_retryable_failure,
    max_attempts_for_failure,
    next_retry_at,
    validate_publish_payload,
)
from guest_database_manager.media_packs import media_pack
from guest_database_manager.social_text import clean_post_text, plain_line
from guest_database_manager.social_copy_quality import clean_episode_title, is_name_only_title
from guest_database_manager.bundle_social import BundleSocialClient, BundleSocialError
from guest_database_manager.buffer_social import (
    BUFFER_SINGLE_UPLOAD_BYTES,
    BufferPublisher,
    buffer_social_client_from_provider_app,
)
from guest_database_manager.social_video import render_pack_short
from guest_database_manager.public_ratings import PublicRatingsCollector
from guest_database_manager.podcast_advisory import PodcastAdvisory
from guest_database_manager.growth_decision_intelligence import GrowthDecisionIntelligence
from guest_database_manager.podcast_analytics_connectors import AnalyticsConnectorError, PodcastAnalyticsConnectors
from guest_database_manager.podcast_source_monitor import PodcastSourceMonitor
from guest_database_manager.social_analytics import SocialAnalyticsCollector
from guest_database_manager.social_engagement import SocialEngagementCollector, social_engagement_score
from guest_database_manager.guest_reach import GuestReach
from guest_database_manager.youtube_attribution import YouTubeAttributionCollector
from guest_database_manager.social_studio import (
    ACTIVE_PLATFORMS as ACTIVE_SOCIAL_PLATFORMS,
    SocialStudio,
    SocialStudioError,
)
from guest_database_manager.first_party_publisher import (
    BlueskyPublisher,
    PublisherError,
    SocialAccountStore,
    WordPressPublisher,
)
from guest_database_manager.social_media import SocialMediaStore, parse_range
from guest_database_manager.growth_loops import GrowthLoops
from guest_database_manager.social_ingest import audience_timezone
from guest_database_manager.social_ingest import SocialIngest, SocialIngestError
from guest_database_manager.social_providers import (
    DiscordPublisher,
    FacebookPublisher,
    FlipboardPublisher,
    GoogleOAuth,
    InstagramPublisher,
    LinkedInOAuth,
    LinkedInPublisher,
    MastodonOAuth,
    MastodonPublisher,
    MediumPublisher,
    MetaOAuth,
    PinterestOAuth,
    PinterestPublisher,
    ProviderAppStore,
    RedditOAuth,
    RedditPublisher,
    SubstackPublisher,
    SubstackReauthenticationRequired,
    TelegramPublisher,
    ThreadsOAuth,
    ThreadsPublisher,
    TumblrOAuth,
    TumblrPublisher,
    YouTubePublisher,
    mastodon_instance,
    signed_state,
    verify_state,
)

DIRECT_PUBLISH_PLATFORMS = frozenset({
    "bluesky", "facebook", "instagram", "threads", "linkedin", "wordpress",
    "youtube", "pinterest", "tumblr", "mastodon", "reddit", "telegram",
    "discord", "medium", "substack", "flipboard",
})
from guest_database_manager.social_funnel import (
    FunnelStore,
    LISTEN_PAGE_CSP,
    is_bot_user_agent,
    normalized_visitor_hash,
    render_listen_page,
)
from guest_database_manager.newsletter import NewsletterError, NewsletterService
from guest_database_manager.podcast_release_readiness import PodcastReachReleaseReadiness
from guest_database_manager.podcast_catalog import MetadataHygiene, PodcastCatalogManager
from guest_database_manager.openai_config import DEFAULT_OPENAI_MODEL
from guest_database_manager.production_governance import POLICY_VERSION, classify_focus
from guest_database_manager.recommendation_learning import (
    FEATURE_SCHEMA_VERSION,
    LearningError,
    RecommendationLearning,
    apply_active_policy,
    extract_features,
)
from guest_database_manager.rss_release_reconciliation import (
    RSSReconciliationError,
    RSSReleaseReconciler,
    _guest_name_in_title,
    _normalize_title,
)
from guest_database_manager.workspace_intelligence import build_personal_briefing, search_workspace
from guest_database_manager.workflow import (
    build_episode_workflow,
    build_guest_workflow,
    build_interview_workflow,
)

# Import new AI assistant features
try:
    from guest_database_manager.ai_assistant import AIAssistant, FollowUpManager
    AI_ASSISTANT_AVAILABLE = True
except ImportError:
    AIAssistant = None
    FollowUpManager = None
    AI_ASSISTANT_AVAILABLE = False

STATIC_DIR = Path(__file__).parent / "static"
FORM_SOURCE_NAME = "Direct Web Entry"
INTAKE_SOURCE_NAME = "Website Intake Questionnaire"
AGENCY_REFERRAL_SOURCE_NAME = "Agency Referral"
INTERVIEW_SOURCE_NAME = "Interview Operations Entry"
SCHEDULING_RECOMMENDATION_VERSION = "release-planner-v1"
ALLOWED_ORIGINS = {
    "https://www.mirrortalkpodcast.com",
    "https://mirrortalkpodcast.com",
    "https://go.mirrortalkpodcast.com",
    "http://localhost:8501",
    "http://127.0.0.1:8501",
}
LEGACY_PUBLIC_HOST = "guest-processing-production.up.railway.app"
API_TOKEN_ENV_VAR = "MIRROR_TALK_INTAKE_API_TOKEN"
DASHBOARD_USERNAME_ENV_VAR = "MIRROR_TALK_DASHBOARD_USERNAME"
DASHBOARD_PASSWORD_ENV_VAR = "MIRROR_TALK_DASHBOARD_PASSWORD"
DASHBOARD_SESSION_SECRET_ENV_VAR = "MIRROR_TALK_DASHBOARD_SESSION_SECRET"
DASHBOARD_SESSION_TTL_ENV_VAR = "MIRROR_TALK_DASHBOARD_SESSION_TTL_SECONDS"
DASHBOARD_ROLE_ENV_VAR = "MIRROR_TALK_DASHBOARD_ROLE"
DASHBOARD_USERS_ENV_VAR = "MIRROR_TALK_DASHBOARD_USERS_JSON"
DEPLOYMENT_ENV_VAR = "MIRROR_TALK_ENV"
PUBLIC_URL_ENV_VAR = "MIRROR_TALK_PUBLIC_URL"
MAX_NEWSLETTER_PAYLOAD_BYTES = 6_000_000
EMAIL_SMTP_SERVER_ENV_VAR = "MIRROR_TALK_SMTP_SERVER"
EMAIL_SMTP_PORT_ENV_VAR = "MIRROR_TALK_SMTP_PORT"
EMAIL_USERNAME_ENV_VAR = "MIRROR_TALK_SMTP_USERNAME"
EMAIL_PASSWORD_ENV_VAR = "MIRROR_TALK_SMTP_PASSWORD"
EMAIL_RESEND_API_KEY_ENV_VAR = "MIRROR_TALK_RESEND_API_KEY"
EMAIL_FROM_ENV_VAR = "MIRROR_TALK_FROM_EMAIL"
EMAIL_FROM_NAME_ENV_VAR = "MIRROR_TALK_FROM_NAME"
EMAIL_CC_ENV_VAR = "MIRROR_TALK_CC_EMAIL"
EMAIL_ARCHIVE_BCC_ENV_VAR = "MIRROR_TALK_ARCHIVE_BCC_EMAIL"
EMAIL_RESEND_WEBHOOK_SECRET_ENV_VAR = "MIRROR_TALK_RESEND_WEBHOOK_SECRET"
NEWSLETTER_CRON_SECRET_ENV_VAR = "MIRROR_TALK_NEWSLETTER_CRON_SECRET"
GOOGLE_CLIENT_ID_ENV_VAR = "MIRROR_TALK_GOOGLE_CLIENT_ID"
GOOGLE_CLIENT_SECRET_ENV_VAR = "MIRROR_TALK_GOOGLE_CLIENT_SECRET"
GOOGLE_REFRESH_TOKEN_ENV_VAR = "MIRROR_TALK_GOOGLE_REFRESH_TOKEN"
GOOGLE_CALENDAR_ID_ENV_VAR = "MIRROR_TALK_GOOGLE_CALENDAR_ID"
GOOGLE_SERVICE_ACCOUNT_FILE_ENV_VAR = "MIRROR_TALK_GOOGLE_SERVICE_ACCOUNT_FILE"
GOOGLE_SERVICE_ACCOUNT_BASE64_ENV_VAR = "MIRROR_TALK_GOOGLE_SERVICE_ACCOUNT_BASE64"
GOOGLE_DELEGATED_USER_ENV_VAR = "MIRROR_TALK_GOOGLE_DELEGATED_USER"
GOOGLE_CALENDAR_QUERY_ENV_VAR = "MIRROR_TALK_GOOGLE_CALENDAR_QUERY"
GOOGLE_CALENDAR_TIMEZONE_ENV_VAR = "MIRROR_TALK_GOOGLE_CALENDAR_TIMEZONE"
GOOGLE_CALENDAR_DAYS_AHEAD_ENV_VAR = "MIRROR_TALK_GOOGLE_CALENDAR_DAYS_AHEAD"
ASK_MIRROR_TALK_BASE_URL_ENV_VAR = "MIRROR_TALK_ASK_BASE_URL"
ASK_MIRROR_TALK_USERNAME_ENV_VAR = "MIRROR_TALK_ASK_USERNAME"
ASK_MIRROR_TALK_PASSWORD_ENV_VAR = "MIRROR_TALK_ASK_PASSWORD"
RSS_AUTO_RELEASE_ENABLED_ENV_VAR = "MIRROR_TALK_RSS_AUTO_RELEASE_ENABLED"
TRANSCRIPT_AUTO_SYNC_ENABLED_ENV_VAR = "MIRROR_TALK_TRANSCRIPT_AUTO_SYNC_ENABLED"
TRANSCRIPT_AUTO_SYNC_INTERVAL_ENV_VAR = "MIRROR_TALK_TRANSCRIPT_AUTO_SYNC_INTERVAL_SECONDS"
MAX_TRANSCRIPT_CHARACTERS = 5_000_000
OPENAI_API_KEY_ENV_VAR = "MIRROR_TALK_OPENAI_API_KEY"
OPENAI_MODEL_ENV_VAR = "MIRROR_TALK_OPENAI_MODEL"
OPENAI_TIMEOUT_ENV_VAR = "MIRROR_TALK_OPENAI_TIMEOUT_SECONDS"
OPENAI_LIVE_MONTH_SIGNALS_ENABLED_ENV_VAR = "MIRROR_TALK_LIVE_MONTH_SIGNALS_ENABLED"
OPENAI_LIVE_MONTH_SIGNALS_TIMEOUT_ENV_VAR = "MIRROR_TALK_LIVE_MONTH_SIGNALS_TIMEOUT_SECONDS"
OPENAI_LIVE_MONTH_SIGNALS_TTL_ENV_VAR = "MIRROR_TALK_LIVE_MONTH_SIGNALS_TTL_SECONDS"
BOOKING_BASE_URL_ENV_VAR = "MIRROR_TALK_BOOKING_BASE_URL"
PUBLIC_INTAKE_URL_ENV_VAR = "MIRROR_TALK_PUBLIC_INTAKE_URL"
BOOKING_TIMEZONE_ENV_VAR = "MIRROR_TALK_BOOKING_TIMEZONE"
BOOKING_SLOT_WEEKDAYS_ENV_VAR = "MIRROR_TALK_BOOKING_SLOT_WEEKDAYS"
BOOKING_SLOT_TIMES_ENV_VAR = "MIRROR_TALK_BOOKING_SLOT_TIMES"
BOOKING_DAYS_AHEAD_ENV_VAR = "MIRROR_TALK_BOOKING_DAYS_AHEAD"
BOOKING_MONTHS_AHEAD_ENV_VAR = "MIRROR_TALK_BOOKING_MONTHS_AHEAD"
BOOKING_BUFFER_MINUTES_ENV_VAR = "MIRROR_TALK_BOOKING_BUFFER_MINUTES"
BOOKING_MIN_NOTICE_HOURS_ENV_VAR = "MIRROR_TALK_BOOKING_MIN_NOTICE_HOURS"
BOOKING_DURATION_MINUTES_ENV_VAR = "MIRROR_TALK_BOOKING_DURATION_MINUTES"
BOOKING_JOIN_URL_ENV_VAR = "MIRROR_TALK_BOOKING_JOIN_URL"
DEFAULT_GOOGLE_CALENDAR_SYNC_DAYS_AHEAD = 365
BOOKING_CONFIRMATION_RETRY_ATTEMPTS = 3
BOOKING_CONFIRMATION_RETRY_DELAYS_SECONDS = (0.5, 1.5)
BOOKING_CONFIRMATION_OUTBOX_MAX_ATTEMPTS = 5
BOOKING_CONFIRMATION_OUTBOX_RETRY_DELAY_MINUTES = 5
AI_AUTORESEARCH_CANDIDATE_LIMIT = 12
BULK_GUEST_RESEARCH_BATCH_SIZE = 25
BOOKING_DEFAULT_WEEKDAYS = ("TU", "WE", "TH")
BOOKING_DEFAULT_TIMES = ("17:00", "19:00")
BOOKING_DEFAULT_DAYS_AHEAD = 45
BOOKING_DEFAULT_MONTHS_AHEAD = 3
BOOKING_DEFAULT_BUFFER_MINUTES = 30
BOOKING_DEFAULT_MIN_NOTICE_HOURS = 24
BOOKING_DEFAULT_DURATION_MINUTES = 60
BOOKING_WEEKDAY_CODE_TO_INT = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
BOOKING_TIMEZONE_ALIASES = {
    # Chromium can report this backward-compatible IANA link. Some minimal
    # production tzdata installations omit links while retaining canonical zones.
    "AMERICA/INDIANAPOLIS": "America/Indiana/Indianapolis",
    "MST": "America/Denver",
    "MDT": "America/Denver",
    "MT": "America/Denver",
    "PST": "America/Los_Angeles",
    "PDT": "America/Los_Angeles",
    "PT": "America/Los_Angeles",
    "CST": "America/Chicago",
    "CDT": "America/Chicago",
    "CT": "America/Chicago",
    "EST": "America/New_York",
    "EDT": "America/New_York",
    "ET": "America/New_York",
    "GMT": "Etc/UTC",
    "UTC": "Etc/UTC",
}
GOOGLE_CALENDAR_CLIENT_ERRORS = (GoogleCalendarServiceAccountError, GoogleCalendarSyncError)
FORM_FIELDS = {
    "full_name",
    "email",
    "website",
    "profession",
    "background",
    "motivation",
    "life_experiences",
    "core_values",
    "favorite_quote",
    "faith",
    "alignment",
    "passionate_topics",
    "message",
    "experience",
    "additional_info",
    "social_handles",
    "has_social_media",
    "marketing_opt_in",
}
LONG_TEXT_FIELDS = [
    "background",
]
REQUIRED_INTAKE_FIELDS = (
    "full_name",
    "email",
    "background",
    "profession",
    "motivation",
    "life_experiences",
    "core_values",
    "alignment",
    "passionate_topics",
    "message",
)
MIN_WORDS_BY_FIELD = {
    "background": 8,
}
MAX_INTAKE_REQUEST_BYTES = 128 * 1024
MAX_INTAKE_FIELD_LENGTHS = {
    "full_name": 200,
    "email": 320,
    "website": 2048,
    "social_handles": 10_000,
}
DEFAULT_MAX_INTAKE_FIELD_LENGTH = 10_000
SPAM_REVIEW_TERMS = {
    "seo",
    "casino",
    "crypto",
    "backlink",
    "guest post service",
    "viagra",
    "betting",
    "loan",
}
SPAM_PROMOTIONAL_PATTERNS = (
    r"\bbuy\s+now\b",
    r"\bservices?\s+available\b",
    r"\b(?:premium|cheap|affordable)\s+[a-z0-9 -]{0,40}\bservices?\b",
    r"\bguaranteed\s+(?:results?|traffic|rankings?|returns?)\b",
    r"\bvisit\s+https?://",
)
INTAKE_FIELD_LABELS = {
    "social_handles": "additional public links",
    "favorite_quote": "favorite quote or philosophy",
}
INTAKE_BROWSER_HELPER_FIELDS = {
    "faith_choice",
    "faith_detail",
    "alignment_choice",
    "alignment_detail",
    "experience_choice",
    "experience_detail",
    "favorite_quote_detail",
    "social_other",
}
HOST_NAME_HINTS = (
    "tobi ojekunle",
    "mirror talk",
    "podcast.mirrortalk",
)
OUTREACH_STEP_DEFINITIONS = [
    {
        "key": "monday_priority_brief",
        "day": "Monday",
        "time_label": "08:00",
        "title": "Team priority brief",
        "description": "Confirm the flagship, owners, dependencies, and risks.",
    },
    {
        "key": "monday_production_lock",
        "day": "Monday",
        "time_label": "12:00",
        "title": "Production lock",
        "description": "Approve final masters, metadata, artwork, links, and schedules.",
    },
    {
        "key": "tuesday_flagship_audio",
        "day": "Tuesday",
        "time_label": "05:00",
        "title": "Flagship audio/RSS",
        "description": "Release one approved full episode.",
    },
    {
        "key": "tuesday_article_spotify_clip",
        "day": "Tuesday",
        "time_label": "05:15",
        "title": "Canonical article and Spotify Clip",
        "description": "Publish the WordPress companion and one approved Spotify Clip.",
    },
    {
        "key": "tuesday_youtube_long_form",
        "day": "Tuesday",
        "time_label": "16:00",
        "title": "YouTube long-form",
        "description": "Publish the full YouTube episode; begin guest distribution at 16:05–16:20.",
    },
    {
        "key": "tuesday_guest_distribution",
        "day": "Tuesday",
        "time_label": "16:05–16:20",
        "title": "Guest and channel distribution",
        "description": "Run the primary approved distribution wave.",
    },
    {
        "key": "tuesday_community_response",
        "day": "Tuesday",
        "time_label": "18:00–20:00",
        "title": "Community response",
        "description": "Respond to early comments and listener interactions.",
    },
    {
        "key": "wednesday_substack",
        "day": "Wednesday",
        "time_label": "15:00",
        "title": "Substack companion",
        "description": "Publish the editorial companion that adds perspective and links to the episode.",
    },
    {
        "key": "thursday_discovery_asset",
        "day": "Thursday",
        "time_label": "16:00",
        "title": "Discovery asset",
        "description": "Publish the strongest Short or Reel; never add it to the main RSS feed.",
    },
    {
        "key": "friday_quality_review",
        "day": "Friday",
        "time_label": "12:00",
        "title": "Community and analytics",
        "description": "Review organic performance, reply to the audience, and coordinate guest sharing.",
    },
    {
        "key": "saturday_archive_resurface",
        "day": "Saturday",
        "time_label": "10:00",
        "title": "Archive resurface",
        "description": "Resurface one relevant archive episode with a current reason to listen.",
    },
]
LEGACY_OUTREACH_KEYS = frozenset({
    "monday_flagship", "tuesday_hero", "tuesday_followthrough", "wednesday_depth",
    "thursday_discovery", "thursday_optional_flagship", "friday_review", "friday_rest",
    "weekend_archive",
})
OUTREACH_CORE_PRINCIPLES = [
    "One Tuesday 05:00 flagship audio release; discovery assets never substitute for a full episode.",
    "Publish only when it strengthens the audience relationship.",
    "Keep paid acquisition separate from organic podcast growth.",
    "Build around Heal, Become, Love, Purpose, and Lead.",
    "Give every flagship a guest-distribution plan and one clear CTA.",
]
OUTREACH_METRICS = [
    "7-day downloads per flagship episode",
    "Organic and paid YouTube views reported separately",
    "YouTube CTR, first-30-second retention, average view duration, and returning viewers",
    "Follows or subscribers gained per episode",
    "Spotify Home and Search impressions",
    "Guest shares and newsletter inclusion",
    "Email growth and site-to-podcast conversion",
]
EDITORIAL_PILLAR_TARGETS = [
    {"name": "Heal + Become", "guardrail": "5–7 of 12 flagships"},
    {"name": "Love + Purpose", "guardrail": "3–5 of 12 flagships"},
    {"name": "Lead", "guardrail": "1–2 of 12 flagships; human story required"},
]

EXPORTABLE_FIELDS: Dict[str, list[str]] = {
    "guests": [
        "full_name",
        "email",
        "website",
        "profession",
        "social_media_handles",
        "background",
        "passionate_topics",
        "email_status",
        "marketing_opt_in",
        "original_file_name",
        "date_added",
    ],
    "interviews": [
        "guest_name",
        "guest_email",
        "title",
        "scheduled_for",
        "timezone",
        "guest_timezone",
        "join_url",
        "confirmation_status",
        "reminder_status",
        "calendar_event_id",
        "calendar_source",
        "reschedule_token",
    ],
    "episodes": [
        "guest_name",
        "guest_email",
        "website",
        "episode_title",
        "working_title",
        "published_title",
        "topic",
        "category",
        "interview_date",
        "recording_date",
        "release_date",
        "release_status",
        "production_status",
        "promotion_status",
        "priority_score",
        "legacy_episode_number",
        "riverside_status",
        "show_notes_url",
        "release_files_url",
        "transcript_text",
        "transcript_source_id",
        "transcript_synced_at",
        "transcript_match_method",
        "transcript_match_score",
        "outreach_plan",
        "source_file_name",
        "recommendation_reason",
    ],
    "recommendations": [
        "guest_name",
        "guest_email",
        "episode_title",
        "topic",
        "category",
        "interview_date",
        "production_status",
        "promotion_status",
        "priority_score",
        "recommended_release_date",
        "recommendation_reason",
    ],
}


class WebInterfaceError(Exception):
    """Raised when a web request payload is invalid."""


class EpisodeConflictError(WebInterfaceError):
    """Raised when an episode edit was based on an older persisted version."""

    def __init__(self, message: str, current: Dict[str, Any]):
        super().__init__(message)
        self.current = current


def _word_count(text: str) -> int:
    """Count words in a text block."""
    return len(re.findall(r"\b\w+\b", text))


def _normalize_text(value: Any) -> str:
    """Convert form values to trimmed strings."""
    if value is None:
        return ""
    return str(value).strip()


def verify_resend_webhook_signature(
    payload: bytes, headers: Mapping[str, str], secret: str, *, now: Optional[int] = None
) -> bool:
    """Verify Resend's Svix signature against the untouched request body."""
    message_id = _normalize_text(headers.get("svix-id") or headers.get("Svix-Id"))
    timestamp_text = _normalize_text(headers.get("svix-timestamp") or headers.get("Svix-Timestamp"))
    signature_header = _normalize_text(headers.get("svix-signature") or headers.get("Svix-Signature"))
    if not message_id or not timestamp_text or not signature_header or not secret.startswith("whsec_"):
        return False
    try:
        timestamp = int(timestamp_text)
        secret_bytes = b64decode(secret.removeprefix("whsec_") + "===")
    except (TypeError, ValueError):
        return False
    if abs((int(time()) if now is None else int(now)) - timestamp) > 300:
        return False
    signed = f"{message_id}.{timestamp_text}.".encode("utf-8") + payload
    expected = b64encode(hmac.new(secret_bytes, signed, hashlib.sha256).digest()).decode("ascii")
    candidates = [part.removeprefix("v1,") for part in signature_header.split() if part.startswith("v1,")]
    return any(hmac.compare_digest(candidate, expected) for candidate in candidates)


def _is_valid_email_address(value: Any) -> bool:
    """Apply conservative syntax checks without excluding valid international addresses."""
    email = _normalize_text(value)
    if not email or len(email) > 320 or any(character.isspace() for character in email):
        return False
    if email.count("@") != 1:
        return False
    local_part, domain = email.rsplit("@", 1)
    return bool(local_part and "." in domain and not domain.startswith(".") and not domain.endswith("."))


def _configured_dashboard_users() -> Dict[str, Dict[str, str]]:
    """Return configured dashboard identities while preserving legacy credentials."""
    users: Dict[str, Dict[str, str]] = {}
    raw_users = os.environ.get(DASHBOARD_USERS_ENV_VAR, "").strip()
    if raw_users:
        try:
            parsed = json.loads(raw_users)
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, dict):
            for username, record in parsed.items():
                normalized_username = _normalize_text(username)
                if not normalized_username or not isinstance(record, dict):
                    continue
                password = _normalize_text(record.get("password"))
                role = _normalize_text(record.get("role")).lower() or "viewer"
                if password and role in {"viewer", "operator", "admin", "super_admin"}:
                    users[normalized_username] = {"password": password, "role": role}

    legacy_username = os.environ.get(DASHBOARD_USERNAME_ENV_VAR, "").strip()
    legacy_password = os.environ.get(DASHBOARD_PASSWORD_ENV_VAR, "").strip()
    legacy_role = os.environ.get(DASHBOARD_ROLE_ENV_VAR, "admin").strip().lower() or "admin"
    if legacy_username and legacy_password and legacy_role in {"viewer", "operator", "admin", "super_admin"}:
        users.setdefault(legacy_username, {"password": legacy_password, "role": legacy_role})
    return users


def _dashboard_auth_configured() -> bool:
    return any(
        os.environ.get(name, "").strip()
        for name in (DASHBOARD_USERS_ENV_VAR, DASHBOARD_USERNAME_ENV_VAR, DASHBOARD_PASSWORD_ENV_VAR)
    )


def _safe_dashboard_redirect(value: Any) -> str:
    """Allow only same-origin absolute paths after authentication."""
    path = _normalize_text(value) or "/dashboard"
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        return "/dashboard"
    return path


def _is_production() -> bool:
    return os.environ.get(DEPLOYMENT_ENV_VAR, "").strip().casefold() == "production"


def _validate_production_auth_config(session_secret: str) -> None:
    if not _is_production():
        return
    if len(session_secret) < 32:
        raise RuntimeError(f"{DASHBOARD_SESSION_SECRET_ENV_VAR} must contain at least 32 characters in production")
    public_url = os.environ.get(PUBLIC_URL_ENV_VAR, "").strip()
    parsed = urlsplit(public_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.path not in {"", "/"}:
        raise RuntimeError(f"{PUBLIC_URL_ENV_VAR} must be an HTTPS origin without credentials or a path in production")


def _normalize_website(value: Any) -> str:
    """Accept common website input patterns like www.example.com."""
    website = _normalize_text(value)
    if website and not re.match(r"^[a-z]+://", website, flags=re.IGNORECASE):
        website = f"https://{website}"
    if website:
        try:
            parsed = urlsplit(website)
            host = parsed.hostname or ""
            valid = parsed.scheme.casefold() in {"http", "https"} and "." in host and not parsed.username
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise WebInterfaceError("Please enter a valid public website or profile link beginning with http:// or https://.")
    return website


def _normalize_episode_release_status(release_date: str, release_status: str) -> str:
    """Normalize explicit release state without publishing from a date alone."""
    normalized_status = _normalize_text(release_status).lower()
    normalized_date = _normalize_text(release_date)
    
    # Respect an explicit release decision, while keeping future-dated records
    # scheduled instead of presenting them as already published.
    if normalized_status == "released":
        parsed_release = GuestWebService._parse_datetime_static(normalized_date)
        if parsed_release and parsed_release > datetime.now():
            return "scheduled"
        return "released"

    if normalized_status == "scheduled":
        return "scheduled"
    
    # A future date is enough to schedule an unplanned episode. A past date is not
    # evidence that publication actually happened; that transition must be explicit.
    if normalized_date:
        parsed_release = GuestWebService._parse_datetime_static(normalized_date)
        if parsed_release:
            return "scheduled" if parsed_release > datetime.now() else (normalized_status or "unplanned")
        return normalized_status or "unplanned"
    
    return normalized_status or "unplanned"


def validate_intake_payload(payload: Dict[str, str], *, require_required_fields: bool = False) -> None:
    """Reject incomplete, spammy, or low-effort intake submissions."""
    for field_name, raw_value in payload.items():
        if field_name in INTAKE_BROWSER_HELPER_FIELDS:
            continue
        if isinstance(raw_value, (dict, list, tuple, set)):
            raise WebInterfaceError(f"Please enter plain text for: {field_name.replace('_', ' ')}")
        value = _normalize_text(raw_value)
        max_length = MAX_INTAKE_FIELD_LENGTHS.get(field_name, DEFAULT_MAX_INTAKE_FIELD_LENGTH)
        if len(value) > max_length:
            raise WebInterfaceError(f"Please shorten: {field_name.replace('_', ' ')}")

    # Only canonical answers are relevant here. Browser-only choice/detail fields
    # may retain stale values after their conditional control is hidden.
    spam_evidence: list[tuple[str, int, int, int]] = []
    total_term_hits = 0
    total_promotional_hits = 0
    total_urls = 0
    for field_name in FORM_FIELDS:
        value = _normalize_text(payload.get(field_name)).casefold()
        if not value:
            continue
        term_hits = sum(len(re.findall(rf"\b{re.escape(term)}\b", value)) for term in SPAM_REVIEW_TERMS)
        promotional_hits = sum(bool(re.search(pattern, value)) for pattern in SPAM_PROMOTIONAL_PATTERNS)
        url_count = len(re.findall(r"https?://[^\s]+", value))
        if term_hits or promotional_hits or url_count:
            spam_evidence.append((field_name, term_hits, promotional_hits, url_count))
        total_term_hits += term_hits
        total_promotional_hits += promotional_hits
        total_urls += url_count

    # Topic words such as "crypto", "loan", or "SEO" are legitimate on their
    # own. Reject only when repeated keyword evidence is corroborated by overtly
    # promotional language or a link-heavy pitch.
    if total_term_hits >= 2 and (total_promotional_hits >= 1 or total_urls >= 2):
        field_name = max(
            spam_evidence,
            key=lambda evidence: (evidence[1] + evidence[2], evidence[3]),
        )[0]
        field_label = INTAKE_FIELD_LABELS.get(field_name, field_name.replace("_", " "))
        raise WebInterfaceError(
            f"Please review the answer for: {field_label}. It appears unusually promotional; revise it and try again."
        )

    if require_required_fields:
        for field_name in REQUIRED_INTAKE_FIELDS:
            if not _normalize_text(payload.get(field_name)):
                field_label = field_name.replace("_", " ")
                raise WebInterfaceError(f"Please complete the required field: {field_label}")

    for field_name in LONG_TEXT_FIELDS:
        value = str(payload.get(field_name, "")).strip()
        if not value:
            continue
        # "No" is a complete response to the optional prior-speaking-experience
        # question. Requiring it to meet the long-answer threshold blocks valid
        # applicants who have not appeared on podcasts or spoken at events.
        if field_name == "experience" and value.casefold() == "no":
            continue
        if _word_count(value) < MIN_WORDS_BY_FIELD.get(field_name, 8):
            field_label = field_name.replace("_", " ")
            raise WebInterfaceError(f"Please provide a more complete answer for: {field_label}")


def build_guest_payload(payload: Dict[str, Any], source_name: str = FORM_SOURCE_NAME) -> Dict[str, Any]:
    """Convert a web form payload into the database shape."""
    guest_data = {field: _normalize_text(payload.get(field)) for field in FORM_FIELDS}
    guest_data["full_name"] = guest_data["full_name"] or _normalize_text(payload.get("name"))
    guest_data["website"] = _normalize_website(payload.get("website"))
    guest_data["marketing_opt_in"] = (
        _is_marketing_opted_in(payload.get("marketing_opt_in"))
        if "marketing_opt_in" in payload
        else None
    )
    guest_data["is_processed"] = False
    guest_data["original_file_name"] = source_name
    guest_data["original_data"] = json.dumps(payload, ensure_ascii=False)

    if not guest_data["full_name"]:
        raise WebInterfaceError("Full name is required.")

    email = guest_data["email"]
    if email and not _is_valid_email_address(email):
        raise WebInterfaceError("Please enter a valid email address.")

    if source_name == INTAKE_SOURCE_NAME:
        validate_intake_payload(guest_data)

    return guest_data


def _is_marketing_opted_in(value: Any) -> bool:
    """Return true only for an explicit affirmative newsletter consent value."""
    if isinstance(value, bool):
        return value
    return _normalize_text(value).casefold() in {"1", "true", "yes", "y", "on", "opted in", "opt-in"}


def _website_host_for_identity(value: Any) -> str:
    """Return a normalized website host for duplicate-intent checks."""
    text = _normalize_text(value)
    if not text:
        return ""
    normalized = text if "://" in text else f"https://{text}"
    try:
        host = urlsplit(normalized).netloc.casefold()
    except ValueError:
        return ""
    return re.sub(r"^www\.", "", host)


def _parse_original_data(value: Any) -> Dict[str, Any]:
    """Parse stored original_data JSON into a dictionary."""
    if isinstance(value, dict):
        return value
    text = _normalize_text(value)
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _build_submission_meta(guest: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build a structured submission summary for dashboard review."""
    source_name = _normalize_text(guest.get("original_file_name"))
    original_data = _parse_original_data(guest.get("original_data"))

    if source_name == AGENCY_REFERRAL_SOURCE_NAME:
        agency_name = _normalize_text(original_data.get("agency_name"))
        agency_email = _normalize_text(original_data.get("agency_email"))
        guest_name = _normalize_text(
            original_data.get("represented_guest_name") or guest.get("full_name")
        )
        guest_email = _normalize_text(
            original_data.get("represented_guest_email") or guest.get("email")
        )
        return {
            "mode": "agency_referral",
            "label": "Agency referral",
            "guest_name": guest_name,
            "guest_email": guest_email,
            "agency_name": agency_name,
            "agency_email": agency_email,
            "personal_application_required": True,
            "personal_application_status": (
                "Awaiting the guest's own application."
                if source_name == AGENCY_REFERRAL_SOURCE_NAME
                else ""
            ),
        }

    application_role = _normalize_text(original_data.get("application_role")).lower()
    self_attestation = _normalize_text(original_data.get("self_attestation")).lower()
    if source_name == INTAKE_SOURCE_NAME or application_role == "self":
        return {
            "mode": "self_application",
            "label": "Self application",
            "guest_name": _normalize_text(guest.get("full_name")),
            "guest_email": _normalize_text(guest.get("email")),
            "agency_name": "",
            "agency_email": "",
            "personal_application_required": True,
            "personal_application_status": (
                "Confirmed by the guest."
                if self_attestation == "yes"
                else "Submitted directly by the guest."
            ),
        }

    return None


def serialize_guest(guest: Dict[str, Any]) -> Dict[str, Any]:
    """Convert database rows into frontend-friendly JSON."""
    serialized = dict(guest)
    serialized["is_processed"] = bool(serialized.get("is_processed"))
    serialized["submission_meta"] = _build_submission_meta(serialized)
    guest_research = serialized.get("guest_research")
    if isinstance(guest_research, str) and guest_research.strip():
        try:
            serialized["guest_research"] = json.loads(guest_research)
        except (TypeError, ValueError):
            serialized["guest_research"] = None
    elif not isinstance(guest_research, dict):
        serialized["guest_research"] = None
    serialized["guest_research"] = GuestWebService._decorate_research_payload(
        serialized.get("guest_research"),
        serialized.get("guest_research_updated_at"),
    )
    booking_override = serialized.get("booking_override")
    if isinstance(booking_override, str) and booking_override.strip():
        try:
            serialized["booking_override"] = json.loads(booking_override)
        except (TypeError, ValueError):
            serialized["booking_override"] = None
    elif not isinstance(booking_override, dict):
        serialized["booking_override"] = None
    return serialized


def _empty_outreach_plan() -> Dict[str, bool]:
    """Return the default outreach checklist state."""
    return {step["key"]: False for step in OUTREACH_STEP_DEFINITIONS}


def _normalize_outreach_plan(value: Any) -> Dict[str, Any]:
    """Parse stored outreach JSON into a stable checklist payload."""
    normalized = _empty_outreach_plan()
    if isinstance(value, dict):
        source = value
    else:
        text = _normalize_text(value)
        if not text:
            return normalized
        try:
            source = json.loads(text)
        except (TypeError, ValueError):
            return normalized

    if not isinstance(source, dict):
        return normalized

    for step in OUTREACH_STEP_DEFINITIONS:
        normalized[step["key"]] = bool(source.get(step["key"]))
    legacy_source = source.get("_legacy") if isinstance(source.get("_legacy"), dict) else source
    legacy = {key: bool(legacy_source.get(key)) for key in LEGACY_OUTREACH_KEYS if key in legacy_source}
    if legacy:
        normalized["_legacy"] = legacy
    return normalized


def _parse_priority_score(value: Any) -> float:
    """Parse a priority score into a stable float."""
    if value in ("", None):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _clamp_priority_score(value: float) -> float:
    """Keep editable priority scores inside the 0-10 form range."""
    return max(0.0, min(10.0, float(value)))


@dataclass
class GuestWebService:
    """Service layer for the direct web interface."""

    db_path: Path
    account_encryption_secret: str = ""
    _payload_cache: Dict[str, tuple[float, Dict[str, Any]]] = field(default_factory=dict, init=False, repr=False)
    _outbox_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _outbox_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _learning_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _learning_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _transcript_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _transcript_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _partner_engine_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _partner_engine_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _partner_engine_worker_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _partner_engine_worker_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _partner_reply_sync_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _partner_reply_sync_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _partner_engine_running: bool = field(default=False, init=False, repr=False)
    _partner_engine_lock: Lock = field(default_factory=Lock, init=False, repr=False)
    _amplification_worker_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _amplification_worker_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _social_studio_worker_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _social_studio_worker_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _newsletter_worker_stop: Optional[Event] = field(default=None, init=False, repr=False)
    _newsletter_worker_thread: Optional[Thread] = field(default=None, init=False, repr=False)
    _worker_health: Dict[str, Dict[str, Any]] = field(default_factory=dict, init=False, repr=False)
    _worker_health_lock: Lock = field(default_factory=Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        self.database = GuestDatabase(self.db_path)
        self.accounts = AccountStore(self.db_path, encryption_secret=self.account_encryption_secret)
        for username, record in _configured_dashboard_users().items():
            self.accounts.bootstrap(username, record["password"], role=record["role"])
        self.partner_intelligence = PartnerIntelligence(
            self.database, ai_factory=self._get_ai_assistant, apollo_factory=self._get_apollo_client,
            reach_proof_factory=self.get_partner_reach_proof,
        )
        self.recommendation_learning = RecommendationLearning(self.db_path)
        self.rss_release_reconciler = RSSReleaseReconciler(self.db_path)
        self.growth_intelligence = GrowthIntelligence(self.db_path)
        self.podcast_insights = PodcastInsights(self.db_path)
        self.content_amplification = ContentAmplification(
            self.db_path, reach_proof_factory=self.get_partner_reach_proof
        )
        self.podcast_advisory = PodcastAdvisory(self.db_path)
        self.growth_decision_intelligence = GrowthDecisionIntelligence(self.db_path)
        self.podcast_source_monitor = PodcastSourceMonitor(self.db_path)
        self.social_analytics = SocialAnalyticsCollector(
            self.db_path,
            bundle_factory=self._bundle_social_client,
            first_party_credentials=self._first_party_account_credentials,
        )
        self.podcast_analytics_connectors = PodcastAnalyticsConnectors(self.db_path)
        self.social_engagement = SocialEngagementCollector(
            self.db_path,
            youtube_tokens=self.podcast_analytics_connectors.google_youtube_access_tokens,
            bundle_client_factory=self._bundle_social_client,
            meta_credentials=self._first_party_account_credentials,
            threads_credentials=self._first_party_account_credentials,
            linkedin_credentials=self._first_party_account_credentials,
            buffer_client_factory=self._buffer_social_client,
            x_bearer_token=lambda: os.environ.get("MIRROR_TALK_X_BEARER_TOKEN", "").strip(),
        )
        self.funnel = FunnelStore(self.db_path)
        self.newsletter = NewsletterService(
            self.db_path,
            email_manager_factory=self._build_email_manager,
            public_url=self._public_base_url,
        )
        self.guest_reach = GuestReach(self.db_path)
        self.social_studio = SocialStudio(self.db_path)
        self.social_accounts = SocialAccountStore(self.db_path)
        self.social_media = SocialMediaStore(self.db_path)
        self.social_ingest = SocialIngest(self.db_path)
        self.provider_apps = ProviderAppStore(self.db_path)
        self.growth_loops = GrowthLoops(self.db_path)
        self.youtube_attribution = YouTubeAttributionCollector(
            self.db_path,
            youtube_tokens=self.podcast_analytics_connectors.google_youtube_access_tokens,
        )
        self.public_ratings = PublicRatingsCollector(self.db_path)
        self.podcast_release_readiness = PodcastReachReleaseReadiness(self.db_path)
        self.catalog_manager = PodcastCatalogManager(self.db_path)
        self.metadata_hygiene = MetadataHygiene(self.db_path)

    @staticmethod
    def _utc_stamp() -> str:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def _record_worker_cycle(
        self, name: str, *, started_at: str, ok: bool, error: str = ""
    ) -> None:
        """Keep a bounded in-memory health record for one background worker cycle."""
        finished = self._utc_stamp()
        previous_failures = 0
        with self._worker_health_lock:
            state = self._worker_health.setdefault(name, {"cycles": 0, "consecutive_failures": 0})
            state["cycles"] = int(state.get("cycles") or 0) + 1
            state["last_started_at"] = started_at
            state["last_finished_at"] = finished
            if ok:
                state["last_success_at"] = finished
                state["consecutive_failures"] = 0
                state["last_error"] = ""
            else:
                state["consecutive_failures"] = int(state.get("consecutive_failures") or 0) + 1
                state["last_error"] = str(error or "worker cycle failed")[:300]
            snapshot = dict(state)
        # Persist health so restarts and other replicas can diagnose failures.
        try:
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                existing = conn.execute(
                    "SELECT consecutive_failures FROM worker_health WHERE worker_name = ?", (name,)
                ).fetchone()
                previous_failures = int(existing["consecutive_failures"] or 0) if existing else 0
                conn.execute(
                    """INSERT INTO worker_health
                       (worker_name, cycles, consecutive_failures, last_started_at, last_finished_at,
                        last_success_at, last_error, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                       ON CONFLICT(worker_name) DO UPDATE SET
                         cycles=excluded.cycles, consecutive_failures=excluded.consecutive_failures,
                         last_started_at=excluded.last_started_at, last_finished_at=excluded.last_finished_at,
                         last_success_at=excluded.last_success_at, last_error=excluded.last_error,
                         updated_at=CURRENT_TIMESTAMP""",
                    (
                        name, int(snapshot.get("cycles") or 0), int(snapshot.get("consecutive_failures") or 0),
                        started_at, finished, str(snapshot.get("last_success_at") or ""),
                        str(snapshot.get("last_error") or "")[:300],
                    ),
                )
                conn.commit()
        except Exception:
            logger.exception("Worker health could not be persisted for %s", name)
        # External alert routing (webhook/Slack-compatible), best-effort and no-op when unset.
        try:
            failures = int(snapshot.get("consecutive_failures") or 0)
            if not ok and (failures == 1 or failures % 5 == 0):
                send_alert(
                    title=f"Worker failure: {name}",
                    message=str(error or "worker cycle failed")[:500],
                    severity="critical" if failures >= 3 else "warning",
                    context={"worker": name, "consecutive_failures": failures, "finished_at": finished},
                )
            elif ok and previous_failures >= 3:
                send_alert(
                    title=f"Worker recovered: {name}",
                    message=f"Worker {name} succeeded after {previous_failures} consecutive failures.",
                    severity="info",
                    context={"worker": name, "previous_failures": previous_failures, "finished_at": finished},
                )
        except Exception:
            logger.exception("Worker alert routing failed for %s", name)

    def pipeline_health(self) -> Dict[str, Any]:
        """Return worker liveness, last-cycle health and publishing queue state."""
        watched = {
            "email_outbox": self._outbox_thread,
            "learning": self._learning_thread,
            "transcript_sync": self._transcript_thread,
            "partner_engine": self._partner_engine_worker_thread,
            "amplification_publisher": self._amplification_worker_thread,
            "social_studio_publisher": self._social_studio_worker_thread,
            "newsletter_automation": self._newsletter_worker_thread,
        }
        recorded: Dict[str, Dict[str, Any]] = {}
        try:
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                for row in conn.execute("SELECT * FROM worker_health").fetchall():
                    item = dict(row)
                    recorded[str(item.get("worker_name"))] = {
                        "cycles": int(item.get("cycles") or 0),
                        "consecutive_failures": int(item.get("consecutive_failures") or 0),
                        "last_started_at": item.get("last_started_at") or "",
                        "last_finished_at": item.get("last_finished_at") or "",
                        "last_success_at": item.get("last_success_at") or "",
                        "last_error": item.get("last_error") or "",
                    }
        except Exception:
            recorded = {}
        with self._worker_health_lock:
            for name, value in self._worker_health.items():
                recorded[name] = dict(value)
        workers: Dict[str, Any] = {}
        for name, thread in watched.items():
            item = recorded.get(name, {})
            item["alive"] = bool(thread and thread.is_alive())
            item["started"] = thread is not None
            workers[name] = item
        clip_counts: Dict[str, int] = {}
        try:
            with connect_database(self.db_path) as conn:
                for status, count in conn.execute(
                    "SELECT status, COUNT(*) FROM social_clip_posts GROUP BY status"
                ).fetchall():
                    clip_counts[str(status)] = int(count)
        except Exception:
            clip_counts = {}
        return {
            "generated_at": self._utc_stamp(),
            "workers": workers,
            "amplification": {
                "settings": self.content_amplification.autopublish_settings(),
                "queue": self.content_amplification.publish_status(),
            },
            "social_studio": {"post_status_counts": clip_counts},
            "bundle_social_configured": self._bundle_social_client() is not None,
            "buffer_social_configured": self._buffer_social_client() is not None,
        }

    def get_growth_intelligence(self) -> Dict[str, Any]:
        return self.growth_intelligence.dashboard()

    def ensure_growth_experiments(self, *, actor: str = "growth-automation") -> Dict[str, Any]:
        """Ensure the live social experiments are recorded as governed hypotheses."""
        today = datetime.now(timezone.utc).date()
        ends = today + timedelta(days=14)
        specs = (
            {
                "name": "Carousel copy style: editorial vs curiosity",
                "hypothesis": "Curiosity-led cover hooks produce more unique landing clicks and engagement per reach than editorial hooks.",
                "primary_metric": "conversion_rate_pct",
                "control_label": "editorial",
                "treatment_label": "curiosity",
                "actor": actor,
                "correlation_id": "social-pack-copy-v1",
            },
            {
                "name": "Carousel cover art: framed vs immersive",
                "hypothesis": "Immersive full-bleed cover art produces more unique landing clicks and engagement per reach than framed hero covers.",
                "primary_metric": "conversion_rate_pct",
                "control_label": "framed",
                "treatment_label": "immersive",
                "actor": actor,
                "correlation_id": "social-pack-art-v1",
            },
            {
                "name": "Publishing window: evening vs morning",
                "hypothesis": "Evening US publishing (about 00:05 UTC) produces more unique landing clicks and engagement than morning US publishing (about 13:00 UTC).",
                "primary_metric": "conversion_rate_pct",
                "control_label": "evening",
                "treatment_label": "morning",
                "actor": actor,
                "correlation_id": "social-pack-timing-v1",
            },
        )
        created = 0
        saved: list[dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            for spec in specs:
                existing = conn.execute(
                    "SELECT * FROM growth_experiments WHERE name = ? ORDER BY id DESC LIMIT 1",
                    (spec["name"],),
                ).fetchone()
                if existing:
                    saved.append(dict(existing))
                    continue
                cursor = conn.execute(
                    """INSERT INTO growth_experiments
                       (name, hypothesis, primary_metric, control_label, treatment_label,
                        status, starts_on, ends_on, actor, correlation_id)
                       VALUES (?, ?, ?, ?, ?, 'running', ?, ?, ?, ?)""",
                    (
                        spec["name"], spec["hypothesis"], spec["primary_metric"],
                        spec["control_label"], spec["treatment_label"],
                        today.isoformat(), ends.isoformat(), spec["actor"], spec["correlation_id"],
                    ),
                )
                created += 1
                row = conn.execute(
                    "SELECT * FROM growth_experiments WHERE id = ?", (int(cursor.lastrowid),)
                ).fetchone()
                saved.append(dict(row))
            conn.commit()
        return {"created": created, "experiments": saved, "actor": actor}

    def list_amplification_opportunities(self, *, limit: int = 8, public_base_url: str = "") -> Dict[str, Any]:
        """Return human-reviewable amplification opportunities from verified reach evidence."""
        result = self.content_amplification.opportunities(limit=limit, public_base_url=public_base_url)
        try:
            status = self.amplification_publish_status()
            result["autopublish"] = status.get("settings") or {}
            result["publishing_configured"] = bool((status.get("settings") or {}).get("publishing_configured"))
            result["buffer_social"] = status.get("buffer_social") or {}
        except Exception:
            pass
        return result

    def amplification_publish_status(self) -> Dict[str, Any]:
        """Return auto-publish settings and queue state for operators."""
        settings = self.content_amplification.autopublish_settings()
        direct_platforms = sorted({
            str(account.get("platform") or "")
            for account in self.social_accounts.list()
            if account.get("status") == "connected"
            and account.get("platform") in DIRECT_PUBLISH_PLATFORMS
        })
        buffer_status = self.buffer_publish_status()
        buffer_platforms = sorted((buffer_status.get("channels") or {}).keys())
        settings["direct_platforms"] = direct_platforms
        settings["buffer_platforms"] = buffer_platforms
        settings["publishing_configured"] = bool(
            settings.get("publishing_configured") or direct_platforms or buffer_platforms
        )
        client = self._bundle_social_client()
        channels: Dict[str, Any] = {}
        if client:
            try:
                channels = {
                    platform: {
                        "username": account.get("username"),
                        "display_name": account.get("displayName"),
                    }
                    for platform, account in client.accounts().items()
                    if account
                }
            except BundleSocialError as exc:
                channels = {"error": str(exc)}
        return {
            "settings": settings,
            "queue": self.content_amplification.publish_status(),
            "bundle_social": {"configured": bool(client), "channels": channels},
            "buffer_social": buffer_status,
        }

    def amplification_failed_posts(self, *, limit: int = 100) -> Dict[str, Any]:
        """Return failed posts with retry guidance plus externally blocked posts."""
        bounded = max(1, min(500, int(limit)))
        posts = self.content_amplification.list_failed_posts(limit=bounded)
        blocked = self.content_amplification.list_blocked_posts(limit=bounded)
        return {
            "posts": posts,
            "count": len(posts),
            "retryable": sum(1 for post in posts if post.get("retryable")),
            "blocked": blocked,
            "blocked_count": len(blocked),
        }

    def retry_failed_amplification_posts(
        self,
        *,
        post_ids: Optional[list[int]] = None,
        platforms: Optional[list[str]] = None,
        actor: str = "",
    ) -> Dict[str, Any]:
        """Requeue selected failed posts (or every failed post) for publishing."""
        result = self.content_amplification.retry_failed_posts(
            post_ids=post_ids, platforms=platforms
        )
        logger.info(
            "Amplification failed-post retry requested by %s: requeued=%s cancelled=%s skipped=%s",
            actor or "operator",
            result.get("counts", {}).get("requeued", 0),
            result.get("counts", {}).get("cancelled", 0),
            result.get("counts", {}).get("skipped", 0),
        )
        return result

    def requeue_missed_amplification_posts(self, *, actor: str = "") -> Dict[str, Any]:
        """Requeue every failed post and stale held/step-up post."""
        result = self.content_amplification.requeue_missed_posts()
        logger.info(
            "Amplification missed-post requeue requested by %s: requeued=%s cancelled=%s blocked=%s",
            actor or "operator",
            result.get("counts", {}).get("requeued", 0),
            result.get("counts", {}).get("cancelled", 0),
            result.get("counts", {}).get("requeued_blocked", 0),
        )
        return result

    def _bundle_social_client(self) -> Optional[BundleSocialClient]:
        enabled = os.environ.get("MIRROR_TALK_BUNDLE_SOCIAL_ENABLED", "true").strip().lower()
        if enabled in {"0", "false", "no", "off", "disabled"}:
            return None
        key = os.environ.get("BUNDLE_SOCIAL_API_KEY", "").strip()
        team_id = os.environ.get("BUNDLE_SOCIAL_TEAM_ID", "").strip()
        if not key or not team_id:
            return None
        return BundleSocialClient(key, team_id)

    def _buffer_social_client(self) -> Optional[BufferPublisher]:
        if not BufferPublisher.enabled():
            return None
        try:
            app = self.provider_apps.get("buffer")
        except Exception:
            app = None
        try:
            return buffer_social_client_from_provider_app(app)
        except PublisherError:
            return None

    def buffer_publish_status(self) -> Dict[str, Any]:
        client = self._buffer_social_client()
        if not client:
            return {"configured": False, "channels": {}, "error": ""}
        try:
            verified = client.verify()
        except PublisherError as exc:
            return {"configured": True, "channels": {}, "error": str(exc)[:240]}
        return {
            "configured": True,
            "organization_id": verified.get("organization_id", ""),
            "channels": verified.get("platforms") or {},
            "error": "",
        }

    def _amplification_webhook_slides(
        self, episode_id: int, platform: str, base_url: str, *, ttl_seconds: int = 24 * 60 * 60
    ) -> list[Dict[str, Any]]:
        """Slide metadata with signed public image URLs when a media key exists."""
        manifest = self.content_amplification.carousel_manifest(int(episode_id), str(platform))
        slides: list[Dict[str, Any]] = []
        for slide in manifest["slides"]:
            item = dict(slide)
            try:
                path = self.social_media.signed_carousel_path(
                    int(episode_id), str(platform), int(slide["index"]), ttl_seconds=ttl_seconds
                )
                item["image_url"] = f"{base_url}{path}"
            except PublisherError:
                pass
            slides.append(item)
        return slides

    def _connected_first_party_accounts(self, platform: str) -> list[Dict[str, Any]]:
        """Return every connected account and decrypted credentials for one platform."""
        accounts = [
            account for account in self.social_accounts.list()
            if account["platform"] == platform and account["status"] == "connected"
        ]

        def brand_rank(account: Dict[str, Any]) -> tuple:
            text = f"{account.get('account_label', '')} {account.get('username', '')}".casefold().replace(" ", "")
            return (0 if "mirrortalk" in text else 1, str(account.get("account_label") or ""))

        accounts.sort(key=brand_rank)
        connected: list[Dict[str, Any]] = []
        for account in accounts:
            try:
                credentials = self.social_accounts.credentials(int(account["id"]))
            except Exception:
                continue
            connected.append({
                "id": int(account["id"]),
                "account_label": str(account.get("account_label") or ""),
                "username": str(account.get("username") or ""),
                "credentials": credentials,
            })
        return connected

    def _first_party_account_credentials(self, platform: str) -> Optional[Dict[str, Any]]:
        """Return decrypted first-party credentials for a connected platform."""
        connected = self._connected_first_party_accounts(platform)
        return connected[0]["credentials"] if connected else None

    def _first_party_bluesky_credentials(self) -> Optional[Dict[str, Any]]:
        """Return decrypted first-party Bluesky credentials when connected."""
        return self._first_party_account_credentials("bluesky")

    def _render_platform_short_video(
        self, episode_id: int, platform: str, slides: list[Dict[str, Any]]
    ) -> bytes:
        """Render and cache the animated vertical Short video once per unique artwork set."""
        video_size = tuple(media_pack(platform).get("video_size") or (1080, 1920))
        digest = hashlib.sha256()
        digest.update(f"{platform}:{video_size[0]}x{video_size[1]}:short-v1".encode("utf-8"))
        for slide in slides:
            png = slide.get("png") or b""
            digest.update(len(png).to_bytes(8, "big"))
            digest.update(bytes(png))
        cache_key = digest.hexdigest()[:24]
        cache_base = Path(
            os.environ.get("MIRROR_TALK_SHORT_VIDEO_CACHE_DIR", "").strip()
            or (Path(self.db_path).parent / "short_video_cache")
        )
        db_scope = hashlib.sha256(str(Path(self.db_path).resolve()).encode("utf-8")).hexdigest()[:16]
        cache_root = cache_base / db_scope
        cache_path = cache_root / f"{platform}-{video_size[0]}x{video_size[1]}-{cache_key}.mp4"
        try:
            if cache_path.is_file() and cache_path.stat().st_size > 0:
                return cache_path.read_bytes()
        except OSError:
            pass
        video = render_pack_short(slides, size=video_size)
        try:
            cache_root.mkdir(parents=True, exist_ok=True)
            temporary = cache_root / f".{cache_path.stem}.{os.getpid()}.{id(slides)}.part"
            temporary.write_bytes(video)
            temporary.replace(cache_path)
            cached = sorted(
                cache_root.glob("*.mp4"), key=lambda item: item.stat().st_mtime, reverse=True
            )
            for old in cached[200:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass
        return video

    def _direct_social_publish_text(
        self,
        episode_id: int,
        platform: str,
        body: str,
        credentials: Dict[str, Any],
        *,
        actor: str,
        only_account_ids: Optional[set[int]] = None,
    ) -> Dict[str, Any]:
        """Publish a text-only conversation starter without rendering artwork."""
        platform = str(platform or "").strip().lower()
        body = fit_platform_text(platform, clean_post_text(body))
        if not body:
            raise ValueError("A caption is required before publishing.")
        connected = self._connected_first_party_accounts(platform)
        targets = connected[:1] if connected else [{
            "id": None, "account_label": "", "username": "",
            "credentials": credentials,
        }]
        if only_account_ids is not None:
            targets = [
                target for target in targets
                if target.get("id") in {int(value) for value in only_account_ids}
            ]
            if not targets:
                raise PublisherError(
                    f"The connected {platform} account is no longer available; reconnect it to retry."
                )
        deliveries: list[Dict[str, Any]] = []
        successes: list[Dict[str, Any]] = []
        for target in targets:
            creds = target["credentials"]
            try:
                if platform == "threads":
                    result = ThreadsPublisher(creds).publish_text(text=body)
                elif platform == "bluesky":
                    result = BlueskyPublisher(creds).publish(text=body)
                elif platform == "facebook":
                    result = FacebookPublisher(creds).publish_text(text=body)
                elif platform == "linkedin":
                    result = LinkedInPublisher(creds).publish_text(text=body)
                elif platform == "mastodon":
                    result = MastodonPublisher(creds).publish_images(text=body, images=[], alt_texts=[])
                elif platform == "telegram":
                    result = TelegramPublisher(creds).publish_images(text=body, images=[], alt_texts=[])
                elif platform == "discord":
                    result = DiscordPublisher(creds).publish_images(text=body, images=[], alt_texts=[])
                else:
                    raise PublisherError(f"{platform} does not support text-only auto-posts.")
                delivery = {
                    "account_id": target.get("id"),
                    "platform": platform,
                    "account_label": str(target.get("account_label") or ""),
                    "provider": str(result.get("provider") or platform),
                    "provider_post_id": str(result.get("provider_post_id") or ""),
                    "provider_permalink": str(result.get("provider_permalink") or ""),
                    "status": "posted",
                    "error": "",
                }
                deliveries.append(delivery)
                successes.append(delivery)
            except (PublisherError, ValueError) as exc:
                deliveries.append({
                    "account_id": target.get("id"),
                    "platform": platform,
                    "account_label": str(target.get("account_label") or ""),
                    "provider": platform,
                    "provider_post_id": "",
                    "provider_permalink": "",
                    "status": "failed",
                    "error": str(exc)[:500],
                })
        if not successes:
            if len(deliveries) == 1:
                raise PublisherError(deliveries[0]["error"])
            raise PublisherError(
                f"All {platform} accounts failed: "
                + "; ".join(f"{item['account_label'] or 'account'}: {item['error']}" for item in deliveries)
            )
        primary = successes[0]
        return {
            "provider": platform,
            "provider_post_id": primary["provider_post_id"],
            "provider_permalink": primary["provider_permalink"],
            "deliveries": deliveries,
        }

    def _direct_social_publish(
        self,
        episode_id: int,
        platform: str,
        body: str,
        credentials: Dict[str, Any],
        *,
        actor: str,
        experiment: Optional[Dict[str, Any]] = None,
        only_account_ids: Optional[set[int]] = None,
        content_format: str = "",
    ) -> Dict[str, Any]:
        """Publish artwork through every connected target account for the platform."""
        if str(content_format or "").strip().lower() in {"text_starter", "text_cta"}:
            return self._direct_social_publish_text(
                episode_id, platform, body, credentials, actor=actor,
                only_account_ids=only_account_ids,
            )
        artwork_platform = "instagram" if platform in {"wordpress", "youtube"} else platform
        slides = self.content_amplification.publish_slides(
            episode_id, artwork_platform, experiment=experiment
        )
        body = validate_publish_payload(platform, body, slides)
        alt_texts = [slide["alt_text"] for slide in slides]
        connected = self._connected_first_party_accounts(platform)
        if platform in {"youtube", "instagram"} and connected:
            targets = connected
        elif connected:
            targets = connected[:1]
        else:
            targets = [{
                "id": None, "account_label": "", "username": "",
                "credentials": credentials,
            }]
        if only_account_ids is not None:
            targets = [
                target for target in targets
                if target.get("id") in {int(value) for value in only_account_ids}
            ]
            if not targets:
                raise PublisherError(
                    f"The connected {platform} account is no longer available; reconnect it to retry."
                )

        record = self.content_amplification.episode_record(episode_id) or {}
        guest_raw = str(record.get("guest_name") or "").strip()

        def publish_title(limit: int = 200, prefer_episode_title: bool = False) -> str:
            if not prefer_episode_title:
                first_line = plain_line((body or "").splitlines()[0] if body else "")
                if first_line and not is_name_only_title(first_line, guest_raw):
                    return first_line[:limit].rstrip() or "Mirror Talk"
            for field_name in ("published_title", "episode_title", "working_title"):
                candidate = plain_line(clean_episode_title(record.get(field_name) or "", guest_raw))
                if candidate:
                    return candidate[:limit].rstrip() or "Mirror Talk"
            return "Mirror Talk"

        if platform in {"instagram", "threads"}:
            # Meta's image crawler abandons slow URLs. Write the already-rendered
            # JPEG slides to disk before asking Instagram/Threads to download them.
            try:
                self.content_amplification.prime_carousel_slides(
                    episode_id, platform, slides, experiment=experiment,
                )
            except Exception:
                logger.exception("Carousel slide prewarm failed for episode %s", episode_id)

        def instagram_urls() -> list[str]:
            if platform != "instagram":
                return []
            return [
                f"{self._public_base_url()}{self.social_media.signed_carousel_path(episode_id, 'instagram', int(slide['index']), ttl_seconds=24 * 60 * 60, jpeg=True)}"
                for slide in slides
            ]
        youtube_video = b""
        if platform == "youtube":
            youtube_video = self._render_platform_short_video(episode_id, "youtube", slides)
        youtube_app = self.provider_apps.get("youtube") if platform == "youtube" else None
        youtube_title = ""
        if platform == "youtube":
            if not youtube_app:
                raise PublisherError("YouTube app credentials are not configured.")
            youtube_title = publish_title(88)
            if len(youtube_title) > 88:
                youtube_title = youtube_title[:87].rsplit(" ", 1)[0].rstrip(" ,;:—-") + "…"
            youtube_title = f"{youtube_title} #Shorts"

        deliveries: list[Dict[str, Any]] = []
        successes: list[Dict[str, Any]] = []
        for target in targets:
            creds = target["credentials"]
            try:
                if platform == "bluesky":
                    result = BlueskyPublisher(creds).publish_images(
                        text=body, images=[slide["png"] for slide in slides], alt_texts=alt_texts
                    )
                elif platform == "pinterest":
                    title = publish_title()
                    account_id = target.get("id")

                    def save_pinterest(updated: Dict[str, Any], account_id=account_id) -> None:
                        if account_id is not None:
                            self.social_accounts.update_credentials(int(account_id), updated)

                    result = PinterestPublisher(
                        creds,
                        app=self.provider_apps.get("pinterest"),
                        save_credentials=save_pinterest,
                    ).publish_images(
                        text=body,
                        images=[slide["png"] for slide in slides],
                        alt_texts=alt_texts,
                        title=title,
                        link_url=f"{self._public_base_url()}/l/{int(episode_id)}/pinterest",
                    )
                elif platform == "tumblr":
                    account_id = target.get("id")

                    def save_tumblr(updated: Dict[str, Any], account_id=account_id) -> None:
                        if account_id is not None:
                            self.social_accounts.update_credentials(int(account_id), updated)

                    result = TumblrPublisher(
                        creds,
                        app=self.provider_apps.get("tumblr"),
                        save_credentials=save_tumblr,
                    ).publish_images(
                        text=body,
                        images=[slide["png"] for slide in slides],
                        alt_texts=alt_texts,
                    )
                elif platform == "facebook":
                    result = FacebookPublisher(creds).publish_images(
                        images=[slide["png"] for slide in slides], caption=body, alt_texts=alt_texts
                    )
                elif platform == "instagram":
                    result = self._publish_instagram_with_fallback(
                        InstagramPublisher(creds),
                        urls_factory=instagram_urls,
                        caption=body,
                        alt_texts=alt_texts,
                        slides=slides,
                        target=target,
                    )
                elif platform == "threads":
                    urls = [
                        f"{self._public_base_url()}{self.social_media.signed_carousel_path(episode_id, platform, int(slide['index']), ttl_seconds=24 * 60 * 60, jpeg=True)}"
                        for slide in slides
                    ]
                    result = ThreadsPublisher(creds).publish_images(
                        image_urls=urls, caption=body, alt_texts=alt_texts
                    )
                elif platform == "linkedin":
                    result = LinkedInPublisher(creds).publish_images(
                        images=[slide["png"] for slide in slides], caption=body, alt_texts=alt_texts
                    )
                elif platform == "wordpress":
                    title = publish_title()
                    link_url = f"{self._public_base_url()}/l/{int(episode_id)}/wordpress"
                    result = WordPressPublisher(creds).publish_gallery(
                        title=title,
                        body=body,
                        images=[slide["png"] for slide in slides],
                        alt_texts=alt_texts,
                        link_url=link_url,
                    )
                elif platform == "youtube":
                    result = YouTubePublisher(creds, app=youtube_app).upload(
                        video=youtube_video,
                        title=youtube_title,
                        description=body,
                        tags=["Mirror Talk", "Soulful Conversations", "Shorts"],
                    )
                elif platform == "mastodon":
                    result = MastodonPublisher(creds).publish_images(
                        text=body,
                        images=[slide["png"] for slide in slides],
                        alt_texts=alt_texts,
                    )
                elif platform == "reddit":
                    title = publish_title()
                    account_id = target.get("id")

                    def save_reddit(updated: Dict[str, Any], account_id=account_id) -> None:
                        if account_id is not None:
                            self.social_accounts.update_credentials(int(account_id), updated)

                    result = RedditPublisher(
                        creds,
                        app=self.provider_apps.get("reddit"),
                        save_credentials=save_reddit,
                    ).publish_images(
                        text=body,
                        title=title,
                        link_url=f"{self._public_base_url()}/l/{int(episode_id)}/reddit",
                    )
                elif platform == "telegram":
                    result = TelegramPublisher(creds).publish_images(
                        text=body,
                        images=[slide["png"] for slide in slides],
                        alt_texts=alt_texts,
                    )
                elif platform == "discord":
                    result = DiscordPublisher(creds).publish_images(
                        text=body,
                        images=[slide["png"] for slide in slides],
                        alt_texts=alt_texts,
                    )
                elif platform == "medium":
                    title = publish_title()
                    result = MediumPublisher(creds).publish_images(
                        text=body,
                        title=title,
                        images=[slide["png"] for slide in slides],
                        alt_texts=alt_texts,
                    )
                elif platform == "substack":
                    title = publish_title(prefer_episode_title=True)
                    subtitle = plain_line(str(record.get("copy_hook") or ""))
                    if not subtitle:
                        first_paragraph = plain_line((body or "").split("\n\n", 1)[0])
                        subtitle = re.split(r"(?<=[.!?])\s+", first_paragraph, maxsplit=1)[0]
                    if len(subtitle) > 180:
                        subtitle = subtitle[:179].rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "…"
                    cover_art = self.content_amplification.episode_cover_art_bytes(episode_id)
                    if cover_art:
                        substack_images = [cover_art]
                        substack_alts = [f"Mirror Talk episode cover art for {title}"]
                    else:
                        substack_images = [slide["png"] for slide in slides]
                        substack_alts = alt_texts
                    result = SubstackPublisher(creds).publish_images(
                        text=body,
                        title=title,
                        subtitle=subtitle,
                        images=substack_images,
                        alt_texts=substack_alts,
                        link_url=f"{self._public_base_url()}/l/{int(episode_id)}/substack",
                    )
                elif platform == "flipboard":
                    title = publish_title()
                    flipboard_url = str(
                        record.get("public_episode_url")
                        or record.get("show_notes_url")
                        or f"{self._public_base_url()}/l/{int(episode_id)}/flipboard"
                    ).strip()
                    result = FlipboardPublisher(creds).publish_images(
                        text=body,
                        title=title,
                        link_url=flipboard_url,
                    )
                else:
                    raise PublisherError("This platform has no direct image publisher.")
                delivery = {
                    "account_id": target.get("id"),
                    "platform": platform,
                    "account_label": str(target.get("account_label") or ""),
                    "provider": str(result.get("provider") or platform),
                    "provider_post_id": str(result.get("provider_post_id") or ""),
                    "provider_permalink": str(result.get("provider_permalink") or ""),
                    "status": "posted",
                    "error": "",
                }
                deliveries.append(delivery)
                successes.append(delivery)
            except (PublisherError, ValueError) as exc:
                deliveries.append({
                    "account_id": target.get("id"),
                    "platform": platform,
                    "account_label": str(target.get("account_label") or ""),
                    "provider": platform,
                    "provider_post_id": "",
                    "provider_permalink": "",
                    "status": "failed",
                    "error": str(exc)[:500],
                })
        if not successes:
            if len(deliveries) == 1:
                raise PublisherError(deliveries[0]["error"])
            raise PublisherError(
                f"All {platform} accounts failed: "
                + "; ".join(f"{item['account_label'] or 'account'}: {item['error']}" for item in deliveries)
            )
        primary = successes[0]
        return {
            "provider": platform,
            "provider_post_id": primary["provider_post_id"],
            "provider_permalink": primary["provider_permalink"],
            "deliveries": deliveries,
        }

    def publish_amplification_draft(
        self, episode_id: int, platform: str, text: str, *, actor: str, variant: str = ""
    ) -> Dict[str, Any]:
        """Publish one human-approved draft through Bundle.social or the configured webhook."""
        record = self.content_amplification.episode_record(episode_id)
        if not record:
            raise WebInterfaceError("Episode not found.")
        normalized = _normalize_text(platform).lower()
        if normalized not in DIRECT_PUBLISH_PLATFORMS.union({"tiktok", "x"}):
            raise WebInterfaceError("This channel is not enabled for auto-publishing.")
        body = fit_platform_text(normalized, clean_post_text(text))
        if not body or len(body) > 12000:
            raise WebInterfaceError("A complete draft is required before publishing.")
        title = plain_line(
            record.get("published_title")
            or record.get("episode_title")
            or "Mirror Talk"
        ) or "Mirror Talk"
        reference_key = f"manual-amplify:{episode_id}:{normalized}:{date.today().isoformat()}"
        safe_variant = re.sub(r"[^a-zA-Z0-9_-]+", "-", plain_line(variant)).strip("-")[:24]
        if safe_variant:
            reference_key = f"{reference_key}:{safe_variant}"
        buffer_override_client = None
        if normalized in {"pinterest", "substack"}:
            candidate = self._buffer_social_client()
            if candidate is not None:
                try:
                    if normalized in candidate.channel_platforms():
                        buffer_override_client = candidate
                except PublisherError:
                    buffer_override_client = None
        if normalized in DIRECT_PUBLISH_PLATFORMS and buffer_override_client is None:
            credentials = self._first_party_account_credentials(normalized)
            if credentials:
                try:
                    result = self._direct_social_publish(
                        episode_id, normalized, body, credentials, actor=actor
                    )
                except (PublisherError, ValueError) as exc:
                    raise WebInterfaceError(str(exc)) from exc
                try:
                    root_post_id = self.content_amplification.record_external_post(
                        episode_id=episode_id,
                        platform=normalized,
                        text=body,
                        idempotency_key=reference_key,
                        provider=normalized,
                        provider_status="POSTED",
                        provider_post_id=result["provider_post_id"],
                        provider_permalink=result["provider_permalink"],
                    )
                    if root_post_id and result.get("deliveries"):
                        self.content_amplification.record_post_deliveries(
                            root_post_id, result["deliveries"]
                        )
                except Exception:
                    logger.warning("Published %s post could not be added to engagement tracking", normalized)
                return {
                    "status": "posted",
                    "provider": normalized,
                    "platform": normalized,
                    "post": {
                        "id": result["provider_post_id"],
                        "status": "POSTED",
                        "externalData": {normalized.upper(): {
                            "id": result["provider_post_id"],
                            "permalink": result["provider_permalink"],
                        }},
                    },
                }
        buffer_client = buffer_override_client or self._buffer_social_client()
        if buffer_client and normalized in {"tiktok", "x", "linkedin", "pinterest", "substack"}:
            try:
                if normalized not in buffer_client.channel_platforms():
                    raise PublisherError(
                        "Connect the Mirror Talk LinkedIn Company Page in Buffer before publishing."
                        if normalized == "linkedin" else
                        f"Connect the Mirror Talk {normalized.upper()} channel in Buffer before publishing."
                    )
                slides = self.content_amplification.publish_slides(
                    episode_id, "youtube" if normalized == "tiktok" else normalized
                )
                body = validate_publish_payload(normalized, body, slides)
                if normalized == "tiktok":
                    video = self._render_platform_short_video(episode_id, normalized, slides)
                    result = buffer_client.create_post(normalized, body, videos=[video])
                elif normalized == "pinterest":
                    result = buffer_client.create_post(
                        normalized,
                        body,
                        images=[slide["png"] for slide in slides],
                        title=title[:100],
                        link_url=f"{self._public_base_url()}/l/{int(episode_id)}/pinterest",
                    )
                elif normalized == "substack":
                    cover_art = self.content_amplification.episode_cover_art_bytes(int(episode_id))
                    result = buffer_client.create_post(
                        normalized,
                        body,
                        images=[cover_art] if cover_art else [slide["png"] for slide in slides],
                    )
                else:
                    result = buffer_client.create_post(
                        normalized,
                        body,
                        images=[slide["png"] for slide in slides],
                    )
            except (PublisherError, ValueError) as exc:
                raise WebInterfaceError(str(exc)) from exc
            try:
                self.content_amplification.record_external_post(
                    episode_id=episode_id,
                    platform=normalized,
                    text=body,
                    idempotency_key=reference_key,
                    provider="buffer",
                    provider_status=str(result.get("provider_status") or "SCHEDULED"),
                    provider_post_id=str(result.get("provider_post_id") or ""),
                    provider_permalink=str(result.get("provider_permalink") or ""),
                )
            except Exception:
                logger.warning("Buffer post could not be added to tracking")
            return {
                "status": "posted",
                "provider": "buffer",
                "platform": normalized,
                "post": {
                    "id": result.get("provider_post_id", ""),
                    "status": result.get("provider_status", "SCHEDULED"),
                    "externalData": {"BUFFER": {"id": result.get("provider_post_id", ""),
                                               "due_at": result.get("due_at", "")}},
                },
            }
        client = self._bundle_social_client()
        if client:
            allowed, reason = self.content_amplification.bundle_platform_allowed(normalized)
            if not allowed:
                raise WebInterfaceError(reason)
            try:
                slides = self.content_amplification.publish_slides(episode_id, normalized)
                images = [slide["png"] for slide in slides]
                alt_texts = [slide["alt_text"] for slide in slides]
                result = client.create_post(
                    normalized,
                    body,
                    reference_key=reference_key,
                    title=title,
                    images=images,
                    alt_texts=alt_texts,
                )
            except BundleSocialError as exc:
                if self.content_amplification.is_bundle_quota_error(exc):
                    self.content_amplification.record_bundle_exhausted(str(exc))
                raise WebInterfaceError(str(exc)) from exc
            except ValueError as exc:
                raise WebInterfaceError(str(exc)) from exc
            self.content_amplification.record_bundle_usage()
            provider_post = result.get("post") or {}
            try:
                self.content_amplification.record_external_post(
                    episode_id=episode_id,
                    platform=normalized,
                    text=body,
                    idempotency_key=reference_key,
                    provider="bundle.social",
                    provider_status=str(provider_post.get("status") or result.get("status") or ""),
                    provider_post_id=str(provider_post.get("id") or ""),
                    provider_permalink=client.permalink_for(provider_post, normalized),
                )
            except Exception:
                logger.warning("Published post could not be added to engagement tracking")
            return {
                "status": result.get("status"),
                "provider": "bundle.social",
                "platform": normalized,
                "post": result.get("post"),
            }
        webhook_url = os.environ.get("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", "").strip()
        if not webhook_url:
            raise WebInterfaceError(
                "No publishing connector is configured. Add Bundle.social credentials or MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL."
            )
        headers = {"Content-Type": "application/json"}
        token = os.environ.get("MIRROR_TALK_AMPLIFICATION_WEBHOOK_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        tracked_link = (
            f"{self._public_base_url()}/r/amplify?"
            + urlencode({
                "episode": episode_id, "platform": normalized,
                "campaign": f"amplify_episode_{episode_id}", "landing": "1",
            })
        )
        try:
            slide_payloads = self._amplification_webhook_slides(
                episode_id, normalized, self._public_base_url()
            )
            response = requests.post(
                webhook_url,
                headers=headers,
                json={
                    "episode_id": episode_id,
                    "title": title,
                    "guest_name": plain_line(record.get("guest_name")),
                    "platform": normalized,
                    "campaign": f"amplify_episode_{episode_id}",
                    "text": body,
                    "tracked_link": tracked_link,
                    "idempotency_key": reference_key,
                    "requires_human_approval": False,
                    "autonomous_policy_gate": True,
                    "slide_count": len(slide_payloads),
                    "image_urls": [slide["image_url"] for slide in slide_payloads if slide.get("image_url")],
                    "slides": slide_payloads,
                },
                timeout=15,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            logger.warning("Amplification publishing webhook failed for episode %s", episode_id)
            raise WebInterfaceError(
                "The publishing webhook could not accept this draft. Nothing was published."
            ) from exc
        return {"status": "accepted_by_webhook", "provider": "webhook", "platform": normalized}

    @staticmethod
    def _public_base_url() -> str:
        return (
            os.environ.get("MIRROR_TALK_PUBLIC_URL", "").strip().rstrip("/")
            or "https://go.mirrortalkpodcast.com"
        )

    def start_amplification_publish_worker(self, *, interval_seconds: float = 300.0) -> None:
        """Process the approved amplification queue when auto-publish is explicitly enabled."""
        settings = self.content_amplification.autopublish_settings()
        if not settings.get("enabled"):
            return
        if not settings.get("publishing_configured"):
            logger.warning(
                "Amplification auto-publish is enabled without Bundle/webhook; "
                "the worker will use connected first-party accounts when available"
            )
        if self._amplification_worker_thread and self._amplification_worker_thread.is_alive():
            return
        self._amplification_worker_stop = Event()
        webhook_url = os.environ.get("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", "").strip()
        webhook_token = os.environ.get("MIRROR_TALK_AMPLIFICATION_WEBHOOK_TOKEN", "").strip()
        bundle_client = self._bundle_social_client()
        public_base_url = (
            os.environ.get("MIRROR_TALK_PUBLIC_URL", "").strip().rstrip("/")
            or "https://go.mirrortalkpodcast.com"
        )

        def run() -> None:
            assert self._amplification_worker_stop is not None
            while not self._amplification_worker_stop.is_set():
                cycle_started = self._utc_stamp()
                cycle_error = ""
                try:
                    current = self.content_amplification.autopublish_settings()
                    try:
                        self.content_amplification.refresh_public_links(public_base_url)
                    except Exception:
                        logger.exception("Amplification public link refresh failed")
                    try:
                        self.content_amplification.recover_stale_sending_posts(limit=50)
                    except Exception:
                        logger.exception("Stale amplification publishing recovery failed")
                    connected_direct = {
                        str(account.get("platform") or "")
                        for account in self.social_accounts.list()
                        if account.get("status") == "connected"
                        and account.get("platform") in DIRECT_PUBLISH_PLATFORMS
                    }
                    for connected_platform in connected_direct:
                        self.content_amplification.release_holds(connected_platform)
                    if "linkedin" in connected_direct:
                        self.social_studio.release_holds("linkedin")
                    direct_allowed = bool(connected_direct.intersection(current.get("allowed_platforms") or []))
                    buffer_client = self._buffer_social_client()
                    buffer_platforms: set[str] = set()
                    buffer_error = ""
                    if buffer_client and set(getattr(buffer_client, "platforms", []) or ["tiktok", "x", "linkedin"]).intersection(current.get("allowed_platforms") or []):
                        try:
                            buffer_platforms = set(buffer_client.channel_platforms())
                        except PublisherError as exc:
                            buffer_error = str(exc)
                            buffer_platforms = set()
                        for buffer_platform in buffer_platforms:
                            self.content_amplification.release_holds(buffer_platform)
                            if buffer_platform == "substack":
                                self.content_amplification.release_step_up_holds(buffer_platform)
                    buffer_allowed = bool(buffer_platforms.intersection(current.get("allowed_platforms") or []))
                    if current.get("enabled") and (
                        current.get("publishing_configured") or direct_allowed or buffer_allowed
                    ):
                        opportunities = self.content_amplification.opportunities(
                            limit=200, public_base_url=public_base_url
                        )
                        publish_platforms: list[str] = []
                        for platform in current.get("allowed_platforms") or []:
                            if self._first_party_account_credentials(platform):
                                publish_platforms.append(platform)
                            elif platform in buffer_platforms:
                                publish_platforms.append(platform)
                            elif bundle_client:
                                allowed, _reason = self.content_amplification.bundle_platform_allowed(platform)
                                if allowed:
                                    publish_platforms.append(platform)
                            elif webhook_url:
                                publish_platforms.append(platform)
                        self.content_amplification.queue_auto_publish(
                            opportunities.get("opportunities") or [],
                            allowed_platforms=publish_platforms,
                            min_score=int(current.get("min_score") or 85),
                            daily_limit=int(current.get("daily_limit") or 1),
                            pack_mode=bool(current.get("pack_mode", True)),
                            cooldown_days=int(current.get("cooldown_days") or 30),
                        )
                        for post in self.content_amplification.claim_due_posts(limit=10):
                            attempts = int(post.get("attempts") or 0) + 1
                            provider = ""
                            provider_status = ""
                            provider_post_id = ""
                            provider_permalink = ""
                            platform = str(post.get("platform") or "").lower()
                            if platform == "wordpress" and os.environ.get(
                                "MIRROR_TALK_AMPLIFICATION_ENABLE_WORDPRESS_PROMO", "true"
                            ).strip().lower() in {"0", "false", "no", "off"}:
                                self.content_amplification.hold_post(
                                    int(post["id"]),
                                    error="WordPress promo auto-publishing is disabled by the operator kill switch.",
                                    retry_minutes=1440,
                                )
                                continue
                            has_buffer = bool(buffer_client and platform in buffer_platforms)
                            direct_credentials = (
                                self._first_party_account_credentials(platform)
                                if platform in DIRECT_PUBLISH_PLATFORMS
                                and not (platform in {"pinterest", "substack"} and has_buffer)
                                else None
                            )
                            if platform == "linkedin" and not direct_credentials and not has_buffer:
                                hold_error = (
                                    f"Holding LinkedIn post: {buffer_error}"
                                    if buffer_client and buffer_error
                                    else (
                                        "Holding LinkedIn post until the Mirror Talk LinkedIn Company "
                                        "Page is connected in Buffer."
                                        if buffer_client else
                                        "Holding LinkedIn post until its publishing account is connected."
                                    )
                                )
                                self.content_amplification.hold_post(
                                    int(post["id"]),
                                    error=hold_error,
                                    retry_minutes=60,
                                )
                                continue
                            if (
                                not direct_credentials
                                and not has_buffer
                                and not bundle_client
                                and not webhook_url
                            ):
                                if platform in {"tiktok", "x", "linkedin"} and buffer_error:
                                    hold_error = f"Holding {platform.upper()} post: {buffer_error}"
                                elif platform in {"tiktok", "x", "linkedin"} and buffer_client:
                                    target_name = (
                                        "Mirror Talk LinkedIn Company Page"
                                        if platform == "linkedin" else platform.upper()
                                    )
                                    hold_error = (
                                        f"Holding {platform.upper()} post until the {target_name} "
                                        "channel is connected in Buffer."
                                    )
                                else:
                                    hold_error = (
                                        f"Holding {platform} post until its publishing account is "
                                        "connected in Social Studio."
                                    )
                                self.content_amplification.hold_post(
                                    int(post["id"]),
                                    error=hold_error,
                                    retry_minutes=60,
                                )
                                continue
                            experiment = {
                                "copy_arm": str(post.get("copy_arm") or ""),
                                "art_arm": str(post.get("art_arm") or ""),
                                "timing_arm": str(post.get("timing_arm") or ""),
                                "cta_arm": str(post.get("cta_arm") or ""),
                            }
                            content_format = str(post.get("format") or "").strip().lower()
                            text_format = content_format in {"text_starter", "text_cta"}
                            try:
                                caption = fit_platform_text(platform, str(post["text"]))
                                if direct_credentials:
                                    result = self._direct_social_publish(
                                        int(post["episode_id"]),
                                        platform,
                                        caption,
                                        direct_credentials,
                                        actor="amplification-autopublish",
                                        experiment=experiment,
                                        content_format=content_format,
                                    )
                                    provider = platform
                                    provider_status = "POSTED"
                                    provider_post_id = str(result.get("provider_post_id") or "")
                                    provider_permalink = str(result.get("provider_permalink") or "")
                                elif has_buffer:
                                    episode_id = int(post["episode_id"])
                                    if text_format:
                                        if not caption:
                                            raise ValueError("A caption is required before publishing.")
                                        result = buffer_client.create_post(
                                            platform,
                                            caption,
                                            scheduled_for=str(post.get("scheduled_for") or ""),
                                        )
                                    elif platform == "substack":
                                        if not caption:
                                            raise ValueError("A Substack issue needs editorial text.")
                                        cover_art = self.content_amplification.episode_cover_art_bytes(episode_id)
                                        if cover_art:
                                            images = [cover_art]
                                        else:
                                            slides = self.content_amplification.publish_slides(
                                                episode_id, "substack", experiment=experiment,
                                            )
                                            images = [slide["png"] for slide in slides]
                                        result = buffer_client.create_post(
                                            platform,
                                            caption,
                                            images=images,
                                            scheduled_for=str(post.get("scheduled_for") or ""),
                                        )
                                    else:
                                        slides = self.content_amplification.publish_slides(
                                            episode_id,
                                            "youtube" if platform == "tiktok" else platform,
                                            experiment=experiment,
                                        )
                                        caption = validate_publish_payload(platform, caption, slides)
                                        if platform == "tiktok":
                                            video = self._render_platform_short_video(episode_id, platform, slides)
                                            result = buffer_client.create_post(
                                                platform,
                                                caption,
                                                videos=[video],
                                                scheduled_for=str(post.get("scheduled_for") or ""),
                                            )
                                        elif platform == "pinterest":
                                            record = self.content_amplification.episode_record(episode_id) or {}
                                            pin_title = plain_line(
                                                record.get("published_title")
                                                or record.get("episode_title")
                                                or "Mirror Talk"
                                            ) or "Mirror Talk"
                                            result = buffer_client.create_post(
                                                platform,
                                                caption,
                                                images=[slide["png"] for slide in slides],
                                                scheduled_for=str(post.get("scheduled_for") or ""),
                                                title=pin_title[:100],
                                                link_url=f"{self._public_base_url()}/l/{episode_id}/pinterest",
                                            )
                                        else:
                                            result = buffer_client.create_post(
                                                platform,
                                                caption,
                                                images=[slide["png"] for slide in slides],
                                                scheduled_for=str(post.get("scheduled_for") or ""),
                                            )
                                    provider = "buffer"
                                    provider_status = str(result.get("provider_status") or "SCHEDULED")
                                    provider_post_id = str(result.get("provider_post_id") or "")
                                    provider_permalink = str(result.get("provider_permalink") or "")
                                elif bundle_client:
                                    allowed, reason = self.content_amplification.bundle_platform_allowed(platform)
                                    if not allowed:
                                        self.content_amplification.mark_post_failed(
                                            int(post["id"]),
                                            error=reason,
                                            attempts=attempts,
                                            next_attempt_at=None,
                                            terminal=True,
                                            provider_status="QUOTA",
                                        )
                                        continue
                                    record = self.content_amplification.episode_record(int(post["episode_id"])) or {}
                                    title = plain_line(
                                        record.get("published_title")
                                        or record.get("episode_title")
                                        or "Mirror Talk"
                                    ) or "Mirror Talk"
                                    if text_format:
                                        if not caption:
                                            raise ValueError("A caption is required before publishing.")
                                        images = []
                                        alt_texts = []
                                    else:
                                        slides = self.content_amplification.publish_slides(
                                            int(post["episode_id"]), platform, experiment=experiment
                                        )
                                        caption = validate_publish_payload(platform, caption, slides)
                                        images = [slide["png"] for slide in slides]
                                        alt_texts = [slide["alt_text"] for slide in slides]
                                    result = bundle_client.create_post(
                                        platform,
                                        caption,
                                        reference_key=str(post["idempotency_key"]),
                                        title=title,
                                        images=images,
                                        alt_texts=alt_texts,
                                    )
                                    provider = "bundle.social"
                                    provider_post = result.get("post") or {}
                                    provider_status = str(provider_post.get("status") or "")
                                    provider_post_id = str(provider_post.get("id") or "")
                                    provider_permalink = bundle_client.permalink_for(
                                        provider_post, platform
                                    )
                                else:
                                    headers = {"Content-Type": "application/json"}
                                    if webhook_token:
                                        headers["Authorization"] = f"Bearer {webhook_token}"
                                    slide_payloads = [] if text_format else self._amplification_webhook_slides(
                                        int(post["episode_id"]), platform, public_base_url
                                    )
                                    if not caption:
                                        raise ValueError("A caption is required before publishing.")
                                    if not text_format and not slide_payloads:
                                        raise ValueError("No artwork slides could be rendered for this post.")
                                    response = requests.post(
                                        webhook_url,
                                        headers=headers,
                                        json={
                                            "episode_id": int(post["episode_id"]),
                                            "platform": platform,
                                            "campaign": post["campaign"],
                                            "format": content_format,
                                            "text": caption,
                                            "tracked_link": post.get("tracked_link") or "",
                                            "idempotency_key": post["idempotency_key"],
                                            "requires_human_approval": False,
                                            "slide_count": len(slide_payloads),
                                            "image_urls": [slide["image_url"] for slide in slide_payloads if slide.get("image_url")],
                                            "slides": slide_payloads,
                                        },
                                        timeout=15,
                                    )
                                    response.raise_for_status()
                                    provider = "webhook"
                                    provider_status = "accepted"
                            except Exception as exc:
                                if platform == "substack" and self.content_amplification.is_step_up_error(exc):
                                    self.content_amplification.hold_post_for_step_up(
                                        int(post["id"]), error=str(exc)[:500]
                                    )
                                    continue
                                known_error = isinstance(
                                    exc,
                                    (BundleSocialError, PublisherError, requests.RequestException, ValueError),
                                )
                                if not known_error:
                                    logger.exception(
                                        "Unexpected amplification publishing failure for post %s",
                                        post.get("id"),
                                    )
                                bundle_quota_blocked = (
                                    isinstance(exc, BundleSocialError)
                                    and self.content_amplification.is_bundle_quota_error(exc)
                                )
                                error_kind = classify_publish_error(
                                    str(exc),
                                    provider_status="QUOTA" if bundle_quota_blocked else "",
                                )
                                if bundle_quota_blocked:
                                    self.content_amplification.record_bundle_exhausted(str(exc))
                                    error_kind = "quota"
                                retryable = (
                                    known_error
                                    and is_retryable_failure(error_kind)
                                    and not bundle_quota_blocked
                                )
                                terminal = (
                                    not retryable
                                    or attempts >= max_attempts_for_failure(error_kind)
                                )
                                next_attempt = None if terminal else next_retry_at(attempts)
                                self.content_amplification.mark_post_failed(
                                    int(post["id"]),
                                    error=str(exc)[:500],
                                    attempts=attempts,
                                    next_attempt_at=next_attempt,
                                    terminal=terminal,
                                    provider_status=(
                                        "QUOTA" if error_kind == "quota"
                                        else ("ERROR" if terminal else "RETRYING")
                                    ),
                                )
                            else:
                                self.content_amplification.mark_post_sent(
                                    int(post["id"]),
                                    provider=provider,
                                    provider_status=provider_status,
                                    provider_post_id=provider_post_id,
                                    provider_permalink=provider_permalink,
                                )
                                if result.get("deliveries"):
                                    self.content_amplification.record_post_deliveries(
                                        int(post["id"]), result["deliveries"]
                                    )
                                if provider == "bundle.social":
                                    self.content_amplification.record_bundle_usage()
                        for delivery in self.content_amplification.due_failed_deliveries(limit=10):
                            delivery_id = int(delivery["id"])
                            platform = str(delivery.get("platform") or "").lower()
                            try:
                                account_id = int(delivery.get("account_id"))
                            except (TypeError, ValueError):
                                continue
                            attempts = int(delivery.get("attempts") or 0) + 1
                            account = next(
                                (
                                    item for item in self._connected_first_party_accounts(platform)
                                    if item.get("id") == account_id
                                ),
                                None,
                            )
                            if not account:
                                retry_at = (
                                    datetime.now(timezone.utc) + timedelta(minutes=60)
                                ).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
                                self.content_amplification.finish_post_delivery(
                                    delivery_id,
                                    status="failed",
                                    error=(
                                        f"Waiting for the {platform} account to reconnect. "
                                        + str(delivery.get("error") or "")
                                    )[:500],
                                    attempts=int(delivery.get("attempts") or 0),
                                    next_attempt_at=retry_at,
                                )
                                continue
                            try:
                                caption = fit_platform_text(platform, str(delivery.get("post_text") or ""))
                                result = self._direct_social_publish(
                                    int(delivery["episode_id"]),
                                    platform,
                                    caption,
                                    account["credentials"],
                                    actor="amplification-delivery-retry",
                                    experiment={
                                        "copy_arm": str(delivery.get("post_copy_arm") or ""),
                                        "art_arm": str(delivery.get("post_art_arm") or ""),
                                        "timing_arm": str(delivery.get("post_timing_arm") or ""),
                                        "cta_arm": str(delivery.get("post_cta_arm") or ""),
                                    },
                                    only_account_ids={account_id},
                                )
                                matched = next(
                                    (
                                        item for item in result.get("deliveries") or []
                                        if item.get("account_id") == account_id
                                    ),
                                    None,
                                )
                                if matched and str(matched.get("status") or "") == "posted":
                                    self.content_amplification.finish_post_delivery(
                                        delivery_id,
                                        status="posted",
                                        error="",
                                        attempts=attempts,
                                        next_attempt_at=None,
                                        provider_post_id=str(matched.get("provider_post_id") or ""),
                                        provider_permalink=str(matched.get("provider_permalink") or ""),
                                    )
                                else:
                                    raise PublisherError(
                                        str((matched or {}).get("error") or "The account did not confirm delivery.")
                                    )
                            except Exception as exc:
                                error_kind = classify_publish_error(str(exc))
                                retryable = is_retryable_failure(error_kind)
                                terminal = not retryable or attempts >= max_attempts_for_failure(error_kind)
                                self.content_amplification.finish_post_delivery(
                                    delivery_id,
                                    status="skipped" if terminal else "failed",
                                    error=str(exc)[:500],
                                    attempts=attempts,
                                    next_attempt_at=None if terminal else next_retry_at(attempts),
                                )
                        if buffer_client:
                            for row in self.content_amplification.recent_posts_for_reconciliation(limit=12):
                                if str(row.get("provider") or "") != "buffer":
                                    continue
                                post_id = str(row.get("provider_post_id") or "")
                                if not post_id:
                                    continue
                                try:
                                    provider_post = buffer_client.get_post(post_id)
                                except PublisherError:
                                    continue
                                status_value = str(provider_post.get("status") or "").upper()
                                if status_value == "ERROR":
                                    self.content_amplification.update_post_provider(
                                        int(row["id"]), provider_status="ERROR",
                                        error=str(provider_post.get("error") or "Buffer could not publish the post.")[:500],
                                    )
                                elif status_value == "SENT":
                                    self.content_amplification.update_post_provider(
                                        int(row["id"]), provider_status="POSTED",
                                        provider_post_id=post_id,
                                        provider_permalink=str(row.get("provider_permalink") or ""),
                                    )
                                elif status_value:
                                    self.content_amplification.update_post_provider(
                                        int(row["id"]), provider_status=status_value
                                    )
                        if bundle_client:
                            for row in self.content_amplification.recent_posts_for_reconciliation(limit=5):
                                try:
                                    provider_post = bundle_client.get_post(str(row["idempotency_key"]))
                                except BundleSocialError:
                                    continue
                                provider_status = str(provider_post.get("status") or "")
                                if provider_status == "ERROR":
                                    errors = provider_post.get("errors") or {}
                                    self.content_amplification.update_post_provider(
                                        int(row["id"]),
                                        provider_status="ERROR",
                                        error=json.dumps(errors, ensure_ascii=False)[:500],
                                    )
                                elif provider_status == "POSTED":
                                    self.content_amplification.update_post_provider(
                                        int(row["id"]),
                                        provider_status="POSTED",
                                        provider_post_id=str(provider_post.get("id") or ""),
                                        provider_permalink=bundle_client.permalink_for(
                                            provider_post, str(row["platform"])
                                        ),
                                    )
                                elif provider_status:
                                    self.content_amplification.update_post_provider(
                                        int(row["id"]), provider_status=provider_status
                                    )
                except Exception as exc:
                    cycle_error = str(exc)
                    logger.exception("Amplification auto-publish cycle failed")
                self._record_worker_cycle(
                    "amplification_publisher",
                    started_at=cycle_started,
                    ok=not cycle_error,
                    error=cycle_error,
                )
                wait_seconds = max(60.0, float(interval_seconds))
                if "locked" in cycle_error.lower():
                    wait_seconds = min(wait_seconds, 15.0)
                self._amplification_worker_stop.wait(wait_seconds)

        self._amplification_worker_thread = Thread(
            target=run, name="amplification-publisher", daemon=True
        )
        self._amplification_worker_thread.start()

    def stop_amplification_publish_worker(self, *, timeout_seconds: float = 5.0) -> None:
        if self._amplification_worker_stop:
            self._amplification_worker_stop.set()
        if self._amplification_worker_thread and self._amplification_worker_thread.is_alive():
            self._amplification_worker_thread.join(timeout=max(0.0, float(timeout_seconds)))

    def start_social_studio_worker(self, *, interval_seconds: float = 60.0) -> None:
        """Publish due Social Studio clip posts through first-party accounts, Buffer or Bundle.social."""
        client = self._bundle_social_client()
        buffer_client = self._buffer_social_client()
        if not client and not buffer_client and not self.social_accounts.list():
            logger.warning(
                "Social Studio publisher not started: no connected account, Buffer or Bundle.social"
            )
            return
        if self._social_studio_worker_thread and self._social_studio_worker_thread.is_alive():
            return
        self._social_studio_worker_stop = Event()

        def run() -> None:
            assert self._social_studio_worker_stop is not None
            while not self._social_studio_worker_stop.is_set():
                cycle_started = self._utc_stamp()
                cycle_error = ""
                try:
                    self.social_ingest.backfill(actor="autopilot")
                except Exception as exc:
                    cycle_error = str(exc)
                    logger.exception("Social Studio auto-schedule pass failed")
                try:
                    self.social_studio.refresh_public_links(self._service_public_url())
                except Exception:
                    logger.exception("Social Studio public link refresh failed")
                try:
                    self.social_studio.recover_stale_sending_posts(limit=50)
                except Exception:
                    logger.exception("Social Studio stale sending recovery failed")
                try:
                    if self._first_party_account_credentials("linkedin"):
                        self.social_studio.release_holds("linkedin")
                        self.content_amplification.release_holds("linkedin")
                    buffer_platforms: set[str] = set()
                    if buffer_client:
                        try:
                            buffer_platforms = set(buffer_client.channel_platforms())
                        except PublisherError:
                            buffer_platforms = set()
                        for buffer_platform in buffer_platforms:
                            if buffer_platform in {"x", "tiktok", "linkedin"}:
                                self.social_studio.release_holds(buffer_platform)
                    for post in self.social_studio.claim_due_posts(limit=10):
                        attempts = int(post.get("attempts") or 0)
                        platform = str(post.get("platform") or "")
                        if (
                            platform == "linkedin"
                            and not self._first_party_account_credentials("linkedin")
                            and not (buffer_client and "linkedin" in buffer_platforms)
                        ):
                            self.social_studio.hold_post(
                                int(post["id"]),
                                error=(
                                    "Holding LinkedIn post until the Mirror Talk LinkedIn Company Page "
                                    "is connected in Buffer."
                                ),
                                retry_minutes=60,
                            )
                            continue
                        if self._publish_first_party_post(post, attempts=attempts):
                            continue
                        if platform in {"x", "tiktok", "linkedin"} and buffer_client:
                            if platform not in buffer_platforms:
                                target_name = (
                                    "Mirror Talk LinkedIn Company Page"
                                    if platform == "linkedin" else platform.upper()
                                )
                                self.social_studio.hold_post(
                                    int(post["id"]),
                                    error=(
                                        f"Holding {platform.upper()} post until the {target_name} "
                                        "channel is connected in Buffer."
                                    ),
                                    retry_minutes=60,
                                )
                                continue
                            if self._publish_buffer_clip_post(post, buffer_client, attempts=attempts):
                                continue
                        if not client:
                            self.social_studio.mark_failed(
                                int(post["id"]),
                                error=(
                                    f"No connected publisher can post to {platform} yet. "
                                    "Connect the account in Social Studio."
                                ),
                                terminal=attempts >= 3,
                                attempts=attempts,
                            )
                            continue
                        try:
                            allowed, reason = self.content_amplification.bundle_platform_allowed(platform)
                            if not allowed:
                                self.social_studio.mark_failed(
                                    int(post["id"]), error=reason, terminal=True, attempts=attempts
                                )
                                continue
                            result = client.create_video_post(
                                platform,
                                str(post.get("text") or ""),
                                upload_id=str(post.get("bundle_upload_id") or ""),
                                reference_key=f"social-clip:{post['id']}",
                                title=f"{post.get('topic') or 'Mirror Talk clip'} | {post.get('guest_name') or 'Mirror Talk'}",
                            )
                            provider_post = result.get("post") or {}
                            self.social_studio.mark_posted(
                                int(post["id"]),
                                provider_post_id=str(provider_post.get("id") or ""),
                                provider_permalink=client.permalink_for(provider_post, platform),
                                provider="bundle.social",
                            )
                            self.content_amplification.record_bundle_usage()
                        except BundleSocialError as exc:
                            quota_blocked = self.content_amplification.is_bundle_quota_error(exc)
                            if quota_blocked:
                                self.content_amplification.record_bundle_exhausted(str(exc))
                            self.social_studio.mark_failed(
                                int(post["id"]),
                                error=str(exc),
                                terminal=quota_blocked or attempts >= 3,
                                attempts=attempts,
                            )
                    try:
                        self._retry_failed_clip_deliveries()
                    except Exception as exc:
                        cycle_error = cycle_error or str(exc)
                        logger.exception("Social Studio delivery retry failed")
                    try:
                        self._refresh_social_metrics()
                    except Exception as exc:
                        cycle_error = cycle_error or str(exc)
                        logger.exception("Social Studio metrics refresh failed")
                    try:
                        self.growth_loops.run_if_due(every_hours=6.0)
                    except Exception as exc:
                        cycle_error = cycle_error or str(exc)
                        logger.exception("Growth loop cycle failed")
                    for row in (self.social_studio.recent_posted(limit=10) if client else []):
                        try:
                            provider_post = client.get_post(f"social-clip:{row['id']}")
                        except BundleSocialError:
                            continue
                        status = str(provider_post.get("status") or "")
                        if status == "ERROR":
                            errors = provider_post.get("errors") or {}
                            self.social_studio.mark_failed(
                                int(row["id"]),
                                error=json.dumps(errors, ensure_ascii=False)[:500],
                                terminal=True,
                                attempts=int(row.get("attempts") or 1),
                            )
                        elif status == "POSTED":
                            self.social_studio.update_provider(
                                int(row["id"]),
                                provider_post_id=str(provider_post.get("id") or ""),
                                provider_permalink=client.permalink_for(
                                    provider_post, str(row["platform"])
                                ),
                            )
                except Exception as exc:
                    cycle_error = cycle_error or str(exc)
                    logger.exception("Social Studio publishing cycle failed")
                self._record_worker_cycle(
                    "social_studio_publisher",
                    started_at=cycle_started,
                    ok=not cycle_error,
                    error=cycle_error,
                )
                wait_seconds = max(30.0, float(interval_seconds))
                if "locked" in cycle_error.lower():
                    wait_seconds = 10.0
                self._social_studio_worker_stop.wait(wait_seconds)

        self._social_studio_worker_thread = Thread(
            target=run, name="social-studio-publisher", daemon=True
        )
        self._social_studio_worker_thread.start()

    @staticmethod
    def _service_public_url() -> str:
        return (
            os.environ.get("MIRROR_TALK_PUBLIC_URL", "").strip().rstrip("/")
            or "https://go.mirrortalkpodcast.com"
        )

    def start_newsletter_automation_worker(self, *, interval_seconds: float = 300.0) -> None:
        """Send scheduled weekly/monthly editorial issues when autopilot is enabled."""
        if self._newsletter_worker_thread and self._newsletter_worker_thread.is_alive():
            return
        self._newsletter_worker_stop = Event()

        def run() -> None:
            assert self._newsletter_worker_stop is not None
            while not self._newsletter_worker_stop.is_set():
                cycle_started = self._utc_stamp()
                cycle_error = ""
                try:
                    self.newsletter.run_automation(actor="newsletter-autopilot")
                except Exception as exc:
                    cycle_error = str(exc)
                    logger.exception("Newsletter autopilot cycle failed")
                self._record_worker_cycle(
                    "newsletter_automation", started_at=cycle_started,
                    ok=not cycle_error, error=cycle_error,
                )
                self._newsletter_worker_stop.wait(max(60.0, float(interval_seconds)))

        self._newsletter_worker_thread = Thread(
            target=run, name="newsletter-automation", daemon=True
        )
        self._newsletter_worker_thread.start()

    def stop_newsletter_automation_worker(self, *, timeout_seconds: float = 5.0) -> None:
        if self._newsletter_worker_stop:
            self._newsletter_worker_stop.set()
        if self._newsletter_worker_thread and self._newsletter_worker_thread.is_alive():
            self._newsletter_worker_thread.join(timeout=max(0.1, float(timeout_seconds)))

    def _hand_off_to_make(self, post: Dict[str, Any], *, attempts: int) -> bool:
        """Send a due post to the Make webhook that publishes it for us."""
        if str(os.environ.get("MAKE_HANDOFF_ENABLED", "")).strip().lower() not in {"1", "true", "yes"}:
            return False
        webhook = os.environ.get("MAKE_WEBHOOK_URL", "").strip()
        if not webhook:
            return False
        platform = str(post.get("platform") or "").lower()
        clip_id = int(post["clip_id"])
        post_id = int(post["id"])
        if self.social_media.post_exists(post_id):
            media_path = self.social_media.signed_post_path(post_id)
        elif self.social_media.exists(clip_id):
            media_path = self.social_media.signed_path(clip_id)
        else:
            self.social_studio.mark_failed(
                post_id,
                error="Waiting for the local agent to stage this clip.",
                terminal=False,
                attempts=0,
            )
            return True
        base = self._service_public_url()
        payload = {
            "post_id": post_id,
            "platform": platform,
            "clip_id": clip_id,
            "scheduled_for": str(post.get("scheduled_for") or ""),
            "caption": clean_post_text(str(post.get("text") or "")),
            "media_url": f"{base}{media_path}",
            "filename": f"mirror-talk-{post_id}.mp4",
            "duration_seconds": post.get("duration_seconds"),
            "trim_to_seconds": post.get("trim_to_seconds"),
            "guest_name": plain_line(post.get("guest_name")),
            "topic": plain_line(post.get("topic")),
        }
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": f"social-post-{post_id}",
            "X-Mirror-Talk-Post": str(post_id),
        }
        secret = os.environ.get("MAKE_WEBHOOK_SECRET", "").strip()
        if secret:
            headers["x-make-apikey"] = secret
        try:
            response = requests.post(webhook, json=payload, headers=headers, timeout=30)
        except requests.RequestException as exc:
            self.social_studio.mark_failed(
                post_id, error=f"Make handoff failed: {exc}", terminal=False, attempts=attempts
            )
            return True
        if response.status_code >= 300:
            self.social_studio.mark_failed(
                post_id,
                error=f"Make handoff returned HTTP {response.status_code}.",
                terminal=attempts >= 3,
                attempts=attempts,
            )
            return True
        self.social_studio.mark_handed_off(post_id, reference=f"make:{post_id}")
        return True

    def _normalized_metric_counts(self, raw: Dict[str, Any]) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        aliases = {
            "likes": "likes",
            "comments": "comments",
            "replies": "comments",
            "shares": "shares",
            "reposts": "shares",
            "saves": "saves",
            "impressions": "impressions",
            "impressions_unique": "impressions",
            "views": "views",
            "plays": "views",
        }
        for key, target in aliases.items():
            if key not in raw or raw.get(key) is None:
                continue
            try:
                value = max(0, int(raw.get(key) or 0))
            except (TypeError, ValueError):
                continue
            if target in counts:
                counts[target] = max(counts[target], value)
            else:
                counts[target] = value
        return counts

    def _fetch_clip_metrics(
        self,
        target: Dict[str, Any],
        accounts: Dict[str, Dict[int, Dict[str, Any]]],
        buffer_client: Any,
    ) -> Dict[str, Any]:
        platform = str(target.get("platform") or "").lower()
        provider = str(target.get("provider") or platform).lower()
        provider_post_id = str(target.get("provider_post_id") or "")
        if not provider_post_id:
            raise PublisherError("A provider post id is required to read metrics.")
        if provider == "buffer" or (platform in {"x", "tiktok"} and not accounts.get(platform)):
            if not buffer_client:
                raise PublisherError("Buffer credentials are not configured for metrics.")
            owner_account = (accounts.get(platform) or {}).get(
                int(target.get("account_id") or 0)
            ) or {}
            owner_credentials = owner_account.get("credentials") or {}
            try:
                return buffer_client.get_post_metrics(
                    provider_post_id,
                    platform=platform,
                    account_label=str(
                        target.get("account_label") or owner_account.get("account_label") or ""
                    ),
                    ig_user_id=str(owner_credentials.get("ig_user_id") or ""),
                )
            except TypeError:
                # Backward-compatible with lightweight test doubles.
                return buffer_client.get_post_metrics(provider_post_id)
        platform_accounts = accounts.get(platform) or {}
        account = platform_accounts.get(int(target.get("account_id") or 0))
        if not account and target.get("account_id") and platform_accounts:
            account = platform_accounts.get(int(target["account_id"]))
        if not account and platform_accounts:
            account = next(iter(platform_accounts.values()))
        if not account:
            raise PublisherError(f"No connected {platform} account can read metrics.")
        credentials = account["credentials"]
        if platform == "bluesky":
            return BlueskyPublisher(credentials).metrics(provider_post_id)
        if platform == "youtube":
            app = self.provider_apps.get("youtube")
            if not app:
                raise PublisherError("YouTube app credentials are not configured.")
            return YouTubePublisher(credentials, app=app).metrics(provider_post_id)
        if platform == "facebook":
            return FacebookPublisher(credentials).metrics(provider_post_id)
        if platform == "instagram":
            return InstagramPublisher(credentials).metrics(provider_post_id)
        if platform == "threads":
            return ThreadsPublisher(credentials).metrics(provider_post_id)
        if platform == "linkedin":
            return LinkedInPublisher(credentials).metrics(provider_post_id)
        if platform in {"x", "tiktok"} and buffer_client:
            return buffer_client.get_post_metrics(provider_post_id)
        raise PublisherError(f"Metrics are not available for {platform}.")

    def _refresh_social_metrics(self) -> int:
        """Measure every connected clip delivery and feed the timing loop."""
        accounts: Dict[str, Dict[int, Dict[str, Any]]] = {}
        for account in self.social_accounts.list():
            platform = str(account.get("platform") or "").lower()
            if platform not in {
                "bluesky", "youtube", "facebook", "instagram", "threads",
                "linkedin", "x", "tiktok",
            } or account.get("status") != "connected":
                continue
            try:
                credentials = self.social_accounts.credentials(int(account["id"]))
            except Exception:
                continue
            accounts.setdefault(platform, {})[int(account["id"])] = {
                "id": int(account["id"]),
                "account_label": str(account.get("account_label") or ""),
                "credentials": credentials,
            }
        buffer_client = self._buffer_social_client()
        if not accounts and not buffer_client:
            return 0
        with connect_database(self.db_path) as tz_conn:
            platform_timezones = {
                platform: audience_timezone(tz_conn, platform)
                for platform in (
                    "bluesky", "youtube", "facebook", "instagram", "threads",
                    "linkedin", "x", "tiktok",
                )
            }
            local_tz = platform_timezones.get("bluesky") or audience_timezone(tz_conn)
        measured = 0
        for post in self.social_studio.posts_needing_metrics(limit=10):
            post_id = int(post["id"])
            platform = str(post.get("platform") or "").lower()
            provider_id = str(post.get("provider_post_id") or "")
            deliveries = self.social_studio.list_post_deliveries(post_id)
            targets: list[Dict[str, Any]] = []
            if deliveries:
                for delivery in deliveries:
                    if delivery.get("status") != "posted":
                        continue
                    delivery_provider_id = str(delivery.get("provider_post_id") or "")
                    if not delivery_provider_id:
                        continue
                    targets.append({
                        "delivery_id": int(delivery["id"]),
                        "account_id": int(delivery.get("account_id") or 0),
                        "account_label": str(delivery.get("account_label") or ""),
                        "provider": str(delivery.get("provider") or platform).lower(),
                        "provider_post_id": delivery_provider_id,
                        "platform": platform,
                    })
            elif provider_id:
                platform_accounts = accounts.get(platform) or {}
                first_account = next(iter(platform_accounts.values()), None)
                targets.append({
                    "delivery_id": None,
                    "account_id": int(first_account["id"]) if first_account else 0,
                    "account_label": str(first_account["account_label"]) if first_account else (
                        "Buffer" if str(post.get("provider") or "") == "buffer" else ""
                    ),
                    "provider": str(post.get("provider") or platform).lower(),
                    "provider_post_id": provider_id,
                    "platform": platform,
                })
            if not targets:
                continue
            totals = {"likes": 0, "comments": 0, "shares": 0, "saves": 0, "impressions": 0, "views": 0}
            metric_rows: list[Dict[str, Any]] = []
            for target in targets:
                try:
                    raw = self._fetch_clip_metrics(target, accounts, buffer_client)
                except PublisherError as exc:
                    metric_rows.append({
                        **target,
                        "score": 0.2,
                        "raw": {},
                        "error": str(exc)[:500],
                        "source": target["provider"],
                    })
                    continue
                counts = self._normalized_metric_counts(raw)
                if not counts:
                    continue
                score = social_engagement_score(counts)
                for key in totals:
                    totals[key] += int(counts.get(key) or 0)
                metric_rows.append({
                    "delivery_id": target["delivery_id"],
                    "account_id": target["account_id"],
                    "account_label": target["account_label"],
                    "platform": platform,
                    "provider": target["provider"],
                    "provider_post_id": target["provider_post_id"],
                    "impressions": counts.get("impressions"),
                    "views": counts.get("views"),
                    "likes": counts.get("likes"),
                    "comments": counts.get("comments"),
                    "shares": counts.get("shares"),
                    "saves": counts.get("saves"),
                    "score": score,
                    "raw": raw,
                    "source": target["provider"],
                    "error": "",
                })
            if metric_rows:
                self.social_studio.record_delivery_metrics(post_id, metric_rows)
            errors = [str(row.get("error") or "") for row in metric_rows if row.get("error")]
            if not any(not row.get("error") and row.get("raw") for row in metric_rows):
                if not errors:
                    errors = ["No engagement metrics were returned."]
                error_text = "; ".join(errors)
                lowered = error_text.lower()
                if "rate limit" in lowered or "http 429" in lowered:
                    retry_minutes = 360
                elif "not available" in lowered or "unsupported" in lowered:
                    retry_minutes = 720
                elif "http 5" in lowered or "timed out" in lowered or "could not be reached" in lowered:
                    retry_minutes = 15
                else:
                    retry_minutes = 180
                self.social_studio.mark_metrics_attempt(
                    post_id, error=error_text, retry_minutes=retry_minutes
                )
                continue
            score = social_engagement_score(totals)
            self.social_studio.record_metrics(
                post_id,
                likes=totals["likes"],
                reposts=totals["shares"],
                replies=totals["comments"],
                score=score,
            )
            if errors:
                error_text = "; ".join(errors)
                lowered = error_text.lower()
                retry_minutes = 360 if ("rate limit" in lowered or "http 429" in lowered) else 30
                self.social_studio.mark_metrics_attempt(
                    post_id, error=error_text, retry_minutes=retry_minutes
                )
            sent_at = str(post.get("sent_at") or "")
            try:
                posted_at = datetime.fromisoformat(sent_at).replace(tzinfo=timezone.utc)
            except ValueError:
                posted_at = datetime.now(timezone.utc)
            if not post.get("slot_learned_at"):
                self.social_ingest.learn_from_post(
                    platform=platform, posted_at=posted_at, score=score
                )
                local = posted_at.astimezone(platform_timezones.get(platform, local_tz))
                experiment_arm = str(post.get("experiment_arm") or "")
                arm_parts = {
                    key.strip(): value.strip()
                    for key, _, value in (
                        part.partition(":") for part in experiment_arm.split("|") if ":" in part
                    )
                }
                self.growth_loops.record_signal(
                    domain="social",
                    entity_type="social_post",
                    entity_id=post_id,
                    metric="score",
                    value=score,
                    arm=f"{platform}|{local.weekday()}|{local.hour}",
                    source=platform,
                    meta={
                        "measured": True,
                        "style": arm_parts.get("copy_arm") or experiment_arm or "default",
                        "experiment_arm": experiment_arm,
                        "copy_arm": arm_parts.get("copy_arm", ""),
                        "art_arm": arm_parts.get("art_arm", ""),
                        "timing_arm": arm_parts.get("timing_arm", ""),
                        "cta_arm": arm_parts.get("cta_arm", ""),
                        "dedupe_key": f"social-post-score:{post_id}",
                        **totals,
                    },
                )
                self.social_studio.mark_slot_learned(post_id)
            measured += 1
        if measured:
            self.social_ingest.rebuild_slot_model_from_posts()
        return measured

    def _publish_first_party_post(self, post: Dict[str, Any], *, attempts: int) -> bool:
        """Publish a due clip through a connected first-party account, when supported."""
        platform = str(post.get("platform") or "").lower()
        if platform not in {"bluesky", "youtube", "facebook", "instagram", "threads"}:
            if platform in {"facebook", "instagram"}:
                return self._hand_off_to_make(post, attempts=attempts)
            return False
        if platform == "instagram":
            return self._publish_instagram_clip_post(post, attempts=attempts)
        accounts = [
            account for account in self.social_accounts.list()
            if account["platform"] == platform and account["status"] == "connected"
        ]
        if not accounts:
            if platform in {"facebook", "instagram"}:
                return self._hand_off_to_make(post, attempts=attempts)
            return False
        clip_id = int(post["clip_id"])
        post_id = int(post["id"])
        if self.social_media.post_exists(post_id):
            media_path = self.social_media.post_path_for(post_id)
        elif self.social_media.exists(clip_id):
            media_path = self.social_media.path_for(clip_id)
        else:
            self.social_studio.mark_failed(
                post_id,
                error="Waiting for the local agent to stage this clip.",
                terminal=False,
                attempts=0,
            )
            return True
        try:
            credentials = self.social_accounts.credentials(int(accounts[0]["id"]))
            caption = clean_post_text(str(post.get("text") or ""))
            if platform == "facebook":
                publisher = FacebookPublisher(credentials)
                result = publisher.publish_video(
                    video=media_path.read_bytes(), caption=caption
                )
            elif platform in {"instagram", "threads"}:
                signed = (
                    self.social_media.signed_post_path(post_id)
                    if self.social_media.post_exists(post_id)
                    else self.social_media.signed_path(clip_id)
                )
                public_base = self._service_public_url()
                if platform == "instagram":
                    publisher = InstagramPublisher(credentials)
                    result = publisher.publish_reel(
                        video_url=f"{public_base}{signed}", caption=caption
                    )
                else:
                    publisher = ThreadsPublisher(credentials)
                    result = publisher.publish_video(
                        video_url=f"{public_base}{signed}", caption=caption
                    )
            elif platform == "youtube":
                app = self.provider_apps.get("youtube")
                if not app:
                    raise PublisherError("YouTube app credentials are not configured.")
                publisher = YouTubePublisher(credentials, app=app)
                result = publisher.upload(
                    video=media_path.read_bytes(),
                    title=plain_line(f"{post.get('topic') or 'Mirror Talk clip'} | {post.get('guest_name') or 'Mirror Talk'}"),
                    description=caption,
                    tags=["Mirror Talk", "Soulful Conversations", plain_line(post.get("guest_name")) or "Podcast"],
                )
            else:
                publisher = BlueskyPublisher(credentials)
                result = publisher.publish_video(
                    text=caption,
                    video=media_path.read_bytes(),
                    alt=plain_line(f"{post.get('topic') or 'Mirror Talk clip'} with {post.get('guest_name') or 'a guest'}"),
                )
        except PublisherError as exc:
            self.social_studio.mark_failed(
                int(post["id"]), error=str(exc), terminal=attempts >= 3, attempts=attempts
            )
            return True
        self.social_studio.mark_posted(
            int(post["id"]),
            provider_post_id=str(result.get("provider_post_id") or ""),
            provider_permalink=str(result.get("provider_permalink") or ""),
            provider=platform,
        )
        self.social_media.delete_post(post_id)
        if not self.social_studio.clip_has_pending_posts(clip_id):
            self.social_media.delete(clip_id)
        return True

    def _cleanup_clip_media_after_deliveries(self, post_id: int, clip_id: int) -> None:
        deliveries = self.social_studio.list_post_deliveries(post_id)
        pending_retry = any(
            item.get("status") == "failed" and int(item.get("attempts") or 0) < 3
            for item in deliveries
        )
        if pending_retry:
            return
        self.social_media.delete_post(post_id)
        if not self.social_studio.clip_has_pending_posts(clip_id):
            self.social_media.delete(clip_id)

    @staticmethod
    def _instagram_media_fetch_failure(error: Exception) -> bool:
        """Return True when Instagram could not download or decode our carousel image."""
        message = str(error or "").casefold()
        return any(marker in message for marker in (
            "rejected carousel image",
            "rejected the image upload",
            "could not start the image upload",
            "could not start a carousel image upload",
            "could not process the image",
            "did not finish processing the image",
        ))

    def _publish_instagram_with_fallback(
        self,
        publisher: InstagramPublisher,
        *,
        urls_factory: Callable[[], list[str]],
        caption: str,
        alt_texts: Optional[list[str]],
        slides: list[Dict[str, Any]],
        target: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Publish to Instagram with fresh-URL retry, single-cover fallback, then Buffer."""
        try:
            return publisher.publish_images(
                image_urls=urls_factory(), caption=caption, alt_texts=alt_texts,
            )
        except PublisherError as direct_exc:
            if not self._instagram_media_fetch_failure(direct_exc):
                buffer_client = self._buffer_social_client()
                if buffer_client is not None:
                    try:
                        return self._publish_instagram_via_buffer(
                            buffer_client,
                            target,
                            caption=caption,
                            images=[slide["png"] for slide in slides],
                        )
                    except PublisherError as buffer_exc:
                        raise PublisherError(
                            f"{direct_exc}; Buffer fallback: {buffer_exc}"
                        ) from direct_exc
                raise
            first_error = direct_exc
        errors = [f"Direct carousel failed: {first_error}"]
        try:
            return publisher.publish_images(
                image_urls=urls_factory(), caption=caption, alt_texts=alt_texts,
            )
        except PublisherError as retry_exc:
            errors.append(f"Fresh-URL carousel retry failed: {retry_exc}")
        if len(slides) > 1:
            try:
                return publisher.publish_images(
                    image_urls=urls_factory()[:1],
                    caption=caption,
                    alt_texts=list(alt_texts or [])[:1],
                )
            except PublisherError as single_exc:
                errors.append(f"Single-image fallback failed: {single_exc}")
        buffer_client = self._buffer_social_client()
        if buffer_client is not None:
            try:
                return self._publish_instagram_via_buffer(
                    buffer_client,
                    target,
                    caption=caption,
                    images=[slide["png"] for slide in slides],
                )
            except PublisherError as buffer_exc:
                errors.append(f"Buffer fallback: {buffer_exc}")
        raise PublisherError("; ".join(errors)) from first_error

    def _publish_instagram_via_buffer(
        self,
        buffer_client: BufferPublisher,
        target: Dict[str, Any],
        *,
        caption: str,
        images: Optional[list[bytes]] = None,
        media_path: Optional[Path] = None,
        video_url: str = "",
    ) -> Dict[str, Any]:
        """Publish one Instagram account through Buffer using an exact IG user-id match."""
        credentials = target.get("credentials") or {}
        ig_user_id = str(credentials.get("ig_user_id") or target.get("username") or "").strip()
        username = str(target.get("account_label") or "").strip().lstrip("@")
        kwargs: Dict[str, Any] = {}
        if images:
            kwargs["images"] = [bytes(item) for item in images]
        elif media_path is not None and media_path.is_file():
            try:
                if media_path.stat().st_size <= BUFFER_SINGLE_UPLOAD_BYTES:
                    kwargs["videos"] = [media_path.read_bytes()]
                elif video_url:
                    kwargs["video_urls"] = [video_url]
            except OSError:
                if video_url:
                    kwargs["video_urls"] = [video_url]
        elif video_url:
            kwargs["video_urls"] = [video_url]
        if not kwargs:
            raise PublisherError("Instagram Buffer publishing needs an image or video asset.")
        return buffer_client.create_post(
            "instagram",
            caption,
            instagram_user_id=ig_user_id,
            instagram_username=username,
            **kwargs,
        )

    def _publish_instagram_reel_with_fallback(
        self,
        target: Dict[str, Any],
        *,
        video_url: str,
        caption: str,
        media_path: Optional[Path] = None,
        prefer_buffer: bool = False,
    ) -> Dict[str, Any]:
        """Try Meta first and fall back to the exact Buffer Instagram channel on failure."""
        direct_error: Optional[PublisherError] = None
        if not prefer_buffer:
            try:
                return InstagramPublisher(target["credentials"]).publish_reel(
                    video_url=video_url, caption=caption
                )
            except PublisherError as exc:
                direct_error = exc
        buffer_client = self._buffer_social_client()
        if buffer_client is None:
            if direct_error is not None:
                raise direct_error
            raise PublisherError("Buffer is not configured for Instagram publishing.")
        try:
            result = self._publish_instagram_via_buffer(
                buffer_client,
                target,
                caption=caption,
                media_path=media_path,
                video_url=video_url,
            )
        except PublisherError as buffer_exc:
            if direct_error is not None:
                raise PublisherError(f"{direct_error}; Buffer fallback: {buffer_exc}") from direct_error
            raise
        result = dict(result)
        result.setdefault("provider", "buffer")
        return result

    def _publish_instagram_clip_post(self, post: Dict[str, Any], *, attempts: int) -> bool:
        """Publish one clip Reel to every connected Instagram account."""
        targets = self._connected_first_party_accounts("instagram")
        if not targets:
            return self._hand_off_to_make(post, attempts=attempts)
        clip_id = int(post["clip_id"])
        post_id = int(post["id"])
        has_post_media = self.social_media.post_exists(post_id)
        if has_post_media:
            signed = self.social_media.signed_post_path(post_id)
        elif self.social_media.exists(clip_id):
            signed = self.social_media.signed_path(clip_id)
        else:
            self.social_studio.mark_failed(
                post_id,
                error="Waiting for the local agent to stage this clip.",
                terminal=False,
                attempts=0,
            )
            return True
        video_url = f"{self._service_public_url()}{signed}"
        media_path: Optional[Path] = None
        try:
            media_path = (
                self.social_media.post_path_for(post_id)
                if has_post_media else self.social_media.path_for(clip_id)
            )
        except OSError:
            media_path = None
        caption = clean_post_text(str(post.get("text") or ""))
        existing = {
            int(item["account_id"]): item
            for item in self.social_studio.list_post_deliveries(post_id)
            if item.get("account_id") is not None
        }
        successes: list[Dict[str, Any]] = []
        failures: list[Dict[str, Any]] = []
        new_deliveries: list[Dict[str, Any]] = []
        for target in targets:
            account_id = int(target["id"])
            previous = existing.get(account_id) or {}
            if previous.get("status") == "posted":
                successes.append({
                    "account_id": account_id,
                    "account_label": str(target.get("account_label") or previous.get("account_label") or ""),
                    "provider_post_id": str(previous.get("provider_post_id") or ""),
                    "provider_permalink": str(previous.get("provider_permalink") or ""),
                })
                continue
            delivery_attempts = int(previous.get("attempts") or 0) + 1
            try:
                result = self._publish_instagram_reel_with_fallback(
                    target,
                    video_url=video_url,
                    caption=caption,
                    media_path=media_path,
                )
            except PublisherError as exc:
                error_text = str(exc)
                retry_minutes = 15 * delivery_attempts
                if "rate limit" in error_text.casefold() or "http 429" in error_text.casefold():
                    retry_minutes = 480
                delivery = {
                    "account_id": account_id,
                    "platform": "instagram",
                    "account_label": str(target.get("account_label") or ""),
                    "provider": "instagram",
                    "provider_post_id": "",
                    "provider_permalink": "",
                    "status": "failed",
                    "error": error_text[:500],
                    "attempts": delivery_attempts,
                    "next_attempt_at": (
                        (
                            datetime.now(timezone.utc) + timedelta(minutes=retry_minutes)
                        ).replace(microsecond=0).isoformat()
                        if delivery_attempts < 3 else None
                    ),
                }
                failures.append(delivery)
                new_deliveries.append(delivery)
                continue
            delivery = {
                "account_id": account_id,
                "platform": "instagram",
                "account_label": str(target.get("account_label") or ""),
                "provider": str(result.get("provider") or "instagram"),
                "provider_post_id": str(result.get("provider_post_id") or ""),
                "provider_permalink": str(result.get("provider_permalink") or ""),
                "status": "posted",
                "error": "",
                "attempts": delivery_attempts,
                "next_attempt_at": None,
            }
            successes.append(delivery)
            new_deliveries.append(delivery)
        if new_deliveries:
            self.social_studio.record_post_deliveries(post_id, new_deliveries)
        if not successes:
            error_text = "; ".join(
                f"{item['account_label'] or 'Instagram'}: {item['error']}" for item in failures
            ) or "Instagram could not publish the reel."
            self.social_studio.mark_failed(
                int(post["id"]), error=error_text[:500], terminal=attempts >= 3, attempts=attempts
            )
            return True
        primary = successes[0]
        self.social_studio.mark_posted(
            int(post["id"]),
            provider_post_id=str(primary.get("provider_post_id") or ""),
            provider_permalink=str(primary.get("provider_permalink") or ""),
            provider=str(primary.get("provider") or "instagram"),
        )
        if failures and any(int(item.get("attempts") or 0) < 3 for item in failures):
            logger.warning(
                "Instagram clip %s delivered to %s of %s accounts; retrying failed accounts: %s",
                post_id, len(successes), len(targets),
                ", ".join(str(item.get("account_label") or "") for item in failures),
            )
        self._cleanup_clip_media_after_deliveries(post_id, clip_id)
        return True

    def _retry_failed_clip_deliveries(self) -> None:
        """Retry failed per-account clip deliveries without duplicating successful accounts."""
        for delivery in self.social_studio.due_failed_deliveries(limit=10):
            delivery_id = int(delivery["id"])
            post_id = int(delivery["clip_post_id"])
            clip_id = int(delivery["clip_id"])
            platform = str(delivery.get("platform") or "").lower()
            account_id = delivery.get("account_id")
            attempts = int(delivery.get("attempts") or 0) + 1
            if platform != "instagram" or account_id is None:
                self.social_studio.finish_delivery(
                    delivery_id, status="failed",
                    error=str(delivery.get("error") or "Unsupported delivery retry.")[:500],
                    attempts=int(delivery.get("attempts") or 0), next_attempt_at=None,
                )
                continue
            target = next(
                (
                    item for item in self._connected_first_party_accounts("instagram")
                    if int(item["id"]) == int(account_id)
                ),
                None,
            )
            if not target:
                retry_at = (
                    datetime.now(timezone.utc) + timedelta(minutes=60)
                ).replace(microsecond=0).isoformat()
                self.social_studio.finish_delivery(
                    delivery_id, status="failed",
                    error="Waiting for the Instagram account to reconnect.",
                    attempts=int(delivery.get("attempts") or 0), next_attempt_at=retry_at,
                )
                continue
            has_post_media = self.social_media.post_exists(post_id)
            if has_post_media:
                signed = self.social_media.signed_post_path(post_id)
            elif self.social_media.exists(clip_id):
                signed = self.social_media.signed_path(clip_id)
            else:
                self.social_studio.finish_delivery(
                    delivery_id, status="failed",
                    error="The staged clip is no longer available; requeue the post to retry.",
                    attempts=int(delivery.get("attempts") or 0), next_attempt_at=None,
                )
                continue
            media_path: Optional[Path] = None
            try:
                media_path = (
                    self.social_media.post_path_for(post_id)
                    if has_post_media else self.social_media.path_for(clip_id)
                )
            except OSError:
                media_path = None
            try:
                result = self._publish_instagram_reel_with_fallback(
                    target,
                    video_url=f"{self._service_public_url()}{signed}",
                    caption=clean_post_text(str(delivery.get("post_text") or "")),
                    media_path=media_path,
                    prefer_buffer="2207085" in str(delivery.get("error") or ""),
                )
            except PublisherError as exc:
                error_text = str(exc)
                retry_minutes = 15 * attempts
                if "rate limit" in error_text.casefold() or "http 429" in error_text.casefold():
                    retry_minutes = 480
                next_at = (
                    (datetime.now(timezone.utc) + timedelta(minutes=retry_minutes)).replace(microsecond=0).isoformat()
                    if attempts < 3 else None
                )
                self.social_studio.finish_delivery(
                    delivery_id, status="failed", error=error_text[:500],
                    attempts=attempts, next_attempt_at=next_at,
                )
                self._cleanup_clip_media_after_deliveries(post_id, clip_id)
                continue
            self.social_studio.finish_delivery(
                delivery_id,
                status="posted",
                error="",
                attempts=attempts,
                next_attempt_at=None,
                provider=str(result.get("provider") or "instagram"),
                provider_post_id=str(result.get("provider_post_id") or ""),
                provider_permalink=str(result.get("provider_permalink") or ""),
            )
            self._cleanup_clip_media_after_deliveries(post_id, clip_id)

    def _publish_buffer_clip_post(
        self, post: Dict[str, Any], buffer_client: BufferPublisher, *, attempts: int
    ) -> bool:
        """Publish one due clip to X, TikTok or LinkedIn through Buffer's media upload."""
        platform = str(post.get("platform") or "").lower()
        clip_id = int(post["clip_id"])
        post_id = int(post["id"])
        has_post_media = self.social_media.post_exists(post_id)
        if has_post_media:
            media_path = self.social_media.post_path_for(post_id)
        elif self.social_media.exists(clip_id):
            media_path = self.social_media.path_for(clip_id)
        else:
            self.social_studio.mark_failed(
                post_id,
                error="Waiting for the local agent to stage this clip.",
                terminal=False,
                attempts=0,
            )
            return True
        try:
            caption = fit_platform_text(platform, clean_post_text(str(post.get("text") or "")))
            if not caption:
                raise PublisherError("A caption is required before publishing.")
            if media_path.stat().st_size <= BUFFER_SINGLE_UPLOAD_BYTES:
                result = buffer_client.create_post(
                    platform, caption, videos=[media_path.read_bytes()]
                )
            else:
                signed = (
                    self.social_media.signed_post_path(post_id)
                    if has_post_media
                    else self.social_media.signed_path(clip_id)
                )
                result = buffer_client.create_post(
                    platform,
                    caption,
                    video_urls=[f"{self._service_public_url()}{signed}"],
                )
        except (OSError, PublisherError, ValueError) as exc:
            self.social_studio.mark_failed(
                int(post["id"]), error=str(exc), terminal=attempts >= 3, attempts=attempts
            )
            return True
        self.social_studio.mark_posted(
            int(post["id"]),
            provider_post_id=str(result.get("provider_post_id") or ""),
            provider_permalink=str(result.get("provider_permalink") or ""),
            provider="buffer",
        )
        self.social_studio.record_post_deliveries(
            int(post["id"]),
            [{
                "account_id": 0,
                "platform": platform,
                "account_label": "Buffer",
                "provider": "buffer",
                "provider_post_id": str(result.get("provider_post_id") or ""),
                "provider_permalink": str(result.get("provider_permalink") or ""),
                "status": "posted",
                "error": "",
                "attempts": 1,
                "next_attempt_at": None,
            }],
        )
        self.social_media.delete_post(post_id)
        if not self.social_studio.clip_has_pending_posts(clip_id):
            self.social_media.delete(clip_id)
        return True

    def stop_social_studio_worker(self, *, timeout_seconds: float = 5.0) -> None:
        if self._social_studio_worker_stop:
            self._social_studio_worker_stop.set()
        if self._social_studio_worker_thread and self._social_studio_worker_thread.is_alive():
            self._social_studio_worker_thread.join(timeout=max(0.0, float(timeout_seconds)))

    def get_podcast_insights(
        self, *, include_amplification: bool = False, public_base_url: str = ""
    ) -> Dict[str, Any]:
        dashboard = self.podcast_insights.dashboard()
        coverage = self.podcast_source_monitor.status()
        apple = next((row for row in coverage["public"] if row["source_key"] == "apple_public"), {})
        apple_evidence = apple.get("evidence") or {}
        rss = self.rss_release_reconciler.status()
        rss_items = rss.get("items") or None
        dashboard["public_catalog"] = {
            "published_episodes": apple_evidence.get("episode_count") or rss_items,
            "latest_release": apple_evidence.get("latest_release") or rss.get("latest_fetch_at"),
            "rss_items": rss_items,
            "public_sources_available": coverage["public_available"],
            "public_sources_expected": coverage["public_expected"],
        }
        if dashboard["quality"]["status"] == "no_data" and coverage["public_available"]:
            dashboard["quality"]["status"] = "public_only"
        dashboard["source_coverage"] = coverage
        dashboard["social_media"] = self.social_analytics.dashboard()
        dashboard["social_engagement"] = self.social_engagement.dashboard()
        dashboard["funnel"] = self.funnel.summary()
        dashboard["catalog_reconciliation"] = self.catalog_manager.report()
        dashboard["metadata_hygiene"] = self.metadata_hygiene.report()
        dashboard["guest_reach"] = self.guest_reach.dashboard(
            dashboard.get("episode_performance") or []
        )
        dashboard["analytics_connectors"] = self.podcast_analytics_connectors.status()
        dashboard["analytics_connectors"]["public_ratings"] = self.public_ratings.status()
        dashboard["release_readiness"] = self.podcast_release_readiness.report()
        dashboard["decision_intelligence"] = self.growth_decision_intelligence.dashboard(
            dashboard.get("monthly_trends") or {}, self.recommendation_learning.status()
        )
        dashboard["advisory"] = self.podcast_advisory.dashboard(dashboard)
        if include_amplification:
            dashboard["amplification"] = self.content_amplification.opportunities(
                limit=8, dashboard=dashboard, public_base_url=public_base_url
            )
        return dashboard

    def export_podcast_reach_csv(self) -> str:
        """Export a sponsor-safe summary without private collector or account details."""
        dashboard = self.get_podcast_insights()
        topline = (dashboard.get("summary") or {}).get("topline") or {}
        rows: list[dict[str, Any]] = []

        def add(section: str, metric: str, value: Any, period: str = "", note: str = "") -> None:
            if value is not None:
                rows.append({"section": section, "metric": metric, "value": value,
                             "period_or_as_of": period, "definition_or_note": note})

        add("Overview", "Downloads and plays", topline.get("downloads_plays"), "Lifetime available evidence",
            "Podcast activity plus lifetime video views; source coverage varies by platform.")
        add("Overview", "Listening and watch hours", topline.get("listening_watch_hours"), "Lifetime available evidence",
            topline.get("hours_coverage_note") or "Only supported duration sources are included.")
        add("Overview", "Countries reached", topline.get("countries_reached"), "Latest compatible reports",
            "Distinct reported countries; unavailable geographies are not inferred.")
        add("Overview", "Platforms available", topline.get("platforms_available"), "Current verification",
            "Confirmed distribution destinations, not platforms with private analytics access.")
        add("Overview", "Followers and subscribers", topline.get("audience_relationships"), "Latest provider counters",
            "Known durable relationships; listener-period counts are not added to this total.")
        add("Overview", "Growth trend percent", topline.get("growth_pct"), topline.get("growth_basis") or "Comparable periods")
        for provider in dashboard.get("provider_strength") or []:
            period = f"{provider.get('period_start') or ''} to {provider.get('period_end') or ''}".strip()
            for metric, value in (provider.get("metrics") or {}).items():
                add("Platform performance", f"{provider.get('provider')} — {metric}", value, period,
                    "Latest source-backed provider measurement; definitions follow the provider.")
        for country in (dashboard.get("countries") or [])[:20]:
            add("Top geographies", str(country.get("name") or "Unknown"), country.get("value"),
                str(country.get("period_end") or ""), "Provider-reported audience or activity units.")
        for episode in (dashboard.get("episode_performance") or [])[:20]:
            add("Episode performance", str(episode.get("title") or "Untitled episode"), episode.get("activity"),
                f"{episode.get('period_start') or ''} to {episode.get('period_end') or ''}".strip(),
                "Downloads, plays, and streams available for this episode; not a unique-person count.")
        output = StringIO()
        writer = DictWriter(output, fieldnames=("section", "metric", "value", "period_or_as_of", "definition_or_note"))
        writer.writeheader()
        writer.writerows(rows)
        return output.getvalue()

    def begin_google_analytics_connection(self, *, actor: str, origin: str) -> Dict[str, Any]:
        return self.podcast_analytics_connectors.begin_google(actor=actor, origin=origin)

    def complete_google_analytics_connection(self, *, state: str, code: str, origin: str) -> Dict[str, Any]:
        return self.podcast_analytics_connectors.complete_google(state=state, code=code, origin=origin)

    def sync_google_analytics(self, *, actor: str, force: bool = False,
                              connection_id: int | None = None) -> Dict[str, Any]:
        result = self.podcast_analytics_connectors.sync_google(
            actor=actor, force=force, connection_id=connection_id
        )
        result["learning_outcomes"] = self._record_podcast_performance_learning_outcomes(actor=actor)
        return result

    def sync_openpodcast_analytics(self, *, actor: str) -> Dict[str, Any]:
        result = self.podcast_analytics_connectors.sync_openpodcast(actor=actor)
        result["learning_outcomes"] = self._record_podcast_performance_learning_outcomes(actor=actor)
        return result

    def sync_website_player_analytics(self, *, actor: str) -> Dict[str, Any]:
        result = self.podcast_analytics_connectors.sync_website_player(actor=actor)
        result["learning_outcomes"] = self._record_podcast_performance_learning_outcomes(actor=actor)
        return result

    def refresh_podcast_reach(self, *, actor: str) -> Dict[str, Any]:
        """Refresh every server-accessible reach source without hiding provider access needs."""
        result: Dict[str, Any] = {
            "public_ratings": self._schedule_public_ratings(actor=actor),
            "public_distribution": self.podcast_source_monitor.run(actor=actor, force=True),
            "youtube": {"status": "not_connected"},
            "openpodcast": {"status": "not_configured"},
            "website_player": {"status": "not_configured"},
            "social": {"status": "not_collected"},
        }
        try:
            result["youtube"] = self.sync_google_analytics(actor=actor, force=True)
        except AnalyticsConnectorError:
            result["youtube"] = {"status": "needs_setup"}
        openpodcast = self.podcast_analytics_connectors.status().get("openpodcast", {})
        if openpodcast.get("configured"):
            try:
                result["openpodcast"] = self.sync_openpodcast_analytics(actor=actor)
            except AnalyticsConnectorError:
                status = self.podcast_analytics_connectors.status().get("openpodcast", {})
                result["openpodcast"] = {
                    "status": "needs_setup",
                    "error_code": status.get("last_error_code") or "sync_failed",
                }
        if self.podcast_analytics_connectors.status().get("website_player", {}).get("configured"):
            try:
                result["website_player"] = self.sync_website_player_analytics(actor=actor)
            except AnalyticsConnectorError as exc:
                result["website_player"] = {
                    "status": "needs_setup", "error_code": getattr(exc, "code", "") or "sync_failed",
                }
        try:
            result["social"] = self.social_analytics.collect(actor=actor)
        except Exception:
            logger.exception("Social analytics collection failed")
            result["social"] = {"status": "failed"}
        try:
            result["social_engagement"] = self.social_engagement.collect(actor=actor)
        except Exception:
            logger.exception("Social post engagement collection failed")
            result["social_engagement"] = {"status": "failed"}
        try:
            if self.youtube_attribution.due():
                result["youtube_attribution"] = self.youtube_attribution.collect(actor=actor)
            else:
                result["youtube_attribution"] = {"status": "fresh"}
        except Exception:
            logger.exception("YouTube episode attribution failed")
            result["youtube_attribution"] = {"status": "failed"}
        result["local_collectors"] = self.podcast_analytics_connectors.status()["local_collectors"]
        return result

    def disconnect_google_analytics(self, *, actor: str,
                                    connection_id: int | None = None) -> Dict[str, Any]:
        return self.podcast_analytics_connectors.disconnect_google(
            actor=actor, connection_id=connection_id
        )

    def configure_local_analytics_collector(
        self, provider: str, *, enabled: bool, actor: str
    ) -> Dict[str, Any]:
        return self.podcast_analytics_connectors.set_local_collector(
            provider, enabled=enabled, actor=actor
        )

    def ingest_local_analytics_export(
        self, payload: Dict[str, Any], *, token: str
    ) -> Dict[str, Any]:
        result = self.podcast_analytics_connectors.ingest_local_export(
            provider=_normalize_text(payload.get("provider")),
            token=token,
            csv_text=str(payload.get("csv_text") or ""),
            source_reference=_normalize_text(payload.get("source_reference")),
        )
        result["learning_outcomes"] = self._record_podcast_performance_learning_outcomes(
            actor="local-analytics-collector"
        )
        return result

    def _record_podcast_performance_learning_outcomes(self, *, actor: str) -> int:
        """Link measured episode results to prior recommendations, without changing rankings."""
        performance = self.podcast_insights.dashboard().get("episode_performance") or []
        measured = [item for item in performance if float(item.get("activity") or 0) > 0]
        if not measured:
            return 0
        ordered = sorted(float(item["activity"]) for item in measured)
        recorded = 0
        with connect_database(self.db_path) as conn:
            eligible = {
                int(row[0]) for row in conn.execute(
                    """SELECT DISTINCT observation.episode_id
                       FROM recommendation_observations observation
                       JOIN episodes episode ON episode.id = observation.episode_id
                       WHERE LOWER(TRIM(COALESCE(episode.release_status, ''))) = 'released'"""
                ).fetchall()
            }
        for item in measured:
            episode_id = int(item.get("episode_id") or 0)
            if episode_id not in eligible:
                continue
            activity = float(item["activity"])
            lower = sum(value < activity for value in ordered)
            equal = sum(value == activity for value in ordered)
            percentile = 0.5 if len(ordered) == 1 else (lower + (equal - 1) / 2) / (len(ordered) - 1)
            period_end = _normalize_text(item.get("period_end"))
            try:
                self.recommendation_learning.record_outcome(
                    episode_id,
                    outcome_type="performance",
                    value=max(0.0, min(1.0, percentile)),
                    metadata={
                        "measured_activity": activity,
                        "comparison_episode_count": len(ordered),
                        "providers": item.get("providers") or [],
                        "period_start": item.get("period_start"),
                        "period_end": period_end,
                        "method": "midrank percentile of source-backed episode activity",
                    },
                    actor=actor,
                    source="podcast_analytics_automation",
                    occurred_at=period_end,
                    idempotency_key=f"podcast-performance:{episode_id}:{period_end}",
                )
                recorded += 1
            except (LearningError, ValueError):
                logger.warning("Could not link podcast performance for episode_id=%s", episode_id)
        return recorded

    def register_local_analytics_collector(
        self, payload: Dict[str, Any], *, token: str
    ) -> Dict[str, Any]:
        return self.podcast_analytics_connectors.register_local_collector(
            _normalize_text(payload.get("provider")), token=token
        )

    def report_local_analytics_collector_status(
        self, payload: Dict[str, Any], *, token: str
    ) -> Dict[str, Any]:
        return self.podcast_analytics_connectors.report_local_collector_status(
            provider=_normalize_text(payload.get("provider")),
            token=token,
            status=_normalize_text(payload.get("status")),
            error_code=_normalize_text(payload.get("error_code")),
        )

    def record_growth_observations(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        observations = payload.get("observations")
        if not isinstance(observations, list):
            raise GrowthIntelligenceError("observations must be a list.")
        result = self.growth_intelligence.record_observations(
            observations,
            actor=actor,
            correlation_id=_normalize_text(payload.get("correlation_id")),
        )
        learned = 0
        if result.get("inserted"):
            for item in self.growth_intelligence.dashboard().get("episode_scores", []):
                episode_id = int(item.get("episode_id") or 0)
                mfs = item.get("mfs") or {}
                episode = self.database.get_episode_by_id(episode_id) if episode_id else None
                if not episode or _normalize_text(episode.get("release_status")).lower() != "released":
                    continue
                if mfs.get("status") != "ready" or mfs.get("score") is None:
                    continue
                try:
                    self.recommendation_learning.record_outcome(
                        episode_id,
                        outcome_type="performance",
                        value=max(0.0, min(1.0, float(mfs["score"]) / 100.0)),
                        metadata={
                            "mirror_fan_score": mfs.get("score"),
                            "components": mfs.get("components") or {},
                            "period_start": mfs.get("period_start"),
                            "period_end": mfs.get("period_end"),
                        },
                        actor=actor,
                        source="growth_intelligence_import",
                        occurred_at=_normalize_text(mfs.get("period_end")),
                        idempotency_key=f"growth-mfs:{episode_id}:{mfs.get('period_start')}:{mfs.get('period_end')}",
                    )
                    learned += 1
                except (LearningError, ValueError):
                    logger.warning("Could not link growth outcome for episode_id=%s", episode_id)
        learned += self._record_podcast_performance_learning_outcomes(actor=actor)
        return {**result, "learning_outcomes": learned}

    def preview_growth_observations(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self.growth_intelligence.preview_csv(
            payload.get("csv_text"),
            provider=_normalize_text(payload.get("provider")),
            source_reference=_normalize_text(payload.get("source_reference")),
            mapping=payload.get("mapping"),
        )

    def get_exception_center(self) -> Dict[str, Any]:
        action_queue = self._build_action_queue()
        growth = self.get_growth_intelligence()
        operations_alerts = self._build_operations_alerts(self.database.list_interviews())
        result = build_exception_center(
            self.db_path, action_queue=action_queue, growth=growth,
            operations_alerts=operations_alerts,
        )
        result["podcast_advisory"] = self.podcast_advisory.dashboard(self.podcast_insights.dashboard()).get("exception_management")
        return result

    def search_workspace(self, query: str) -> Dict[str, Any]:
        action_queue = self._build_action_queue()
        exceptions = self.get_exception_center()
        return search_workspace(
            self.db_path, query, action_queue=action_queue, exceptions=exceptions,
        )

    def get_personal_briefing(self, *, username: str, window: str) -> Dict[str, Any]:
        action_queue = self._build_action_queue()
        exceptions = self.get_exception_center()
        return build_personal_briefing(
            username=username, action_queue=action_queue, exceptions=exceptions, window=window,
        )

    def create_growth_experiment(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.growth_intelligence.create_experiment(
            payload,
            actor=actor,
            correlation_id=_normalize_text(payload.get("correlation_id")),
        )

    def get_recommendation_learning_status(self) -> Dict[str, Any]:
        status = self.recommendation_learning.status()
        status["rss_reconciliation"] = self.rss_release_reconciler.status()
        status["shadow_automation"] = {
            "enabled": os.environ.get("MIRROR_TALK_SHADOW_LEARNING_ENABLED", "true").strip().lower() == "true",
            "worker_running": bool(self._learning_thread and self._learning_thread.is_alive()),
            "promotion_automation_enabled": bool(status.get("settings", {}).get("automation_enabled")),
            "kill_switch": bool(status.get("settings", {}).get("kill_switch", 1)),
            "rss_auto_release_enabled": os.environ.get(
                RSS_AUTO_RELEASE_ENABLED_ENV_VAR, "false"
            ).strip().lower() == "true",
            "transcript_auto_sync_enabled": os.environ.get(
                TRANSCRIPT_AUTO_SYNC_ENABLED_ENV_VAR, "false"
            ).strip().lower() == "true",
            "transcript_worker_running": bool(
                self._transcript_thread and self._transcript_thread.is_alive()
            ),
        }
        return status

    def reconcile_rss_releases(self, *, actor: str, apply_lifecycle: bool = False) -> Dict[str, Any]:
        """Reconcile RSS evidence and optionally apply tightly governed releases."""
        result = self.rss_release_reconciler.reconcile(actor=actor, apply_lifecycle=apply_lifecycle)
        if result.get("lifecycle_updates") or result.get("transcript_imports"):
            self._invalidate_payload_cache("planning", "planning_ai_copilot", "operations")
        return result

    def preview_action_queue_duplicates(self) -> Dict[str, Any]:
        """Review queue records with a separately released, RSS-backed twin."""
        queue = self._build_action_queue()
        episode_ids = {
            int(item["key"].split(":")[1])
            for item in queue["items"]
            if item["domain"] == "episode" and item["key"].startswith("episode:")
        }
        candidates = [
            item for item in self.database.list_released_duplicate_candidates(
                self.rss_release_reconciler.feed_url
            ) if item["episode_id"] in episode_ids
        ]
        candidate_ids = {item["episode_id"] for item in candidates}
        remaining = [
            dict(item) for item in queue["items"]
            if item["domain"] != "episode"
            or not item["key"].startswith("episode:")
            or int(item["key"].split(":")[1]) not in candidate_ids
        ]
        episodes, feed = self.database.list_queue_rss_review_inputs(self.rss_release_reconciler.feed_url)
        episodes_by_id = {episode["id"]: episode for episode in episodes}
        normalized_feed = [
            (item, _normalize_title(item["title"]), _normalize_title(item["description"]))
            for item in feed
        ]
        released_episodes = [item for item in episodes if _normalize_text(item["release_status"]).lower() == "released"]
        for action in remaining:
            if action["domain"] != "episode" or not action["key"].startswith("episode:"):
                continue
            episode = episodes_by_id.get(int(action["key"].split(":")[1]))
            if not episode:
                action["review_error"] = "The episode changed during the scan. Refresh before reviewing."
                continue
            name = episode["guest_name"]
            titles = {
                _normalize_title(episode[field])
                for field in ("episode_title", "working_title", "published_title")
            } - {"", _normalize_title(name)}
            interview = self._parse_datetime_static(episode["interview_date"])
            hints = []
            for item, feed_title, description in normalized_feed:
                if feed_title in titles:
                    signal = "Exact title"
                elif _guest_name_in_title(name, feed_title):
                    signal = "Guest name in title"
                elif _guest_name_in_title(name, description):
                    signal = "Guest name in description"
                else:
                    continue
                published = self._parse_datetime_static(item["published_at"])
                timing = ""
                if not published:
                    timing = "Publication date unavailable"
                elif published > datetime.now(timezone.utc).replace(tzinfo=None):
                    timing = "Publication is in the future"
                elif interview and published.date() < interview.date():
                    timing = "Publication precedes the interview"
                hints.append({
                    "title": item["title"], "published_at": item["published_at"],
                    "signal": signal, "timing": timing,
                })
            action["guest_name"] = name
            action["interview_date"] = episode["interview_date"]
            action["rss_hint_count"] = len(hints)
            action["rss_hints"] = hints
            name_key = _normalize_text(name).casefold()
            email = _normalize_text(episode["guest_email"]).casefold()
            released_hints = []
            if interview and _guest_name_in_title(name, _normalize_title(name)):
                for other in released_episodes:
                    other_interview = self._parse_datetime_static(other["interview_date"])
                    if (
                        _normalize_text(other["guest_name"]).casefold() != name_key
                        or not other_interview
                        or other_interview.date() != interview.date()
                    ):
                        continue
                    other_email = _normalize_text(other["guest_email"]).casefold()
                    released_hints.append({
                        "episode_id": other["id"],
                        "title": other["episode_title"],
                        "release_date": other["release_date"],
                        "signal": "Name, interview date and email match" if email and email == other_email
                        else "Name and interview date match; email differs or is missing",
                    })
            action["released_hint_count"] = len(released_hints)
            action["released_hints"] = released_hints
        return {
            "episode_actions": len(episode_ids),
            "candidates": candidates,
            "remaining_actions": remaining,
            "rss_feed_available": bool(feed),
        }

    def archive_action_queue_duplicate(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        """Apply one operator-approved review without merging episode records."""
        integer_fields = (
            "episode_id", "row_version", "canonical_id", "canonical_row_version", "rss_item_id"
        )
        if any(type(payload.get(field)) is not int or payload[field] < 1 for field in integer_fields):
            raise WebInterfaceError("Invalid review identifiers. Refresh the review and try again.")
        content_hash = payload.get("rss_content_hash")
        if not isinstance(content_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", content_hash):
            raise WebInterfaceError("Invalid RSS evidence. Refresh the review and try again.")
        try:
            episode = self.database.archive_reviewed_released_duplicate(
                episode_id=payload["episode_id"], row_version=payload["row_version"],
                canonical_id=payload["canonical_id"], canonical_row_version=payload["canonical_row_version"],
                rss_item_id=payload["rss_item_id"], rss_content_hash=content_hash,
                feed_url=self.rss_release_reconciler.feed_url, actor=actor,
            )
        except ValueError as exc:
            raise WebInterfaceError(str(exc)) from exc
        self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot", "operations")
        return {"episode_id": episode["id"], "editorial_disposition": episode["editorial_disposition"]}

    def evaluate_recommendation_policy(self, *, actor: str) -> Dict[str, Any]:
        return self.recommendation_learning.evaluate(actor=actor)

    def update_recommendation_learning_settings(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.recommendation_learning.update_settings(payload, actor=actor)

    def promote_recommendation_policy(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.recommendation_learning.promote(
            _normalize_text(payload.get("version")), actor=actor,
            reason=_normalize_text(payload.get("reason")),
            expected_row_version=int(payload.get("row_version") or 0),
        )

    def rollback_recommendation_policy(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.recommendation_learning.rollback(actor=actor, reason=_normalize_text(payload.get("reason")))

    def run_recommendation_learning_cycle(self, *, actor: str) -> Dict[str, Any]:
        return self.recommendation_learning.run_cycle(actor=actor)

    def run_shadow_learning_cycle(self, *, actor: str, cycle_key: str = "") -> Dict[str, Any]:
        """Capture the current trusted ranking in shadow mode; never change ordering."""
        planning = self.list_planning(compact=False)
        return self.recommendation_learning.run_shadow_cycle(
            planning.get("recommendations", []), actor=actor, cycle_key=cycle_key,
        )

    def record_recommendation_outcome(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.recommendation_learning.record_outcome(
            int(payload.get("episode_id") or 0), outcome_type=_normalize_text(payload.get("outcome_type")),
            value=payload.get("value"), metadata=payload.get("metadata"), actor=actor,
            source=_normalize_text(payload.get("source")) or "operator",
            occurred_at=_normalize_text(payload.get("occurred_at")),
            idempotency_key=_normalize_text(payload.get("idempotency_key")),
        )

    def outreach_readiness(self) -> Dict[str, Any]:
        """Summarize guest and partner outreach queues without changing decisions."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            application_counts = {
                str(row["status"]): int(row["n"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS n FROM guest_applications GROUP BY status"
                ).fetchall()
            }
            pending_applications = [dict(row) for row in conn.execute(
                """SELECT a.id, a.guest_id, a.status, a.submitted_at, g.full_name AS guest_name,
                          g.passion_topic, g.message_takeaway
                   FROM guest_applications a JOIN guests g ON g.id = a.guest_id
                   WHERE a.status IN ('submitted', 'triage', 'needs_information')
                   ORDER BY CASE a.status WHEN 'needs_information' THEN 0 ELSE 1 END,
                            a.submitted_at, a.id
                   LIMIT 25"""
            ).fetchall()]
            partner_counts = {
                str(row["status"]): int(row["n"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS n FROM partner_prospects GROUP BY status"
                ).fetchall()
            }
            draft_counts = {
                str(row["status"]): int(row["n"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS n FROM partner_pitch_drafts GROUP BY status"
                ).fetchall()
            }
            pitches_ready = [dict(row) for row in conn.execute(
                """SELECT p.id, p.organisation_name, p.contact_name, p.fit_score,
                          (SELECT COUNT(*) FROM partner_pitch_drafts d WHERE d.prospect_id = p.id) AS drafts
                   FROM partner_prospects p
                   WHERE p.status = 'research' AND p.fit_score >= 50
                     AND TRIM(COALESCE(p.contact_name, '')) != ''
                     AND TRIM(COALESCE(p.contact_email, '')) != ''
                   ORDER BY p.fit_score DESC, p.id LIMIT 25"""
            ).fetchall()]
            kit_counts = {
                str(row["status"]): int(row["n"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS n FROM guest_share_kits GROUP BY status"
                ).fetchall()
            }
        return {
            "guest_applications": {
                "counts": application_counts,
                "pending_submitted": int(application_counts.get("submitted", 0)),
                "needs_information": int(application_counts.get("needs_information", 0)),
                "queue": pending_applications,
                "note": "Guest decisions change people's lives and require an operator decision; nothing is auto-accepted or declined.",
            },
            "partner_pipeline": {
                "prospect_counts": partner_counts,
                "pitch_draft_counts": draft_counts,
                "likelihood_ready": pitches_ready,
                "note": "Partner pitches remain human-approved; the engine only researches and drafts.",
            },
            "guest_share_kits": {"counts": kit_counts},
        }

    def get_partner_reach_proof(self) -> Dict[str, Any]:
        """Return a sponsor-safe, source-backed audience snapshot for pitches."""
        try:
            dashboard = self.podcast_insights.dashboard()
        except Exception:
            logger.exception("Partner reach proof could not be assembled")
            return {}
        summary = dashboard.get("summary") or {}
        topline = summary.get("topline") or dashboard.get("topline") or {}
        episodes = dashboard.get("episode_performance") or []
        released_episodes = sum(1 for item in episodes if item.get("release_date"))
        return {
            "generated_at": dashboard.get("generated_at"),
            "latest_period_end": summary.get("latest_period_end"),
            "lifetime_downloads_plays_views": topline.get("downloads_plays"),
            "open_rss_downloads": topline.get("open_rss_downloads"),
            "spotify_native_plays": topline.get("spotify_native_plays"),
            "video_views": topline.get("video_views"),
            "listening_watch_hours": topline.get("listening_watch_hours"),
            "countries_reached": topline.get("countries_reached"),
            "platforms_available": topline.get("platforms_available"),
            "audience_relationships": topline.get("audience_relationships"),
            "released_episodes": released_episodes,
            "coverage_status": (dashboard.get("quality") or {}).get("status"),
            "source_note": (
                "Source-backed lifetime figures from connected hosting, Spotify, YouTube, "
                "and confirmed distribution checks. Figures are not estimates."
            ),
        }

    def list_partner_prospects(
        self,
        *,
        query: str = "",
        stage: str = "",
        partner_type: str = "",
        recipient: str = "",
        region: str = "",
        sort: str = "fit",
    ) -> Dict[str, Any]:
        all_prospects = self.partner_intelligence.list_prospects()
        apollo_key_present = bool(os.environ.get("APOLLO_API_KEY", "").strip())
        apollo_live_enabled = os.environ.get("APOLLO_LIVE_ENRICHMENT_ENABLED", "false").strip().lower() == "true"
        reach_proof = self.get_partner_reach_proof()
        query_text = _normalize_text(query).casefold()
        active_stage = _normalize_text(stage).lower()
        if active_stage not in {"contact", "research", "sources", "pitch", "follow_up", "outreach", "recommended"}:
            active_stage = "all"
        active_type = _normalize_text(partner_type).lower()
        active_region = normalize_region(region)
        active_recipient = _normalize_text(recipient).lower()
        if active_recipient not in {
            "has_recipient", "needs_recipient", "has_candidates", "needs_candidates",
            "recommended", "named_recipient", "role_inbox_fallback",
        }:
            active_recipient = "all"
        sort_key = _normalize_text(sort).lower()
        valid_sorts = {"fit", "fit_asc", "recent", "name", "confidence", "stage", "priority"}
        if sort_key not in valid_sorts:
            sort_key = "fit"
        confidence_rank = {"high": 3, "medium": 2, "low": 1}
        stage_rank = {"contact": 0, "research": 1, "sources": 2, "pitch": 3, "follow_up": 4, "outreach": 5}

        def matches(prospect: Dict[str, Any]) -> bool:
            recommendation = prospect.get("recommendation") or {}
            current_stage = self._partner_stage(prospect)
            if active_stage == "recommended":
                if not recommendation.get("recommended"):
                    return False
            elif active_stage != "all" and current_stage != active_stage:
                return False
            if active_type and _normalize_text(prospect.get("partner_type")).lower() != active_type:
                return False
            if active_region and normalize_region(prospect.get("region")) != active_region:
                return False
            candidate_emails = [
                _normalize_text(candidate.get("contact_email"))
                for candidate in (prospect.get("contact_candidates") or [])
                if isinstance(candidate, dict) and _normalize_text(candidate.get("contact_email"))
            ]
            has_recipient = bool(recommendation.get("has_recipient", bool(_normalize_text(prospect.get("contact_name")))))
            if active_recipient == "has_recipient" and not has_recipient:
                return False
            if active_recipient == "needs_recipient" and has_recipient:
                return False
            if active_recipient == "has_candidates" and not candidate_emails:
                return False
            if active_recipient == "needs_candidates" and candidate_emails:
                return False
            if active_recipient == "recommended" and not recommendation.get("recommended"):
                return False
            if active_recipient == "named_recipient" and not (
                recommendation.get("recipient_kind") == "named_person" and has_recipient
            ):
                return False
            if active_recipient == "role_inbox_fallback" and not recommendation.get("role_inbox_fallback"):
                return False
            if not query_text:
                return True
            searchable = " ".join([
                _normalize_text(prospect.get("organisation_name")),
                _normalize_text(prospect.get("partner_type")),
                _normalize_text(prospect.get("research_summary")),
                _normalize_text(prospect.get("website")),
                _normalize_text(prospect.get("contact_name")),
                _normalize_text(prospect.get("contact_email")),
                _normalize_text(REGION_LABELS.get(normalize_region(prospect.get("region")), "")),
                _normalize_text(prospect.get("region")),
                " ".join(candidate_emails),
            ]).casefold()
            return query_text in searchable

        filtered = [prospect for prospect in all_prospects if matches(prospect)]
        if sort_key == "fit":
            filtered.sort(
                key=lambda item: (
                    int(item.get("fit_score") or 0),
                    str(item.get("updated_at") or ""),
                    int(item.get("id") or 0),
                ),
                reverse=True,
            )
        elif sort_key == "fit_asc":
            filtered.sort(
                key=lambda item: (
                    int(item.get("fit_score") or 0),
                    str(item.get("updated_at") or ""),
                    int(item.get("id") or 0),
                )
            )
        elif sort_key == "recent":
            filtered.sort(
                key=lambda item: (str(item.get("updated_at") or ""), int(item.get("id") or 0)),
                reverse=True,
            )
        elif sort_key == "name":
            filtered.sort(
                key=lambda item: (
                    _normalize_text(item.get("organisation_name")).casefold(),
                    int(item.get("id") or 0),
                )
            )
        elif sort_key == "confidence":
            filtered.sort(
                key=lambda item: (
                    confidence_rank.get(_normalize_text(item.get("confidence")).lower(), 0),
                    int(item.get("fit_score") or 0),
                    str(item.get("updated_at") or ""),
                    int(item.get("id") or 0),
                ),
                reverse=True,
            )
        elif sort_key == "priority":
            filtered.sort(
                key=lambda item: (
                    int((item.get("recommendation") or {}).get("priority_score") or 0),
                    int(item.get("fit_score") or 0),
                    str(item.get("updated_at") or ""),
                    int(item.get("id") or 0),
                ),
                reverse=True,
            )
        else:
            filtered.sort(
                key=lambda item: (
                    stage_rank.get(self._partner_stage(item), 9),
                    -int(item.get("fit_score") or 0),
                    str(item.get("updated_at") or ""),
                    int(item.get("id") or 0),
                )
            )
        type_counts: Dict[str, int] = {}
        region_counts: Dict[str, int] = {}
        for prospect in all_prospects:
            key = _normalize_text(prospect.get("partner_type")).lower()
            if key:
                type_counts[key] = type_counts.get(key, 0) + 1
            region_key = normalize_region(prospect.get("region"))
            if region_key:
                region_counts[region_key] = region_counts.get(region_key, 0) + 1
        recommended_prospects = self.partner_intelligence.recommended_prospects(all_prospects)
        recommendation_summary = {
            "recommended": len(recommended_prospects),
            "needs_recipient": sum(
                1 for prospect in all_prospects
                if not (prospect.get("recommendation") or {}).get("recipient_eligible")
            ),
            "named_recipients": sum(
                1 for prospect in all_prospects
                if (prospect.get("recommendation") or {}).get("recipient_kind") == "named_person"
                and (prospect.get("recommendation") or {}).get("has_recipient")
            ),
            "role_inbox_fallbacks": sum(
                1 for prospect in all_prospects
                if (prospect.get("recommendation") or {}).get("role_inbox_fallback")
            ),
            "flagship": sum(1 for prospect in all_prospects if prospect.get("tier") == "flagship"),
            "stages": {
                stage: sum(1 for prospect in all_prospects if self._partner_stage(prospect) == stage)
                for stage in ("contact", "research", "sources", "pitch", "follow_up", "outreach")
            },
            "policy": {
                "named_recipient_preferred": True,
                "recommended_min_fit": 70,
                "role_inbox_fallback_min_fit": 75,
                "minimum_independent_sources": 2,
            },
        }
        return {
            "prospects": filtered,
            "recommended_prospects": recommended_prospects,
            "recommendation_summary": recommendation_summary,
            "total_prospects": len(all_prospects),
            "filters": {
                "query": _normalize_text(query),
                "stage": active_stage,
                "partner_type": active_type,
                "recipient": active_recipient,
                "region": active_region,
                "sort": sort_key,
            },
            "available_partner_types": [
                {"value": key, "label": key.replace("_", " "), "count": count}
                for key, count in sorted(type_counts.items())
            ],
            "available_regions": [
                {"value": key, "label": REGION_LABELS[key], "count": region_counts[key]}
                for key in REGION_ORDER
                if region_counts.get(key)
            ],
            "sort_options": [
                {"value": "fit", "label": "Best fit first"},
                {"value": "priority", "label": "Recommended priority first"},
                {"value": "recent", "label": "Recently updated"},
                {"value": "name", "label": "Name A–Z"},
                {"value": "confidence", "label": "Highest confidence"},
                {"value": "stage", "label": "Next step"},
                {"value": "fit_asc", "label": "Lowest fit first"},
            ],
            "sending_enabled": False,
            "apollo_configured": apollo_key_present,
            "apollo_live_enabled": apollo_key_present and apollo_live_enabled,
            "apollo_csv_import_enabled": True,
            "reach_proof": reach_proof,
            "lookalike_brief": self.partner_intelligence.lookalike_brief(
                prospects=all_prospects, reach_proof=reach_proof
            ),
            "pitch_templates": list_pitch_templates(),
            "pitch_performance": self.partner_intelligence.pitch_performance(),
            "quality_summary": self.partner_intelligence.quality_summary(),
            "outcome_summary": self.partner_intelligence.outcome_summary(),
            "outreach_overview": self.partner_intelligence.outreach_overview(),
        }

    def list_partner_suggestions(self) -> Dict[str, Any]:
        return {"suggestions": curated_signals(), "generated_at": datetime.now(timezone.utc).isoformat(), "auto_contact": False}

    def preview_apollo_contacts_csv(self, csv_text: str) -> Dict[str, Any]:
        return self.partner_intelligence.preview_apollo_csv(csv_text)

    def import_apollo_contacts_csv(self, csv_text: str, *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.import_apollo_csv(csv_text, actor=actor)

    def import_partner_suggestion(self, index: int, *, actor: str) -> Dict[str, Any]:
        suggestions = curated_signals()
        if index < 0 or index >= len(suggestions):
            raise PartnerIntelligenceError("Unknown partner suggestion.")
        suggestion = suggestions[index]
        if any(
            _normalize_text(item.get("organisation_name")).casefold()
            == _normalize_text(suggestion["organisation_name"]).casefold()
            for item in self.partner_intelligence.list_prospects()
        ):
            raise PartnerIntelligenceError("This suggestion has already been imported for review.")
        prospect = self.partner_intelligence.create_prospect(suggestion, actor=actor)
        for evidence in suggestion["evidence"]:
            self.partner_intelligence.add_evidence(int(prospect["id"]), evidence, actor=actor)
        return self.partner_intelligence.get_prospect(int(prospect["id"])) or {}

    def create_partner_prospect(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.create_prospect(payload, actor=actor)

    def add_partner_evidence(self, prospect_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.add_evidence(prospect_id, payload, actor=actor)

    def set_partner_contact(self, prospect_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.set_contact(prospect_id, payload, actor=actor)

    def add_partner_contact_research(self, prospect_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.add_contact_research(prospect_id, payload, actor=actor)

    def research_partner_contact(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.research_contact_from_public_web(prospect_id, actor=actor)

    def deepen_partner_research(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        """Run the deeper public-web research pass without repeating every free provider."""
        errors: list[str] = []
        try:
            self.partner_intelligence.enrich_from_public_web(prospect_id, actor=actor)
        except PartnerIntelligenceError as exc:
            errors.append(str(exc))
        except Exception as exc:
            errors.append(str(exc))
        prospect = self.partner_intelligence.get_prospect(prospect_id) or {}
        if errors and not prospect.get("evidence") and not prospect.get("contact_candidates"):
            raise PartnerIntelligenceError("Deep public-web research failed: " + "; ".join(errors))
        return self.analyze_partner_fit(prospect_id, actor=actor)

    def automate_partner_research(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        errors: list[str] = []
        operations = (
            ("free-sources", lambda: self.partner_intelligence.enrich_from_free_sources(prospect_id, actor=actor)),
            ("public-web", lambda: self.partner_intelligence.enrich_from_public_web(prospect_id, actor=actor)),
            ("apollo", lambda: self.partner_intelligence.discover_contacts_with_apollo(prospect_id, actor=actor)),
        )
        for name, operation in operations:
            try:
                operation()
            except PartnerIntelligenceError as exc:
                errors.append(f"{name}: {exc}")
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        prospect = self.partner_intelligence.get_prospect(prospect_id) or {}
        if errors and not prospect.get("evidence") and not prospect.get("contact_candidates"):
            raise PartnerIntelligenceError(" ".join(errors))
        return self.analyze_partner_fit(prospect_id, actor=actor)

    def rescore_partner_prospects(self, *, actor: str, dry_run: bool = False) -> Dict[str, Any]:
        return self.partner_intelligence.rescore_prospects(actor=actor, dry_run=dry_run)

    def record_partner_quality_review(self, draft_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.record_quality_review(draft_id, payload, actor=actor)

    def partner_outreach_overview(self) -> Dict[str, Any]:
        return self.partner_intelligence.outreach_overview()

    def polish_partner_drafts(self, *, actor: str, dry_run: bool = False) -> Dict[str, Any]:
        return self.partner_intelligence.polish_existing_drafts(actor=actor, dry_run=dry_run)

    def preview_partner_pitch(self, draft_id: int) -> Dict[str, Any]:
        return self.partner_intelligence.preview_outreach_html(draft_id)

    def draft_partner_follow_up(self, draft_id: int, *, actor: str, force: bool = False) -> Dict[str, Any]:
        return self.partner_intelligence.draft_follow_up(draft_id, actor=actor, force=force)

    def record_partner_opt_out(self, draft_id: int, outbox_id: int, signature: str) -> Dict[str, Any]:
        if not self.partner_intelligence.verify_tracking_signature(
            "optout", draft_id, outbox_id, signature
        ):
            raise PartnerIntelligenceError("Invalid opt-out link.")
        return self.partner_intelligence.record_opt_out(draft_id, outbox_id)

    def record_partner_inbound_reply(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.process_inbound_message(payload, actor=actor)

    def sync_partner_replies(self, *, actor: str) -> Dict[str, Any]:
        inbound = self.partner_intelligence.partner_inbound_config()
        imap_config = self.partner_intelligence.partner_reply_imap_config()
        resend_ready = bool(inbound.get("configured"))
        imap_ready = bool(
            imap_config.get("enabled") and imap_config.get("host")
            and imap_config.get("username") and imap_config.get("password")
        )
        if not resend_ready and not imap_ready:
            raise PartnerIntelligenceError(
                "Reply detection is not configured. Set the Resend inbound reply variables "
                "or the IMAP mailbox variables."
            )
        run_id = self.database.start_automation_run(
            "partner_reply_sync", worker_id=f"{actor}-{secrets.token_hex(4)}"
        )
        try:
            if resend_ready:
                try:
                    result = self.partner_intelligence.sync_partner_replies_from_resend(actor=actor)
                except Exception:
                    if not imap_ready:
                        raise
                    result = self.partner_intelligence.sync_partner_replies_from_imap(actor=actor)
            else:
                result = self.partner_intelligence.sync_partner_replies_from_imap(actor=actor)
        except Exception as exc:
            self.database.finish_automation_run(
                run_id, status="failed", checked=0, succeeded=0, failed=1,
                details={"error": str(exc)[:240]},
            )
            raise
        self.database.finish_automation_run(
            run_id, status="completed" if not result.get("errors") else "partial",
            checked=int(result.get("fetched") or 0),
            succeeded=int(result.get("replied") or 0),
            failed=len(result.get("errors") or []),
            details=result,
        )
        return result

    @staticmethod
    def _discovery_bounded_int(payload: Dict[str, Any], key: str, env_key: str, default: int, low: int, high: int) -> int:
        raw = payload.get(key)
        if raw in (None, ""):
            raw = os.environ.get(env_key, str(default))
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = default
        return max(low, min(high, value))

    def remove_partner_discovery_prospects(
        self, prospect_ids: list[Any], *, actor: str, reason: str = ""
    ) -> Dict[str, Any]:
        return self.partner_intelligence.remove_unreviewed_discovery_prospects(
            prospect_ids, actor=actor, reason=reason
        )

    def run_partner_discovery_cycle(self, *, actor: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = payload or {}
        return self.partner_intelligence.run_discovery_cycle(
            actor=actor,
            max_queries=self._discovery_bounded_int(
                payload, "max_queries", "MIRROR_TALK_PARTNER_DISCOVERY_MAX_QUERIES", 4, 1, 12
            ),
            max_imports=self._discovery_bounded_int(
                payload, "max_imports", "MIRROR_TALK_PARTNER_DISCOVERY_MAX_IMPORTS", 5, 1, 20
            ),
            max_age_days=self._discovery_bounded_int(
                payload, "max_age_days", "MIRROR_TALK_PARTNER_DISCOVERY_MAX_AGE_DAYS", 90, 7, 365
            ),
            query_text=_normalize_text(payload.get("query_text")),
        )

    def partner_discovery_status(self) -> Dict[str, Any]:
        status = self.partner_intelligence.discovery_status()
        return {
            **status,
            "enabled": os.environ.get("MIRROR_TALK_PARTNER_DISCOVERY_ENABLED", "false").strip().lower() == "true",
            "max_queries": self._discovery_bounded_int(
                {}, "max_queries", "MIRROR_TALK_PARTNER_DISCOVERY_MAX_QUERIES", 4, 1, 12
            ),
            "max_imports": self._discovery_bounded_int(
                {}, "max_imports", "MIRROR_TALK_PARTNER_DISCOVERY_MAX_IMPORTS", 5, 1, 20
            ),
            "max_age_days": self._discovery_bounded_int(
                {}, "max_age_days", "MIRROR_TALK_PARTNER_DISCOVERY_MAX_AGE_DAYS", 90, 7, 365
            ),
        }

    def select_partner_contact(self, prospect_id: int, candidate_id: int, *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.select_contact_candidate(prospect_id, candidate_id, actor=actor)

    def select_best_partner_contact(self, prospect_id: int, *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.select_best_contact_candidate(prospect_id, actor=actor)

    def analyze_partner_fit(self, prospect_id: int, *, actor: str, pitch_preferences: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        episodes = self.database.list_episodes()
        context = [{
            "title": item.get("published_title") or item.get("working_title") or item.get("episode_title"),
            "topic": item.get("topic"), "description": item.get("description"),
            "transcript_excerpt": _normalize_text(item.get("transcript_text"))[:1200],
        } for item in episodes[-8:]]
        return self.partner_intelligence.analyze_fit(prospect_id, actor=actor, episode_context=context,
                                                     pitch_preferences=pitch_preferences)

    def draft_partner_pitch(self, prospect_id: int, *, actor: str, preferences: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        preferences = preferences or {}
        self.analyze_partner_fit(prospect_id, actor=actor, pitch_preferences=preferences)
        return self.partner_intelligence.draft_pitch(prospect_id, actor=actor, preferences=preferences)

    def draft_partner_pitches_for_recipients(
        self, prospect_id: int, *, actor: str, candidate_ids: list[Any], preferences: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        preferences = preferences or {}
        self.analyze_partner_fit(prospect_id, actor=actor, pitch_preferences=preferences)
        return self.partner_intelligence.draft_pitch_for_recipients(
            prospect_id, actor=actor, candidate_ids=candidate_ids, preferences=preferences
        )

    def review_partner_pitch(self, draft_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.review_draft(
            draft_id, _normalize_text(payload.get("decision")), actor=actor, reason=_normalize_text(payload.get("reason"))
        )

    def update_partner_pitch(self, draft_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.update_draft(draft_id, payload, actor=actor)

    def select_partner_pitch(self, draft_id: int, *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.select_draft(draft_id, actor=actor)

    def approve_and_handoff_partner_pitch(self, draft_id: int, *, actor: str) -> Dict[str, Any]:
        self.partner_intelligence.select_draft(draft_id, actor=actor)
        self.partner_intelligence.review_draft(draft_id, "approved", actor=actor, reason="Approved in Pitch Studio")
        return self.partner_intelligence.queue_approved_draft(draft_id, actor=actor)

    def handoff_partner_pitch(self, draft_id: int, *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.queue_approved_draft(draft_id, actor=actor)

    def record_partner_outcome(self, prospect_id: int, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        return self.partner_intelligence.record_outcome(prospect_id, payload, actor=actor)

    @staticmethod
    def _partner_stage(prospect: Dict[str, Any]) -> str:
        """Return the human-facing next step for one partner prospect."""
        outreach = prospect.get("outreach") or {}
        if outreach.get("is_outreach"):
            if (outreach.get("follow_up") or {}).get("due"):
                return "follow_up"
            return "outreach"
        readiness = prospect.get("readiness") or {}
        if readiness.get("needs_recipient") is True and not readiness.get("role_inbox_fallback"):
            return "contact"
        if not _normalize_text(prospect.get("contact_name")):
            return "contact"
        if readiness.get("needs_contact_research"):
            return "research"
        if readiness.get("needs_independent_source"):
            return "sources"
        return "pitch"

    def _apollo_live_enabled(self) -> bool:
        key_present = bool(os.environ.get("APOLLO_API_KEY", "").strip())
        enabled = os.environ.get("APOLLO_LIVE_ENRICHMENT_ENABLED", "false").strip().lower() == "true"
        return key_present and enabled

    def run_partner_engine_cycle(
        self,
        *,
        actor: str = "partner-engine",
        max_prospects: int = 3,
    ) -> Dict[str, Any]:
        """Run one bounded, review-first partner research cycle.

        The engine may import candidates, enrich public evidence, score fit,
        discover recipient candidates, and draft pitches. It never selects a
        recipient, approves a draft, or sends a message.
        """
        run_id = self.database.start_automation_run(
            "partner_engine", worker_id=f"partner-engine-{secrets.token_hex(4)}"
        )
        summary: Dict[str, Any] = {
            "started_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "suggestions_imported": 0,
            "prospects_processed": 0,
            "enriched": 0,
            "public_web_runs": 0,
            "public_web_empty": 0,
            "contact_candidates": 0,
            "auto_selected": 0,
            "role_inbox_fallbacks": 0,
            "contact_research_runs": 0,
            "fit_analyzed": 0,
            "recommended_ready": 0,
            "drafts_created": 0,
            "follow_ups_created": 0,
            "discovery": {},
            "errors": [],
        }
        auto_select = os.environ.get(
            "MIRROR_TALK_PARTNER_AUTO_SELECT_HIGH_CONFIDENCE", "false"
        ).strip().lower() == "true"
        try:
            imported_ids: set[int] = set()
            existing_names = {
                _normalize_text(item.get("organisation_name")).casefold()
                for item in self.partner_intelligence.list_prospects()
            }
            for index, signal in enumerate(curated_signals()):
                name = _normalize_text(signal.get("organisation_name")).casefold()
                if not name or name in existing_names:
                    continue
                try:
                    imported = self.import_partner_suggestion(index, actor=actor)
                    if imported.get("id"):
                        imported_ids.add(int(imported["id"]))
                    existing_names.add(name)
                    summary["suggestions_imported"] += 1
                except Exception as exc:
                    summary["errors"].append({"prospect_id": None, "error": f"Suggestion import failed: {exc}"[:240]})

            if os.environ.get("MIRROR_TALK_PARTNER_DISCOVERY_ENABLED", "false").strip().lower() == "true":
                try:
                    discovery_summary = self.run_partner_discovery_cycle(actor=actor, payload={})
                    summary["discovery"] = {
                        key: discovery_summary.get(key)
                        for key in ("queries_added", "queries_run", "fetched", "imported", "skipped", "errors")
                    }
                except Exception as exc:
                    summary["errors"].append({"prospect_id": None, "error": f"Discovery failed: {exc}"[:240]})
            prospects = self.partner_intelligence.list_prospects()

            def needs_engine_work(item: Dict[str, Any]) -> bool:
                stage = self._partner_stage(item)
                if stage in {"contact", "research", "sources"}:
                    return True
                if stage == "pitch":
                    return not any(
                        str(draft.get("status")) in {"draft", "approved", "selected"}
                        for draft in item.get("drafts", [])
                    )
                return False

            candidates = [item for item in prospects if needs_engine_work(item)]
            candidates.sort(key=lambda item: (
                0 if int(item.get("id") or 0) in imported_ids else 1,
                -int(item.get("fit_score") or 0),
                str(item.get("updated_at") or ""),
                int(item.get("id") or 0),
            ))
            limit = max(1, min(25, max(int(max_prospects), len(imported_ids))))
            for prospect in candidates[:limit]:
                prospect_id = int(prospect.get("id") or 0)
                if not prospect_id:
                    continue
                try:
                    existing_domains = {
                        urlsplit(str(item.get("source_url") or "")).netloc.casefold()
                        for item in (prospect.get("evidence") or [])
                        if item.get("source_url")
                    }
                    if _normalize_text(prospect.get("website")) and len(existing_domains) < 2:
                        self.partner_intelligence.enrich_from_free_sources(prospect_id, actor=actor)
                        summary["enriched"] += 1
                    else:
                        summary["enriched"] += 1
                    current = self.partner_intelligence.get_prospect(prospect_id) or {}
                    before_candidates = len(current.get("contact_candidates") or [])
                    if (
                        not _normalize_text(current.get("contact_name"))
                        and not current.get("contact_candidates")
                    ):
                        try:
                            current = self.partner_intelligence.enrich_from_public_web(prospect_id, actor=actor)
                            summary["public_web_runs"] += 1
                        except PartnerIntelligenceError as exc:
                            summary["public_web_runs"] += 1
                            summary["public_web_empty"] += 1
                            logger.info("Partner engine public web found no usable sources for %s: %s", prospect_id, exc)
                        except Exception as exc:
                            summary["errors"].append(
                                {"prospect_id": prospect_id, "error": f"Public web research: {exc}"[:240]}
                            )
                    current = self.partner_intelligence.get_prospect(prospect_id) or {}
                    if not _normalize_text(current.get("contact_name")) and self._apollo_live_enabled():
                        result = self.partner_intelligence.discover_contacts_with_apollo(prospect_id, actor=actor)
                        summary["contact_candidates"] += len(result.get("candidates") or [])
                    current = self.partner_intelligence.get_prospect(prospect_id) or {}
                    summary["contact_candidates"] += max(
                        0, len(current.get("contact_candidates") or []) - before_candidates
                    )
                    if auto_select and not _normalize_text(current.get("contact_name")):
                        candidates_with_email = [
                            candidate for candidate in current.get("contact_candidates", [])
                            if _normalize_text(candidate.get("contact_email"))
                            and _normalize_text(candidate.get("confidence")).lower() == "high"
                        ]
                        named_high = [
                            candidate for candidate in candidates_with_email
                            if candidate.get("recipient_kind") == "named_person"
                        ]
                        role_high = [
                            candidate for candidate in candidates_with_email
                            if candidate.get("recipient_kind") == "role_inbox"
                        ]
                        selected_candidate = None
                        if len(named_high) == 1:
                            selected_candidate = named_high[0]
                        elif (
                            not named_high
                            and len(role_high) == 1
                            and int(current.get("fit_score") or 0) >= ROLE_INBOX_FALLBACK_MIN_FIT
                        ):
                            selected_candidate = role_high[0]
                        if selected_candidate:
                            try:
                                self.partner_intelligence.select_contact_candidate(
                                    prospect_id, int(selected_candidate["id"]), actor=actor
                                )
                                summary["auto_selected"] += 1
                                if selected_candidate.get("recipient_kind") == "role_inbox":
                                    summary["role_inbox_fallbacks"] += 1
                                current = self.partner_intelligence.get_prospect(prospect_id) or {}
                            except PartnerIntelligenceError as exc:
                                logger.info(
                                    "Partner engine skipped auto-select for %s: %s", prospect_id, exc
                                )
                    if (
                        _normalize_text(current.get("contact_name"))
                        and current.get("recipient_kind") != "role_inbox"
                        and not current.get("contact_research")
                    ):
                        self.partner_intelligence.research_contact_from_public_web(prospect_id, actor=actor)
                        summary["contact_research_runs"] += 1
                    current = self.partner_intelligence.analyze_fit(prospect_id, actor=actor)
                    summary["fit_analyzed"] += 1
                    summary["prospects_processed"] += 1
                    if (current.get("recommendation") or {}).get("recommended"):
                        summary["recommended_ready"] += 1
                    readiness = current.get("readiness") or {}
                    has_active_draft = any(
                        str(draft.get("status")) in {"draft", "approved", "selected"}
                        for draft in current.get("drafts", [])
                    )
                    if readiness.get("pitch_ready") and not has_active_draft:
                        self.partner_intelligence.draft_pitch(prospect_id, actor=actor)
                        summary["drafts_created"] += 1
                except Exception as exc:
                    summary["errors"].append({"prospect_id": prospect_id, "error": str(exc)[:240]})
                    logger.warning("Partner engine prospect %s failed: %s", prospect_id, exc)

            # Prepare review-ready follow-up drafts for sent pitches that are due; never sends them.
            for prospect in self.partner_intelligence.list_prospects():
                follow_up = (prospect.get("outreach") or {}).get("follow_up") or {}
                if not follow_up.get("eligible") or not follow_up.get("original_draft_id"):
                    continue
                try:
                    self.partner_intelligence.draft_follow_up(
                        int(follow_up["original_draft_id"]), actor=actor
                    )
                    summary["follow_ups_created"] += 1
                except PartnerIntelligenceError as exc:
                    logger.info(
                        "Partner engine skipped follow-up for prospect %s: %s", prospect.get("id"), exc
                    )
                except Exception as exc:
                    summary["errors"].append({
                        "prospect_id": prospect.get("id"), "error": f"Follow-up: {exc}"[:240],
                    })

            summary["finished_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            self.database.finish_automation_run(
                run_id,
                status="completed" if not summary["errors"] else "partial",
                checked=min(len(candidates), limit),
                succeeded=summary["prospects_processed"],
                failed=len(summary["errors"]),
                details=summary,
            )
            return summary
        except Exception as exc:
            summary["errors"].append({"prospect_id": None, "error": str(exc)[:240]})
            summary["finished_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            try:
                self.database.finish_automation_run(
                    run_id, status="failed", checked=0, succeeded=0, failed=1, details=summary
                )
            except Exception:
                logger.exception("Partner engine run could not be finalized")
            raise

    def _run_partner_engine_cycle_background(self, *, actor: str) -> None:
        try:
            try:
                max_prospects = int(os.environ.get("MIRROR_TALK_PARTNER_ENGINE_MAX_PROSPECTS", "3"))
            except (TypeError, ValueError):
                max_prospects = 3
            self.run_partner_engine_cycle(
                actor=actor, max_prospects=max(1, min(10, max_prospects))
            )
        except Exception:
            logger.exception("Partner engine cycle failed")
        finally:
            with self._partner_engine_lock:
                self._partner_engine_running = False

    def start_partner_engine_cycle(self, *, actor: str = "partner-engine") -> Dict[str, Any]:
        """Start one background research cycle without blocking the request."""
        with self._partner_engine_lock:
            if self._partner_engine_running:
                return {"status": "running"}
            self._partner_engine_running = True
        thread = Thread(
            target=self._run_partner_engine_cycle_background,
            kwargs={"actor": actor},
            name="partner-engine",
            daemon=True,
        )
        self._partner_engine_thread = thread
        thread.start()
        return {"status": "started"}

    def _partner_engine_status_payload(self, latest: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        enabled = os.environ.get("MIRROR_TALK_PARTNER_ENGINE_ENABLED", "false").strip().lower() == "true"
        raw_interval = os.environ.get("MIRROR_TALK_PARTNER_ENGINE_INTERVAL_SECONDS", "86400")
        try:
            interval_seconds = int(float(raw_interval))
        except (TypeError, ValueError):
            interval_seconds = 86400
        return {
            "enabled": enabled,
            "running": bool(self._partner_engine_running),
            "interval_seconds": max(300, interval_seconds),
            "apollo_live_enabled": self._apollo_live_enabled(),
            "auto_select_high_confidence": os.environ.get(
                "MIRROR_TALK_PARTNER_AUTO_SELECT_HIGH_CONFIDENCE", "false"
            ).strip().lower() == "true",
            "discovery_enabled": os.environ.get(
                "MIRROR_TALK_PARTNER_DISCOVERY_ENABLED", "false"
            ).strip().lower() == "true",
            "last_run": latest,
        }

    def _partner_reply_sync_status(self) -> Dict[str, Any]:
        inbound = self.partner_intelligence.partner_inbound_config()
        imap = self.partner_intelligence.partner_reply_imap_config()
        reply_latest = self.database.latest_automation_run("partner_reply_sync")
        resend_ready = bool(inbound.get("configured"))
        imap_ready = bool(
            imap.get("enabled") and imap.get("host")
            and imap.get("username") and imap.get("password")
        )
        if resend_ready:
            return {
                "mode": "resend_inbound",
                "enabled": True,
                "configured": True,
                "reply_to": inbound.get("reply_to", ""),
                "receiving_address": inbound.get("receiving_address", ""),
                "forward_to": ", ".join(inbound.get("forward_to") or []),
                "interval_seconds": inbound.get("interval_seconds"),
                "last_run": reply_latest,
                "imap_fallback_configured": imap_ready,
            }
        if imap_ready:
            return {
                "mode": "imap",
                "enabled": True,
                "configured": True,
                "interval_seconds": imap.get("interval_seconds"),
                "last_run": reply_latest,
            }
        return {
            "mode": "none",
            "enabled": False,
            "configured": False,
            "imap_enabled": bool(imap.get("enabled")),
            "imap_configured": bool(
                imap.get("host") and imap.get("username") and imap.get("password")
            ),
            "interval_seconds": imap.get("interval_seconds"),
            "last_run": reply_latest,
        }

    def partner_engine_status(self) -> Dict[str, Any]:
        """Return the latest autonomous partner research state for operators."""
        latest = self.database.latest_automation_run("partner_engine")
        return {
            **self._partner_engine_status_payload(latest),
            "reply_sync": self._partner_reply_sync_status(),
        }

    def start_partner_engine_worker(self, *, interval_seconds: float | None = None) -> None:
        """Run the autonomous partner engine on a bounded schedule when enabled."""
        if os.environ.get("MIRROR_TALK_PARTNER_ENGINE_ENABLED", "false").strip().lower() != "true":
            return
        if self._partner_engine_worker_thread and self._partner_engine_worker_thread.is_alive():
            return
        raw_interval = os.environ.get("MIRROR_TALK_PARTNER_ENGINE_INTERVAL_SECONDS", "86400")
        try:
            interval = float(interval_seconds if interval_seconds is not None else raw_interval)
        except (TypeError, ValueError):
            interval = 86400.0
        interval = max(300.0, interval)
        self._partner_engine_worker_stop = Event()

        def run() -> None:
            assert self._partner_engine_worker_stop is not None
            while not self._partner_engine_worker_stop.is_set():
                cycle_started = self._utc_stamp()
                cycle_error = ""
                try:
                    latest = self.database.latest_automation_run("partner_engine")
                    due = True
                    stale_seconds = 1800.0
                    try:
                        stale_seconds = max(300.0, float(os.environ.get(
                            "MIRROR_TALK_PARTNER_ENGINE_STALE_SECONDS", "1800"
                        )))
                    except (TypeError, ValueError):
                        stale_seconds = 1800.0
                    if latest and latest.get("started_at"):
                        started = self._parse_datetime_static(latest["started_at"])
                        if started:
                            if started.tzinfo is None:
                                started = started.replace(tzinfo=timezone.utc)
                            age = (
                                datetime.now(timezone.utc) - started.astimezone(timezone.utc)
                            ).total_seconds()
                            if latest.get("status") == "running":
                                if age < stale_seconds:
                                    due = False
                                else:
                                    try:
                                        self.database.finish_automation_run(
                                            int(latest["id"]), status="failed",
                                            details={"error": "Interrupted run marked stale by scheduler."},
                                        )
                                    except Exception:
                                        pass
                                    due = True
                            else:
                                due = age >= interval
                    if due:
                        with self._partner_engine_lock:
                            should_run = not self._partner_engine_running
                            if should_run:
                                self._partner_engine_running = True
                        if should_run:
                            self._run_partner_engine_cycle_background(actor="partner-engine-automation")
                except Exception as exc:
                    cycle_error = str(exc)
                    logger.exception("Partner engine scheduler cycle failed")
                self._record_worker_cycle(
                    "partner_engine",
                    started_at=cycle_started,
                    ok=not cycle_error,
                    error=cycle_error,
                )
                wait_seconds = max(300.0, interval)
                if "locked" in cycle_error.lower():
                    wait_seconds = min(wait_seconds, 30.0)
                self._partner_engine_worker_stop.wait(wait_seconds)

        self._partner_engine_worker_thread = Thread(
            target=run, name="partner-engine-scheduler", daemon=True
        )
        self._partner_engine_worker_thread.start()

    def stop_partner_engine_worker(self, *, timeout_seconds: float = 5.0) -> None:
        if self._partner_engine_worker_stop:
            self._partner_engine_worker_stop.set()
        if self._partner_engine_worker_thread and self._partner_engine_worker_thread.is_alive():
            self._partner_engine_worker_thread.join(timeout=max(0.0, float(timeout_seconds)))

    def start_partner_reply_sync_worker(self) -> None:
        """Poll the configured reply inbox for partner replies when enabled."""
        inbound = self.partner_intelligence.partner_inbound_config()
        config = self.partner_intelligence.partner_reply_imap_config()
        resend_ready = bool(inbound.get("configured"))
        imap_ready = bool(
            config.get("enabled") and config.get("host")
            and config.get("username") and config.get("password")
        )
        if not resend_ready and not imap_ready:
            return
        if self._partner_reply_sync_thread and self._partner_reply_sync_thread.is_alive():
            return
        self._partner_reply_sync_stop = Event()
        interval = float(
            (inbound.get("interval_seconds") if resend_ready else config.get("interval_seconds"))
            or 900
        )
        interval = max(120.0, interval)

        def run() -> None:
            assert self._partner_reply_sync_stop is not None
            while not self._partner_reply_sync_stop.is_set():
                try:
                    self.sync_partner_replies(actor="partner-reply-automation")
                except Exception:
                    logger.exception("Partner reply sync failed")
                self._partner_reply_sync_stop.wait(interval)

        self._partner_reply_sync_thread = Thread(
            target=run, name="partner-reply-sync", daemon=True
        )
        self._partner_reply_sync_thread.start()

    def stop_partner_reply_sync_worker(self, *, timeout_seconds: float = 5.0) -> None:
        if self._partner_reply_sync_stop:
            self._partner_reply_sync_stop.set()
        if self._partner_reply_sync_thread and self._partner_reply_sync_thread.is_alive():
            self._partner_reply_sync_thread.join(timeout=max(0.0, float(timeout_seconds)))

    def start_outbox_worker(self, *, interval_seconds: float = 30.0) -> None:
        """Start one daemon worker that continuously drains due communications."""
        if self._outbox_thread and self._outbox_thread.is_alive():
            return
        self._outbox_stop = Event()
        worker_id = f"web-{secrets.token_hex(6)}"

        def run() -> None:
            assert self._outbox_stop is not None
            while not self._outbox_stop.is_set():
                cycle_started = self._utc_stamp()
                cycle_error = ""
                try:
                    self.process_pending_email_outbox(limit=10, worker_id=worker_id, record_idle=False)
                except Exception as exc:
                    # Attempt details remain in the outbox; the worker must survive
                    # transient provider and database failures.
                    cycle_error = str(exc)
                self._record_worker_cycle(
                    "email_outbox",
                    started_at=cycle_started,
                    ok=not cycle_error,
                    error=cycle_error,
                )
                wait_seconds = max(1.0, float(interval_seconds))
                if "locked" in cycle_error.lower():
                    wait_seconds = max(wait_seconds, 10.0)
                self._outbox_stop.wait(wait_seconds)

        self._outbox_thread = Thread(target=run, name="guest-email-outbox", daemon=True)
        self._outbox_thread.start()

    def stop_outbox_worker(self, *, timeout_seconds: float = 5.0) -> None:
        """Stop the background worker during graceful server shutdown."""
        if self._outbox_stop:
            self._outbox_stop.set()
        if self._outbox_thread and self._outbox_thread.is_alive():
            self._outbox_thread.join(timeout=max(0.0, float(timeout_seconds)))

    def start_learning_worker(self, *, interval_seconds: float | None = None) -> None:
        """Run resilient, idempotent shadow capture and evaluation automation."""
        if os.environ.get("MIRROR_TALK_SHADOW_LEARNING_ENABLED", "true").strip().lower() != "true":
            return
        if self._learning_thread and self._learning_thread.is_alive():
            return
        raw_interval = os.environ.get("MIRROR_TALK_SHADOW_LEARNING_INTERVAL_SECONDS", "3600")
        interval = interval_seconds if interval_seconds is not None else float(raw_interval)
        self._learning_stop = Event()
        analytics_worker_id = f"analytics-{secrets.token_hex(8)}"

        def run() -> None:
            assert self._learning_stop is not None
            while not self._learning_stop.is_set():
                cycle_started = self._utc_stamp()
                cycle_errors: list[str] = []

                def record_error(exc: Exception, message: str) -> None:
                    cycle_errors.append(str(exc))
                    logger.exception(message)

                try:
                    auto_release = os.environ.get(
                        RSS_AUTO_RELEASE_ENABLED_ENV_VAR, "false"
                    ).strip().lower() == "true"
                    self.reconcile_rss_releases(
                        actor="rss-release-automation", apply_lifecycle=auto_release
                    )
                except Exception as exc:
                    record_error(exc, "RSS release reconciliation cycle failed")
                analytics_leader = self._try_acquire_analytics_job_lease(
                    owner_id=analytics_worker_id,
                    lease_seconds=max(300.0, float(interval)),
                )
                if analytics_leader:
                    try:
                        self.podcast_source_monitor.run(actor="podcast-source-automation")
                    except Exception as exc:
                        record_error(exc, "Podcast source monitoring cycle failed")
                    try:
                        self.sync_google_analytics(actor="podcast-analytics-automation")
                    except AnalyticsConnectorError:
                        logger.warning("Private podcast analytics synchronization needs attention")
                    except Exception as exc:
                        record_error(exc, "Private podcast analytics synchronization failed")
                    try:
                        if self.podcast_analytics_connectors.openpodcast_auto_sync_due():
                            self.sync_openpodcast_analytics(actor="podcast-analytics-automation")
                    except AnalyticsConnectorError:
                        safe_status = self.podcast_analytics_connectors.status().get("openpodcast", {})
                        logger.warning(
                            "OpenPodcast analytics synchronization needs attention (%s)",
                            safe_status.get("last_error_code") or "sync_failed",
                        )
                    except Exception as exc:
                        record_error(exc, "OpenPodcast analytics synchronization failed")
                    try:
                        if self.podcast_analytics_connectors.website_player_sync_due():
                            self.sync_website_player_analytics(actor="podcast-analytics-automation")
                    except AnalyticsConnectorError as exc:
                        logger.warning(
                            "Website player analytics synchronization needs attention (%s)",
                            getattr(exc, "code", "") or "sync_failed",
                        )
                    except Exception as exc:
                        record_error(exc, "Website player analytics synchronization failed")
                    try:
                        if self.social_analytics.due():
                            self.social_analytics.collect(actor="podcast-analytics-automation")
                    except Exception as exc:
                        record_error(exc, "Social analytics collection failed")
                    try:
                        if self.social_engagement.due():
                            self.social_engagement.collect(actor="podcast-analytics-automation")
                    except Exception as exc:
                        record_error(exc, "Social post engagement collection failed")
                    try:
                        if self.youtube_attribution.due():
                            self.youtube_attribution.collect(actor="podcast-analytics-automation")
                    except Exception as exc:
                        record_error(exc, "YouTube episode attribution failed")
                try:
                    self._schedule_public_ratings(actor="podcast-analytics-automation")
                except Exception as exc:
                    cycle_errors.append(str(exc))
                    logger.error("Could not schedule public ratings collection")
                try:
                    self.run_shadow_learning_cycle(actor="shadow-learning-automation")
                    self.run_recommendation_learning_cycle(actor="learning-automation")
                except sqlite3.OperationalError as exc:
                    if "locked" in str(exc).lower():
                        cycle_errors.append(str(exc))
                        logger.warning("Learning cycle deferred because the database was busy; it will retry next cycle")
                    else:
                        record_error(exc, "Shadow learning observation cycle failed")
                except Exception as exc:
                    record_error(exc, "Shadow learning observation cycle failed")
                cycle_error = "; ".join(cycle_errors)
                self._record_worker_cycle(
                    "learning",
                    started_at=cycle_started,
                    ok=not cycle_errors,
                    error=cycle_error,
                )
                wait_seconds = max(60.0, float(interval))
                if "locked" in cycle_error.lower():
                    wait_seconds = min(wait_seconds, 30.0)
                self._learning_stop.wait(wait_seconds)

        self._learning_thread = Thread(target=run, name="recommendation-shadow-learning", daemon=True)
        self._learning_thread.start()

    def _schedule_public_ratings(self, *, actor: str) -> dict[str, str]:
        if not self.public_ratings.due():
            return {"status": "not_due"}
        # Scheduled and user-initiated refreshes share a lease across web replicas.
        if not self._try_acquire_analytics_job_lease(
            owner_id=f"ratings-{secrets.token_hex(8)}", lease_seconds=300, job_key="apple-public-ratings",
        ):
            return {"status": "already_scheduled"}

        def collect() -> None:
            try:
                outcome = self.public_ratings.run(actor=actor)
            except Exception:
                logger.error("Public ratings collection failed before completion")
                return
            if outcome.get("error_code"):
                logger.warning("Public ratings collection needs attention (%s)", outcome["error_code"])

        Thread(target=collect, name="apple-public-ratings", daemon=True).start()
        return {"status": "scheduled"}

    def _try_acquire_analytics_job_lease(
        self, *, owner_id: str, lease_seconds: float, job_key: str = "podcast-analytics-cycle"
    ) -> bool:
        """Elect one web replica for a bounded analytics collection window."""
        now = datetime.now(timezone.utc)
        lease_until = now + timedelta(seconds=max(60.0, float(lease_seconds)))
        now_text = now.isoformat().replace("+00:00", "Z")
        lease_text = lease_until.isoformat().replace("+00:00", "Z")
        with connect_database(self.db_path) as conn:
            before = conn.total_changes
            conn.execute(
                """INSERT INTO analytics_job_leases
                   (job_key, owner_id, acquired_at, lease_until, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(job_key) DO UPDATE SET
                     owner_id=excluded.owner_id, acquired_at=excluded.acquired_at,
                     lease_until=excluded.lease_until, updated_at=excluded.updated_at
                   WHERE analytics_job_leases.lease_until <= excluded.acquired_at""",
                (job_key, owner_id, now_text, lease_text, now_text),
            )
            acquired = conn.total_changes > before
            conn.commit()
        return acquired

    def stop_learning_worker(self, *, timeout_seconds: float = 5.0) -> None:
        if self._learning_stop:
            self._learning_stop.set()
        if self._learning_thread and self._learning_thread.is_alive():
            self._learning_thread.join(timeout=max(0.0, float(timeout_seconds)))

    def start_transcript_worker(self, *, interval_seconds: float | None = None) -> None:
        """Poll for transcripts and import only previously approved source links."""
        if os.environ.get(TRANSCRIPT_AUTO_SYNC_ENABLED_ENV_VAR, "false").strip().lower() != "true":
            return
        if self._build_ask_mirror_talk_client() is None:
            return
        if self._transcript_thread and self._transcript_thread.is_alive():
            return
        raw_interval = os.environ.get(TRANSCRIPT_AUTO_SYNC_INTERVAL_ENV_VAR, "900")
        interval = interval_seconds if interval_seconds is not None else float(raw_interval)
        self._transcript_stop = Event()

        def run() -> None:
            assert self._transcript_stop is not None
            while not self._transcript_stop.is_set():
                cycle_started = self._utc_stamp()
                cycle_error = ""
                try:
                    self.sync_ask_mirror_talk_transcripts(
                        overwrite_existing=False,
                        approved_sources_only=True,
                        actor="transcript-sync-automation",
                    )
                except Exception as exc:
                    cycle_error = str(exc)
                    logger.exception("Approved transcript synchronization cycle failed")
                self._record_worker_cycle(
                    "transcript_sync",
                    started_at=cycle_started,
                    ok=not cycle_error,
                    error=cycle_error,
                )
                wait_seconds = max(60.0, float(interval))
                if "locked" in cycle_error.lower():
                    wait_seconds = min(wait_seconds, 15.0)
                self._transcript_stop.wait(wait_seconds)

        self._transcript_thread = Thread(
            target=run, name="approved-transcript-sync", daemon=True
        )
        self._transcript_thread.start()

    def stop_transcript_worker(self, *, timeout_seconds: float = 5.0) -> None:
        if self._transcript_stop:
            self._transcript_stop.set()
        if self._transcript_thread and self._transcript_thread.is_alive():
            self._transcript_thread.join(timeout=max(0.0, float(timeout_seconds)))

    @staticmethod
    def _payload_cache_ttl(cache_key: str) -> float:
        """Return a short cache TTL for expensive dashboard payloads."""
        if cache_key == "planning_ai_copilot":
            return 0.0
        # Increased from 15s to 5 minutes for better performance
        # The enrichment process is expensive, so we cache longer
        return 300.0

    def _get_cached_payload(self, cache_key: str) -> Optional[Dict[str, Any]]:
        """Return a recent cached payload when it is still fresh enough to reuse."""
        ttl_seconds = self._payload_cache_ttl(cache_key)
        if ttl_seconds <= 0:
            return None
        cached = self._payload_cache.get(cache_key)
        if not cached:
            return None
        cached_at, payload = cached
        if (monotonic() - cached_at) > ttl_seconds:
            self._payload_cache.pop(cache_key, None)
            return None
        return dict(payload)

    def _store_cached_payload(self, cache_key: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Remember a payload briefly so repeated first-load refreshes are lighter."""
        ttl_seconds = self._payload_cache_ttl(cache_key)
        if ttl_seconds > 0:
            self._payload_cache[cache_key] = (monotonic(), dict(payload))
        return payload

    def _invalidate_payload_cache(self, *cache_keys: str) -> None:
        """Drop stale cached page payloads after writes mutate dashboard state."""
        if not cache_keys:
            self._payload_cache.clear()
            return
        workspace_keys = {
            "guests", "guests_lite", "operations", "planning", "planning_compact",
            "planning_ai_copilot",
        }
        keys_to_drop = set(cache_keys)
        # Every workspace payload embeds cross-domain workflow/action-queue
        # projections. Invalidate all of them together rather than serving a
        # stale queue for up to five minutes.
        if keys_to_drop & workspace_keys:
            keys_to_drop |= workspace_keys
        for cache_key in keys_to_drop:
            self._payload_cache.pop(cache_key, None)

    def _calendar_sync_enabled(self) -> bool:
        """Return whether Google Calendar sync is configured without crashing the page on config errors."""
        try:
            return self._build_google_calendar_client() is not None
        except WebInterfaceError:
            return False

    @staticmethod
    def _episode_number_parts(value: Any) -> Optional[Dict[str, Any]]:
        """Parse common episode number labels while preserving their display format."""
        text = _normalize_text(value)
        if not text:
            return None
        matches = list(re.finditer(r"\d+", text))
        if not matches:
            return None
        match = matches[-1]
        return {
            "number": int(match.group(0)),
            "width": len(match.group(0)),
            "prefix": text[: match.start()],
            "suffix": text[match.end() :],
            "plain": text == match.group(0),
        }

    @classmethod
    def _episode_number_value(cls, value: Any) -> Optional[int]:
        parts = cls._episode_number_parts(value)
        return int(parts["number"]) if parts else None

    @classmethod
    def _format_episode_number(cls, number: int, template: Any = "") -> str:
        parts = cls._episode_number_parts(template)
        if not parts or parts.get("plain"):
            return str(number)
        number_text = str(number).zfill(int(parts.get("width") or 0))
        return f"{parts.get('prefix', '')}{number_text}{parts.get('suffix', '')}"

    def _next_legacy_episode_number(self, current_episode_id: Any = None, target_release_date: str = "") -> str:
        """Return the next episode number from date-credible release history."""
        current_id = str(current_episode_id or "").strip()
        episodes = [
            episode
            for episode in self.database.list_episodes()
            if not current_id or str(episode.get("id") or "").strip() != current_id
        ]
        reference_dt = self._parse_datetime_static(target_release_date) if _normalize_text(target_release_date) else None
        reference_dt = reference_dt or datetime.now(timezone.utc).replace(tzinfo=None)

        credible_rows: list[tuple[datetime, int, str, Dict[str, Any]]] = []
        for episode in episodes:
            number_text = _normalize_text(episode.get("legacy_episode_number"))
            number = self._episode_number_value(number_text)
            if number is None:
                continue
            release_dt = self._parse_datetime_static(episode.get("release_date"))
            if not release_dt or release_dt > reference_dt:
                continue
            release_status = _normalize_text(episode.get("release_status")).lower()
            source_type = _normalize_text(episode.get("source_type")).lower()
            if release_status not in {"released", "scheduled"} and source_type != "released_archive":
                continue
            credible_rows.append((release_dt, number, number_text, episode))

        if not credible_rows:
            return ""

        credible_rows.sort(key=lambda item: (item[0], item[1]), reverse=True)
        latest_date = credible_rows[0][0].date()
        latest_number = credible_rows[0][1]
        latest_template = credible_rows[0][2]
        candidate = latest_number + 1

        # Only skip numbers already used in the same date-aware release history.
        # This avoids jumping through polluted future/import ranges.
        scoped_numbers = {number for release_dt, number, _number_text, _episode in credible_rows if release_dt.date() <= latest_date}
        while candidate in scoped_numbers:
            candidate += 1
        return self._format_episode_number(candidate, latest_template)

    def _suggest_episode_priority_score(self, payload: Dict[str, Any]) -> float:
        """Return a lightweight default priority score for planning records."""
        release_status = _normalize_text(payload.get("release_status")).lower()
        production_status = _normalize_text(payload.get("production_status")).lower()
        promotion_status = _normalize_text(payload.get("promotion_status")).lower()

        if release_status == "released" or production_status == "released":
            return 10.0
        if release_status == "scheduled":
            return 8.0
        if production_status == "ready" and promotion_status == "ready":
            return 8.0
        if production_status == "ready":
            return 7.0
        if production_status == "editing":
            return 6.0
        if production_status == "recorded":
            return 5.0
        return 3.0

    def _team_members_payload(self) -> list[Dict[str, str]]:
        """Expose active persisted identities without credential material."""
        return [
            {"username": row["username"], "label": row["display_name"] or row["username"], "role": row["role"]}
            for row in self.accounts.list_accounts() if row["is_active"]
        ]

    @staticmethod
    def _action_priority(score: int) -> str:
        if score >= 90:
            return "urgent"
        if score >= 70:
            return "high"
        return "normal"

    def _build_action_queue(self, *, limit: Optional[int] = None) -> Dict[str, Any]:
        """Build one deterministic next-action queue across the three workspaces."""
        reference = datetime.now()
        guests = self.database.get_all_guests()
        interviews = self.database.list_interviews()
        episodes = [self._normalize_episode_record(item) for item in self.database.list_episodes()]
        rss_release_evidence = self.database.list_rss_release_evidence_by_episode()
        latest_applications = self.database.list_latest_guest_applications()
        release_heads_up_outbox = self.database.list_release_heads_up_outbox()
        post_release_activity = self._post_release_activity_indexes()
        reminder_ids = {
            int(item["id"])
            for item in self.get_due_weekly_reminders(reference=reference)
            if item.get("id") is not None
        }
        items: list[Dict[str, Any]] = []
        link_indexes: Optional[Dict[str, Dict[str, Dict[Any, list[Dict[str, Any]]]]]] = None

        def add_item(
            *,
            key: str,
            domain: str,
            title: str,
            next_action: str,
            reason: str,
            href: str,
            action_label: str,
            owner: Any,
            score: int,
            due_at: Any = None,
            bucket: str = "active",
        ) -> None:
            normalized_owner = _normalize_text(owner)
            items.append(
                {
                    "key": key,
                    "domain": domain,
                    "title": title,
                    "next_action": next_action,
                    "reason": reason,
                    "href": href,
                    "action_label": action_label,
                    "owner": normalized_owner,
                    "assignment_state": "assigned" if normalized_owner else "unassigned",
                    "priority": self._action_priority(score),
                    "priority_score": score,
                    "due_at": due_at,
                    "bucket": bucket,
                }
            )

        for guest in guests:
            guest_id = int(guest.get("id") or 0)
            application = latest_applications.get(guest_id) or {}
            application_status = _normalize_text(application.get("status")).lower()
            guest_title = _normalize_text(guest.get("full_name") or guest.get("name")) or "Guest application"
            if link_indexes is None:
                link_indexes = self._build_guest_link_indexes(interviews, episodes)
            link_keys = self._guest_link_keys(guest)
            linked_interviews_for_guest = self._linked_guest_records(link_indexes["interviews"], link_keys)
            if application_status == "needs_information":
                add_item(
                    key=f"guest:{guest_id}:needs_information", domain="guest", title=guest_title,
                    next_action="Review requested information",
                    reason="The team is waiting for the guest to provide the requested details.",
                    href=f"/dashboard?{urlencode({'q': guest_title})}", action_label="Review application",
                    owner=guest.get("owner"), score=84, due_at=application.get("submitted_at"),
                )
                continue
            if application_status == "accepted":
                has_active_interview = any(
                    _normalize_text(item.get("status")).lower() != "cancelled"
                    for item in linked_interviews_for_guest
                )
                if not has_active_interview:
                    add_item(
                        key=f"guest:{guest_id}:schedule", domain="guest", title=guest_title,
                        next_action="Schedule interview",
                        reason="The guest is accepted but has no active interview booked.",
                        href=f"/operations?{urlencode({'q': guest_title})}", action_label="Schedule interview",
                        owner=guest.get("owner"), score=88, due_at=application.get("submitted_at"),
                    )
                continue
            # Review Queue is for intake only. Downstream records are maintained
            # independently, so is_processed may still be false after the guest
            # has moved into interview operations or episode planning.
            if (
                bool(guest.get("is_processed"))
                or application_status not in {
                    "submitted",
                    "triage",
                }
            ):
                continue
            has_downstream_work = bool(
                self._linked_guest_records(link_indexes["interviews"], link_keys)
                or self._linked_guest_records(link_indexes["episodes"], link_keys)
            )
            if has_downstream_work:
                continue
            submitted_at = self._parse_datetime_static(application.get("submitted_at"))
            age_days = max(0, (reference - submitted_at).days) if submitted_at else 0
            score = 95 if age_days >= 7 else 68
            title = _normalize_text(guest.get("full_name") or guest.get("name")) or "Guest application"
            next_action = "Review guest application"
            reason = (
                f"Waiting {age_days} days; the 7-day review SLA is breached."
                if age_days >= 7
                else f"Application is waiting for an editorial decision ({age_days} days old)."
            )
            add_item(
                key=f"guest:{guest_id}",
                domain="guest",
                title=title,
                next_action=next_action,
                reason=reason,
                href=f"/dashboard?{urlencode({'q': title})}",
                action_label="Review guest",
                owner=guest.get("owner"),
                score=score,
                due_at=application.get("submitted_at"),
            )

        for candidate in self.database.list_identity_merge_candidates():
            match_type = _normalize_text(candidate.get("match_type")) or "same_name"
            match_value = _normalize_text(candidate.get("match_value"))
            members = candidate.get("guests") or []
            if len(members) < 2:
                continue
            names = [
                _normalize_text(member.get("full_name") or member.get("name"))
                or _normalize_text(member.get("email"))
                or f"Guest #{member.get('id')}"
                for member in members
            ]
            member_names = {
                _normalize_text(member.get("normalized_name"))
                for member in members
                if _normalize_text(member.get("normalized_name"))
            }
            # A shared agency inbox can legitimately belong to several different
            # people. Only queue groups whose members resolve to the same person.
            if match_type == "exact_email" and len(member_names) > 1:
                continue
            match_label = "shared email" if match_type == "exact_email" else "same name"
            title = f"Duplicate guest: {names[0]}"
            if len(names) > 1:
                title += f" (+{len(names) - 1} more)"
            add_item(
                key=f"guest_identity:{match_type}:{match_value}",
                domain="guest",
                title=title,
                next_action="Review duplicate guest identity",
                reason=(
                    f"{len(members)} active guest records share this {match_label}. "
                    "Compare application history and merge only after verifying identity."
                ),
                href="/dashboard?duplicate_review=1",
                action_label="Review duplicates",
                owner=None,
                score=72 if match_type == "exact_email" else 64,
                bucket="duplicate",
            )

        for interview in interviews:
            interview_id = int(interview.get("id") or 0)
            status = _normalize_text(interview.get("status")).lower()
            confirmation = _normalize_text(interview.get("confirmation_status")).lower()
            scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
            if scheduled_for:
                comparison_reference = self._align_reference_datetime(reference, scheduled_for)
                days_until = (scheduled_for - comparison_reference).total_seconds() / 86400
            else:
                days_until = None
            guest_name = _normalize_text(interview.get("guest_name")) or "Interview"
            href = f"/operations?{urlencode({'q': guest_name})}"
            # Cancelled bookings are terminal workflow records, not normal work
            # queue items. Any stale calendar event is already surfaced in the
            # dedicated Booking Safety alert area.
            if status == "cancelled":
                continue
            if _normalize_text(interview.get("calendar_event_id")) and (
                confirmation in {"declined", "reschedule_requested"}
            ):
                add_item(
                    key=f"interview:{interview_id}:calendar",
                    domain="interview",
                    title=guest_name,
                    next_action="Reconcile calendar hold",
                    reason="The booking decision and linked calendar event no longer agree.",
                    href=href,
                    action_label="Resolve booking",
                    owner=interview.get("owner"),
                    score=100,
                    due_at=interview.get("scheduled_for"),
                )
                continue
            if confirmation == "declined" or days_until is None or days_until < -1:
                continue
            if interview_id in reminder_ids:
                add_item(
                    key=f"interview:{interview_id}:reminder",
                    domain="interview",
                    title=guest_name,
                    next_action="Review and send confirmation reminder",
                    reason="This interview is inside the weekly reminder window.",
                    href=href,
                    action_label="Review reminder",
                    owner=interview.get("owner"),
                    score=88 if confirmation == "pending" else 78,
                    due_at=interview.get("scheduled_for"),
                )
            elif days_until <= 7 and confirmation != "confirmed":
                add_item(
                    key=f"interview:{interview_id}:confirmation",
                    domain="interview",
                    title=guest_name,
                    next_action="Confirm interview details",
                    reason=f"Interview is due in {max(0, int(days_until))} days and is still {confirmation or 'pending'}.",
                    href=href,
                    action_label="Open interview",
                    owner=interview.get("owner"),
                    score=92,
                    due_at=interview.get("scheduled_for"),
                )

        # Group unreleased records that share the same guest and title so the
        # queue surfaces one review decision instead of four competing ones.
        duplicate_primary_by_id: Dict[int, tuple[int, int]] = {}
        duplicate_groups: Dict[tuple[str, str], list[Dict[str, Any]]] = {}
        for candidate in episodes:
            candidate_id = int(candidate.get("id") or 0)
            if not candidate_id:
                continue
            if _normalize_text(candidate.get("release_status")).lower() == "released":
                continue
            if _normalize_text(candidate.get("editorial_disposition") or "active").lower() != "active":
                continue
            if rss_release_evidence.get(candidate_id):
                continue
            title_key = self._episode_match_key(
                candidate.get("episode_title") or candidate.get("working_title")
            )
            guest_key = (
                _normalize_text(candidate.get("guest_email")).casefold()
                or self._episode_match_key(candidate.get("guest_name"))
            )
            if not title_key or not guest_key:
                continue
            duplicate_groups.setdefault((guest_key, title_key), []).append(candidate)
        for group in duplicate_groups.values():
            if len(group) < 2:
                continue
            primary = max(
                group,
                key=lambda item: (
                    _normalize_text(item.get("release_status")).lower() == "scheduled",
                    _normalize_text(item.get("production_status")).lower() == "ready",
                    _normalize_text(item.get("promotion_status")).lower() == "ready",
                    int(item.get("id") or 0),
                ),
            )
            primary_id = int(primary.get("id") or 0)
            for duplicate in group:
                duplicate_id = int(duplicate.get("id") or 0)
                if duplicate_id:
                    duplicate_primary_by_id[duplicate_id] = (primary_id, len(group))

        for episode in episodes:
            episode_id = int(episode.get("id") or 0)
            release_status = _normalize_text(episode.get("release_status")).lower()
            production_status = _normalize_text(episode.get("production_status")).lower()
            promotion_status = _normalize_text(episode.get("promotion_status")).lower()
            disposition = _normalize_text(episode.get("editorial_disposition") or "active").lower()
            if disposition != "active":
                continue
            title = _normalize_text(episode.get("episode_title")) or _normalize_text(episode.get("guest_name")) or "Episode"
            if release_status == "released":
                if rss_release_evidence.get(episode_id):
                    continue
                checklist = self._build_post_release_checklist(
                    episode,
                    activity=post_release_activity,
                )
                if checklist and checklist["status"] != "complete":
                    open_steps = [
                        step for step in checklist["steps"]
                        if step.get("required", True) and not step.get("done")
                    ]
                    if open_steps:
                        step = open_steps[0]
                        release_dt = self._parse_datetime_static(episode.get("release_date"))
                        days_since_release = (reference - release_dt).days if release_dt else None
                        score = 86 if step["key"] == "release_heads_up" else 76
                        if days_since_release is not None and days_since_release > 14:
                            score = max(50, score - min(20, (days_since_release - 14) // 3))
                        add_item(
                            key=f"post-release:episode:{episode_id}",
                            domain="episode",
                            title=title,
                            next_action=step.get("action") or "Finish post-release follow-through",
                            reason=(
                                "Released episode follow-through is incomplete: "
                                + ", ".join(str(item.get("label") or item.get("key")) for item in open_steps[:3])
                                + (f" (+{len(open_steps) - 3} more)." if len(open_steps) > 3 else ".")
                            ),
                            href=step.get("href") or f"/planning#post-release-{episode_id}",
                            action_label="Finish follow-through",
                            owner=episode.get("owner"),
                            score=score,
                            due_at=episode.get("release_date"),
                        )
                continue
            href = f"/planning?{urlencode({'tab': 'release_planning', 'episode_id': episode_id})}"
            release_date = self._parse_datetime_static(episode.get("release_date"))
            days_until_release = (release_date - reference).total_seconds() / 86400 if release_date else None
            readiness = build_promotion_readiness(episode)
            rss_evidence = rss_release_evidence.get(episode_id)
            if rss_evidence:
                # A unique episode link in the canonical feed is sufficient to
                # remove the episode from the operational scheduling queue. Any
                # lifecycle cleanup remains explicit in RSS reconciliation.
                continue
            interview_date = self._parse_datetime_static(episode.get("interview_date"))
            age_days = (reference - interview_date).days if interview_date else None
            duplicate_info = duplicate_primary_by_id.get(episode_id)
            if duplicate_info:
                primary_id, group_size = duplicate_info
                lead = (
                    "This record is the strongest candidate to keep."
                    if episode_id == primary_id
                    else f"This record duplicates episode #{primary_id}."
                )
                add_item(
                    key=f"episode:{episode_id}:duplicate",
                    domain="episode",
                    title=title,
                    next_action="Review duplicate episode group",
                    reason=(
                        f"{group_size} records share this guest and title. {lead} "
                        "Keep one canonical episode and archive the others before scheduling."
                    ),
                    href=f"/planning?{urlencode({'q': title})}",
                    action_label="Review duplicates",
                    owner=episode.get("owner"),
                    score=45,
                    due_at=episode.get("interview_date"),
                    bucket="duplicate",
                )
                continue
            if promotion_status == "released" and release_status != "released":
                add_item(
                    key=f"episode:{episode_id}:status",
                    domain="episode",
                    title=title,
                    next_action="Reconcile release status",
                    reason="Promotion is marked released but the release status is still unplanned.",
                    href=href,
                    action_label="Fix status",
                    owner=episode.get("owner"),
                    score=65,
                    due_at=episode.get("release_date") or episode.get("interview_date"),
                    bucket="data_quality",
                )
                continue
            if release_status == "unplanned" and not release_date and age_days is not None and age_days > 540:
                years = max(1, age_days // 365)
                add_item(
                    key=f"episode:{episode_id}:backlog",
                    domain="episode",
                    title=title,
                    next_action="Review legacy backlog",
                    reason=(
                        f"Recorded about {years} year{'s' if years != 1 else ''} ago and still unscheduled. "
                        "Archive, revive, or schedule it deliberately."
                    ),
                    href=href,
                    action_label="Review backlog",
                    owner=episode.get("owner"),
                    score=30,
                    due_at=episode.get("interview_date"),
                    bucket="backlog",
                )
                continue
            if release_status == "scheduled" and (days_until_release is None or days_until_release <= 14):
                if readiness.get("blockers"):
                    blockers = ", ".join(str(item) for item in readiness["blockers"][:2])
                    add_item(
                        key=f"episode:{episode_id}:readiness",
                        domain="episode",
                        title=title,
                        next_action="Resolve release blockers",
                        reason=f"Scheduled release is approaching; still blocked by {blockers}.",
                        href=href,
                        action_label="Fix episode",
                        owner=episode.get("owner"),
                        score=98 if days_until_release is not None and days_until_release <= 3 else 90,
                        due_at=episode.get("release_date"),
                    )
                else:
                    heads_up = release_heads_up_outbox.get(f"episode:{episode_id}")
                    heads_up_matches_release = bool(
                        heads_up
                        and _normalize_text(heads_up.get("idempotency_key")).endswith(
                            f":{_normalize_text(episode.get('release_date'))}"
                        )
                    )
                    heads_up_status = _normalize_text((heads_up or {}).get("status")).lower()
                    if not heads_up_matches_release or heads_up_status in {"failed", "dead_letter", "cancelled"}:
                        reason = (
                            "The previous notice failed or was cancelled; review it before queueing another delivery."
                            if heads_up_status in {"failed", "dead_letter", "cancelled"}
                            else "The release is within 14 days and the guest notice has not been sent or scheduled."
                        )
                        add_item(
                            key=f"episode:{episode_id}:release-heads-up",
                            domain="episode",
                            title=title,
                            next_action="Review guest release heads-up",
                            reason=reason,
                            href=f"/planning?{urlencode({'tab': 'release_planning', 'episode_id': episode_id, 'action': 'release_heads_up'})}",
                            action_label="Review heads-up",
                            owner=episode.get("owner"),
                            score=86,
                            due_at=episode.get("release_date"),
                        )
                    else:
                        add_item(
                            key=f"episode:{episode_id}:release",
                            domain="episode",
                            title=title,
                            next_action="Verify release execution",
                            reason="The episode is scheduled, release-ready, and the guest notice is handled.",
                            href=href,
                            action_label="Open release plan",
                            owner=episode.get("owner"),
                            score=82,
                            due_at=episode.get("release_date"),
                        )
            elif production_status == "ready" and release_status != "scheduled":
                add_item(
                    key=f"episode:{episode_id}:schedule",
                    domain="episode",
                    title=title,
                    next_action="Choose a release slot",
                    reason="Production is ready but no release date is committed.",
                    href=href,
                    action_label="Schedule episode",
                    owner=episode.get("owner"),
                    score=76 if promotion_status == "ready" else 70,
                    due_at=episode.get("interview_date"),
                )
            elif production_status in {"recorded", "editing"} or promotion_status == "needs_assets":
                next_action = "Complete promotional assets" if promotion_status == "needs_assets" else "Advance production"
                add_item(
                    key=f"episode:{episode_id}:production",
                    domain="episode",
                    title=title,
                    next_action=next_action,
                    reason="This episode is active in the production backlog.",
                    href=href,
                    action_label="Open episode",
                    owner=episode.get("owner"),
                    score=58,
                    due_at=episode.get("interview_date"),
                )

        def due_sort_value(item: Dict[str, Any]) -> datetime:
            parsed = self._parse_datetime_static(item.get("due_at"))
            return parsed or datetime.max

        items.sort(
            key=lambda item: (
                -int(item["priority_score"]),
                due_sort_value(item),
                item["domain"],
                item["title"].casefold(),
            )
        )
        total = len(items)
        global_limit = total if limit is None else max(1, int(limit))
        visible_by_key = {item["key"]: item for item in items[:global_limit]}
        # Keep the queue globally prioritized while guaranteeing that each
        # workspace filter has useful candidates even when one domain has a
        # large overdue backlog.
        for domain in ("guest", "interview", "episode"):
            domain_items = [item for item in items if item["domain"] == domain][:12]
            visible_by_key.update({item["key"]: item for item in domain_items})
        visible = sorted(
            visible_by_key.values(),
            key=lambda item: (
                -int(item["priority_score"]),
                due_sort_value(item),
                item["domain"],
                item["title"].casefold(),
            ),
        )
        return {
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "items": visible,
            "total": total,
            "remaining": max(total - len(visible), 0),
            "counts": {
                "urgent": sum(1 for item in items if item["priority"] == "urgent"),
                "unassigned": sum(1 for item in items if item["assignment_state"] == "unassigned"),
                "guest": sum(1 for item in items if item["domain"] == "guest"),
                "interview": sum(1 for item in items if item["domain"] == "interview"),
                "episode": sum(1 for item in items if item["domain"] == "episode"),
                "active": sum(1 for item in items if item.get("bucket", "active") == "active"),
                "backlog": sum(1 for item in items if item.get("bucket") == "backlog"),
                "duplicate": sum(1 for item in items if item.get("bucket") == "duplicate"),
                "data_quality": sum(1 for item in items if item.get("bucket") == "data_quality"),
            },
        }

    def list_guests(self, skip_expensive_enrichment: bool = False) -> Dict[str, Any]:
        """Return all guests for the frontend.
        
        Args:
            skip_expensive_enrichment: If True, skip AI scoring and heavy processing
                                       for faster responses (used after quick saves)
        """
        cache_key = "guests" if not skip_expensive_enrichment else "guests_lite"
        cached = self._get_cached_payload(cache_key)
        if cached is not None:
            return cached
        
        episodes = [self._normalize_episode_record(episode) for episode in self.database.list_episodes()]
        interviews = self.database.list_interviews()
        
        # Get raw guests first
        raw_guests = self.database.get_all_guests()
        
        # Conditionally apply expensive AI enrichment
        if skip_expensive_enrichment:
            # Fast path: skip AI scoring
            guests = [serialize_guest(guest) for guest in raw_guests]
        else:
            # Full path: include AI recommendations
            guests = [serialize_guest(guest) for guest in enrich_guests_with_recommendations(raw_guests)]
        
        # Build guest context (optimized to reuse episodes/interviews lists)
        link_indexes = self._build_guest_link_indexes(interviews, episodes)
        application_summaries = self.database.list_guest_application_summaries()
        for guest in guests:
            latest_application = application_summaries.get(int(guest["id"]))
            if latest_application:
                submitted_at = self._parse_datetime_static(latest_application.get("submitted_at"))
                age_days = max(0, (datetime.now() - submitted_at).days) if submitted_at else None
                guest["application_summary"] = {
                    "id": latest_application["id"],
                    "source": latest_application["source"],
                    "status": latest_application["status"],
                    "submitted_at": latest_application["submitted_at"],
                    "age_days": age_days,
                    "sla_breached": bool(
                        age_days is not None
                        and age_days >= 7
                        and latest_application["status"] in {"submitted", "triage"}
                    ),
                    "submission_count": int(latest_application.get("submission_count") or 1),
                }
            else:
                guest["application_summary"] = None
            link_keys = self._guest_link_keys(guest)
            guest_interviews = self._linked_guest_records(link_indexes["interviews"], link_keys)
            guest_episodes = self._linked_guest_records(link_indexes["episodes"], link_keys)
            if not skip_expensive_enrichment:
                guest["promotion_profile"] = self._build_guest_promotion_profile(guest)
            guest["planning_summary"] = self._build_guest_planning_summary(
                guest, episodes, linked_episodes=guest_episodes
            )
            guest["workflow_context"] = self._build_guest_workflow_context(
                guest,
                interviews,
                episodes,
                linked_interviews=guest_interviews,
                linked_episodes=guest_episodes,
                application_status=str((latest_application or {}).get("status") or ""),
            )
            guest["workflow"] = build_guest_workflow(
                guest,
                guest.get("application_summary"),
                guest_interviews,
                guest_episodes,
            )
            guest["dashboard_processed"] = bool(guest["workflow_context"].get("dashboard_processed"))
            guest["dashboard_status"] = guest["workflow_context"].get("dashboard_status") or (
                "processed" if guest.get("is_processed") else "unprocessed"
            )
            guest["dashboard_status_label"] = guest["workflow_context"].get("dashboard_status_label") or (
                guest.get("email_status") or ("processed" if guest.get("is_processed") else "unprocessed")
            )
        
        processed_count = sum(1 for guest in guests if guest.get("dashboard_processed"))
        
        result = {
            "guests": guests,
            "stats": {
                "total": len(guests),
                "processed": processed_count,
                "unprocessed": len(guests) - processed_count,
            },
            "email_stats": self.database.get_email_stats(),
            "email_enabled": self._build_email_manager().is_configured(),
            "application_stats": {
                status: sum(1 for guest in guests if (guest.get("application_summary") or {}).get("status") == status)
                for status in ("submitted", "triage", "needs_information", "accepted", "declined", "withdrawn")
            },
            "action_queue": self._build_action_queue(),
            "team_members": self._team_members_payload(),
        }
        
        # Only include recommendation stats if we did the expensive enrichment
        if not skip_expensive_enrichment:
            result["recommendation_stats"] = build_guest_recommendation_stats(guests)
            result["recommendation_evaluation"] = evaluate_guest_recommendations(guests)
        else:
            # The fast path skips attaching per-guest scoring to the payload, but
            # the dashboard's AI summary must still show real (advisory) numbers
            # instead of a misleading set of zeros.
            scored_guests = enrich_guests_with_recommendations(guests)
            result["recommendation_stats"] = build_guest_recommendation_stats(scored_guests)
            result["recommendation_evaluation"] = evaluate_guest_recommendations(scored_guests)
        
        return self._store_cached_payload(cache_key, result)

    def list_operations(self) -> Dict[str, Any]:
        """Return the current interview and episode operations data."""
        cached = self._get_cached_payload("operations")
        if cached is not None:
            return cached
        episodes = [self._normalize_episode_record(episode) for episode in self.database.list_episodes()]
        raw_interviews = self.database.list_interviews()
        episodes_by_interview = {
            int(episode["interview_id"]): episode
            for episode in episodes
            if str(episode.get("interview_id") or "").isdigit()
        }
        interviews = []
        for interview in self._sort_interviews_by_upcoming_priority(raw_interviews):
            serialized = self._serialize_interview_reminder(interview)
            linked_episode = episodes_by_interview.get(int(interview.get("id") or 0))
            serialized["workflow"] = build_interview_workflow(serialized, linked_episode)
            interviews.append(serialized)
        reminder_candidates = [self._serialize_interview_reminder(candidate) for candidate in self.get_due_weekly_reminders()]
        outbox_health = self.database.get_email_outbox_health()
        preflight_failures = self.database.list_booking_confirmation_preflight_failures()
        outbox_health["preflight_failed"] = len(preflight_failures)
        return self._store_cached_payload("operations", {
            "stats": self.database.get_operations_stats(),
            "interviews": interviews,
            "reminder_candidates": reminder_candidates,
            "calendar_sync_enabled": self._calendar_sync_enabled(),
            "weekly_outreach": self._build_weekly_outreach_focus(episodes),
            "weekly_system": self._build_weekly_system_payload(),
            "booking_alerts": self._build_operations_alerts(raw_interviews),
            "outbox": {
                "health": outbox_health,
                "failures": self.database.list_email_outbox_failures() + preflight_failures,
                "deliveries": self.database.list_recent_email_deliveries(),
            },
            "operational_metrics": build_operational_metrics(self.db_path),
            "action_queue": self._build_action_queue(),
            "team_members": self._team_members_payload(),
        })

    def retry_dead_letter_email(self, outbox_id: int) -> Dict[str, Any]:
        """Retry one reviewed dead-letter communication."""
        try:
            result = self.database.retry_dead_letter_email(outbox_id)
        except (ValueError, RuntimeError) as exc:
            raise WebInterfaceError(str(exc)) from exc
        self._invalidate_payload_cache("operations")
        return {
            "id": result["id"],
            "status": result["status"],
            "next_attempt_at": result["next_attempt_at"],
        }

    def record_resend_webhook(self, payload: Mapping[str, Any], *, provider_event_id: str) -> Dict[str, Any]:
        """Persist one verified Resend delivery/engagement event without storing message content."""
        event_type = _normalize_text(payload.get("type"))
        allowed = {
            "email.sent", "email.delivered", "email.delivery_delayed",
            "email.bounced", "email.complained", "email.opened", "email.clicked",
            "contact.updated", "email.received", "inbox.email.received",
        }
        if event_type not in allowed:
            return {"ignored": True}
        data = payload.get("data") if isinstance(payload.get("data"), Mapping) else {}
        event_at = _normalize_text(payload.get("created_at") or data.get("created_at"))
        raw_recipients = data.get("to")
        recipients = (
            [str(item).strip() for item in raw_recipients if str(item).strip()]
            if isinstance(raw_recipients, list)
            else ([str(raw_recipients).strip()] if raw_recipients else [])
        )
        recipient = recipients[0] if recipients else ""

        if event_type in {"email.received", "inbox.email.received"}:
            if not provider_event_id or not event_at:
                raise WebInterfaceError("Incomplete Resend webhook event.")
            try:
                result = self.partner_intelligence.process_resend_inbound_event(
                    event_type, dict(data), actor="resend-inbound"
                )
            except Exception:
                logger.exception("Partner inbound reply handling failed")
                return {
                    "ignored": False, "matched": False,
                    "event_type": event_type, "partner_inbound_error": True,
                }
            self._invalidate_payload_cache("operations")
            return {"ignored": False, "event_type": event_type, **result}

        if event_type == "contact.updated":
            email = _normalize_text(data.get("email")) or recipient
            if not provider_event_id or not event_at:
                raise WebInterfaceError("Incomplete Resend webhook event.")
            if not bool(data.get("unsubscribed")):
                return {"ignored": True, "matched": bool(email)}
            if not email or not _is_valid_email_address(email):
                return {"duplicate": False, "matched": False, "event_type": event_type}
            if not self.newsletter.record_webhook_event_once(provider_event_id, event_type):
                return {"duplicate": True, "matched": True, "event_type": event_type}
            outcome = self.newsletter.suppress_email(
                email, reason="resend_unsubscribed", actor="resend-webhook", source="resend-webhook",
            )
            self._invalidate_payload_cache("operations")
            return {
                "duplicate": False,
                "matched": True,
                "event_type": event_type,
                "suppressed": bool(outcome.get("created")),
            }

        if event_type in {"email.opened", "email.clicked"}:
            if not provider_event_id or not event_at:
                raise WebInterfaceError("Incomplete Resend webhook event.")
            click_payload = data.get("click") if isinstance(data.get("click"), Mapping) else {}
            link = _normalize_text(click_payload.get("link"))
            result = self.newsletter.record_provider_engagement(
                kind="open" if event_type == "email.opened" else "click",
                broadcast_id=_normalize_text(data.get("broadcast_id")),
                email=recipient,
                link=link,
                provider_event_id=provider_event_id,
                event_at=event_at,
            )
            self._invalidate_payload_cache("operations")
            return result

        provider_message_id = _normalize_text(data.get("email_id") or data.get("id"))
        if not provider_event_id or not provider_message_id or not event_at:
            raise WebInterfaceError("Incomplete Resend webhook event.")
        detail = ""
        for detail_key in ("bounce", "delivery_delayed", "complaint"):
            detail_payload = data.get(detail_key)
            if isinstance(detail_payload, Mapping):
                detail = _normalize_text(detail_payload.get("message") or detail_payload.get("type"))
                if detail:
                    break
        result = self.database.record_email_delivery_event(
            provider="resend", provider_event_id=provider_event_id,
            provider_message_id=provider_message_id, event_type=event_type,
            recipient=recipient, detail=detail, event_at=event_at,
        )
        self._invalidate_payload_cache("operations")
        if event_type in {"email.bounced", "email.complained"} and not result.get("duplicate"):
            reason = "resend_bounced" if event_type == "email.bounced" else "resend_complaint"
            suppressed = 0
            events_recorded = 0
            for address in recipients:
                if not _is_valid_email_address(address):
                    continue
                try:
                    outcome = self.newsletter.suppress_email(
                        address, reason=reason, actor="resend-webhook", source="resend-webhook",
                    )
                    if outcome.get("created"):
                        suppressed += 1
                    event = self.newsletter.record_delivery_event(
                        event_type=event_type,
                        email=address,
                        provider_message_id=provider_message_id,
                        provider_event_id=provider_event_id,
                        detail=detail,
                        event_at=event_at,
                        broadcast_id=_normalize_text(data.get("broadcast_id")),
                    )
                    if event.get("recorded"):
                        events_recorded += 1
                except (NewsletterError, ValueError):
                    continue
            result = {
                **result,
                "newsletter_suppressed": suppressed,
                "newsletter_events_recorded": events_recorded,
            }
            if event_type == "email.bounced" and not result.get("duplicate"):
                try:
                    partner_result = self.partner_intelligence.handle_delivery_failure(
                        provider_message_id=provider_message_id,
                        event_type=event_type,
                        recipient=recipient,
                        detail=detail,
                        actor="resend-webhook",
                    )
                except Exception:
                    logger.exception("Partner delivery-failure handling failed")
                    partner_result = {"partner_matched": False}
                result = {**result, **partner_result}
            elif event_type == "email.complained" and not result.get("duplicate"):
                try:
                    partner_result = self.partner_intelligence.handle_delivery_failure(
                        provider_message_id=provider_message_id,
                        event_type=event_type,
                        recipient=recipient,
                        detail=detail,
                        actor="resend-webhook",
                    )
                except Exception:
                    logger.exception("Partner complaint handling failed")
                    partner_result = {"partner_matched": False}
                result = {**result, **partner_result}
        elif event_type in {
            "email.sent", "email.delivered", "email.delivery_delayed",
        } and not result.get("duplicate"):
            events_recorded = 0
            for address in recipients:
                if not _is_valid_email_address(address):
                    continue
                try:
                    event = self.newsletter.record_delivery_event(
                        event_type=event_type,
                        email=address,
                        provider_message_id=provider_message_id,
                        provider_event_id=provider_event_id,
                        detail=detail,
                        event_at=event_at,
                        broadcast_id=_normalize_text(data.get("broadcast_id")),
                    )
                    if event.get("recorded"):
                        events_recorded += 1
                except (NewsletterError, ValueError):
                    continue
            if events_recorded:
                result = {**result, "newsletter_events_recorded": events_recorded}
        return result

    def _attach_recommendation_feedback(self, episodes: list[Dict[str, Any]]) -> None:
        """Annotate episode candidates with their latest reversible editorial decision."""
        episode_ids = [int(episode["id"]) for episode in episodes if episode.get("id") is not None]
        feedback_by_episode = self.database.get_latest_recommendation_feedback(episode_ids)
        history_by_episode = self.database.get_recommendation_history(episode_ids)
        for episode in episodes:
            feedback = feedback_by_episode.get(int(episode["id"])) if episode.get("id") is not None else None
            episode["recommendation_feedback_state"] = _normalize_text((feedback or {}).get("action"))
            episode["recommendation_feedback_reason"] = _normalize_text((feedback or {}).get("reason"))
            episode["recommendation_feedback_at"] = (feedback or {}).get("created_at")
            episode["recommendation_feedback_actor"] = _normalize_text((feedback or {}).get("actor"))
            episode["recommendation_history"] = (
                history_by_episode.get(int(episode["id"]), []) if episode.get("id") is not None else []
            )

    def _attach_measured_performance(self, episodes: list[Dict[str, Any]]) -> None:
        """Attach source-backed released-episode outcomes and cohort-relative performance."""
        try:
            performance = self.podcast_insights.dashboard().get("episode_performance") or []
        except Exception:
            performance = []
        by_episode = {
            int(item["episode_id"]): item for item in performance
            if item.get("episode_id") and item.get("measurement_status") == "measured" and item.get("activity") is not None
        }
        category_values: Dict[str, list[float]] = {}
        for item in by_episode.values():
            category = _normalize_text(item.get("category"))
            if category:
                category_values.setdefault(category, []).append(float(item.get("activity") or 0))
        medians: Dict[str, float] = {}
        for category, values in category_values.items():
            ordered = sorted(values)
            middle = len(ordered) // 2
            medians[category] = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
        all_values = sorted(float(item.get("activity") or 0) for item in by_episode.values())
        global_median = 0.0
        if all_values:
            middle = len(all_values) // 2
            global_median = all_values[middle] if len(all_values) % 2 else (all_values[middle - 1] + all_values[middle]) / 2
        for episode in episodes:
            episode_id = int(episode.get("id") or 0)
            episode_category = _normalize_text(episode.get("category"))
            category_median = medians.get(episode_category)
            episode["category_performance_prior"] = (
                {
                    "category": episode_category,
                    "median_activity": round(category_median, 2),
                    "global_median_activity": round(global_median, 2) if global_median else None,
                    "relative_to_global_median": round(category_median / global_median, 3) if category_median and global_median else None,
                    "method": "released category cohort median relative to the all-category median",
                }
                if category_median else None
            )
            measured = by_episode.get(episode_id)
            if not measured:
                episode["measured_performance"] = None
                continue
            category = _normalize_text(measured.get("category") or episode.get("category"))
            median = medians.get(category) or global_median
            activity = float(measured.get("activity") or 0)
            episode["measured_performance"] = {
                "episode_id": episode_id,
                "activity": activity,
                "category": category,
                "category_median": round(median, 2) if median else None,
                "relative_to_category_median": round(activity / median, 3) if median else None,
                "period_end": measured.get("period_end"),
                "providers": measured.get("providers") or [],
                "method": "equal-provider episode activity relative to the released category cohort median",
            }

    def _post_release_activity_indexes(self) -> Dict[str, Any]:
        """Collect source evidence used to auto-complete post-release checklist steps."""
        indexes: Dict[str, Any] = {
            "share_kits": {},
            "social_counts": {},
            "newsletter_episode_ids": set(),
            "newsletter_campaigns": [],
            "partner_activity": [],
        }
        try:
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                for row in conn.execute(
                    "SELECT episode_id, status, sent_at, approved_at FROM guest_share_kits"
                ).fetchall():
                    indexes["share_kits"][int(row["episode_id"])] = dict(row)
                for row in conn.execute(
                    """SELECT episode_id, COUNT(*) AS n FROM amplification_posts
                       WHERE status = 'sent' GROUP BY episode_id"""
                ).fetchall():
                    indexes["social_counts"][int(row["episode_id"])] = int(row["n"])

                def collect_pick_episode_ids(node: Any) -> None:
                    if isinstance(node, dict):
                        if node.get("episode_id") is not None:
                            try:
                                indexes["newsletter_episode_ids"].add(int(node["episode_id"]))
                            except (TypeError, ValueError):
                                pass
                        for value in node.values():
                            collect_pick_episode_ids(value)
                    elif isinstance(node, list):
                        for item in node:
                            collect_pick_episode_ids(item)
                    elif isinstance(node, (int, str)):
                        try:
                            indexes["newsletter_episode_ids"].add(int(node))
                        except (TypeError, ValueError):
                            pass

                for row in conn.execute(
                    "SELECT picks_json FROM newsletter_issues WHERE sent_at IS NOT NULL"
                ).fetchall():
                    try:
                        picks = json.loads(row["picks_json"] or "{}")
                    except (TypeError, ValueError):
                        continue
                    if isinstance(picks, dict):
                        for key in ("fresh", "recommended", "loved"):
                            collect_pick_episode_ids(picks.get(key))
                        collect_pick_episode_ids(
                            {k: v for k, v in picks.items() if k not in {"fresh", "recommended", "loved"}}
                        )
                    else:
                        collect_pick_episode_ids(picks)

                for row in conn.execute(
                    """SELECT subject, body_text, updated_at FROM newsletter_campaigns
                       WHERE status IN ('sent', 'completed_with_failures')"""
                ).fetchall():
                    when = self._parse_datetime_static(row["updated_at"])
                    if when:
                        text = f"{row['subject'] or ''} {row['body_text'] or ''}".casefold()
                        indexes["newsletter_campaigns"].append((when, text))

                for row in conn.execute(
                    """SELECT approved_at, subject, body FROM partner_pitch_drafts
                       WHERE status = 'approved' AND approved_at IS NOT NULL"""
                ).fetchall():
                    when = self._parse_datetime_static(row["approved_at"])
                    if when:
                        text = f"{row['subject'] or ''} {row['body'] or ''}".casefold()
                        indexes["partner_activity"].append((when, text))
        except Exception:
            return indexes
        return indexes

    def _build_post_release_checklist(
        self,
        episode: Dict[str, Any],
        *,
        activity: Optional[Dict[str, Any]] = None,
        reference: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Build an evidence-driven checklist for recent released episodes only."""
        if _normalize_text(episode.get("release_status")).lower() != "released":
            return None
        release_dt = self._parse_datetime_static(episode.get("release_date"))
        if release_dt is None:
            return None
        if release_dt.tzinfo is None:
            release_dt = release_dt.replace(tzinfo=timezone.utc)
        now = reference or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        days_since_release = (now - release_dt.astimezone(timezone.utc)).days
        if days_since_release > 14:
            return None
        episode_id = int(episode.get("id") or 0)
        activity = activity or self._post_release_activity_indexes()
        kit = (activity.get("share_kits") or {}).get(episode_id) or {}
        social_count = int((activity.get("social_counts") or {}).get(episode_id, 0))
        title = (
            _normalize_text(episode.get("episode_title"))
            or _normalize_text(episode.get("working_title"))
            or ""
        )
        guest_name = _normalize_text(episode.get("guest_name"))
        title_key = title.casefold()
        guest_key = guest_name.casefold()

        newsletter_done = episode_id in (activity.get("newsletter_episode_ids") or set())
        def _utc(value: datetime) -> datetime:
            return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

        if not newsletter_done and title_key:
            for when, text in activity.get("newsletter_campaigns") or []:
                if _utc(when) < release_dt:
                    continue
                if title_key in text:
                    newsletter_done = True
                    break

        partner_done = False
        for when, text in activity.get("partner_activity") or []:
            if _utc(when) < release_dt:
                continue
            if (title_key and title_key in text) or (len(guest_key) >= 4 and guest_key in text):
                partner_done = True
                break

        episode_query = urlencode({"tab": "release_planning", "episode_id": episode_id})
        steps = [
            {
                "key": "guest_share_kit",
                "label": "Guest share kit",
                "done": _normalize_text(kit.get("status")).lower() == "sent",
                "status": _normalize_text(kit.get("status")) or "not_started",
                "action": "Prepare and send guest share kit",
                "href": f"/planning?{episode_query}",
                "link_label": "Open episode",
                "required": True,
            },
            {
                "key": "social_amplification",
                "label": "Social amplification",
                "done": social_count > 0,
                "status": f"{social_count} sent" if social_count else "not_started",
                "action": "Queue measured social amplification",
                "href": f"/social?episode_id={episode_id}#amplification",
                "link_label": "Open episode drafts",
                "required": True,
            },
            {
                "key": "newsletter_feature",
                "label": "Newsletter feature",
                "done": newsletter_done,
                "status": "included" if newsletter_done else "not_included",
                "action": "Include episode in newsletter or campaign",
                "href": "/newsletter#newsletter-autopilot",
                "link_label": "Open newsletter issues",
                "required": True,
            },
            {
                "key": "partner_pr_followup",
                "label": "Partner & PR follow-up",
                "done": partner_done,
                "status": "outreach_active" if partner_done else "not_started",
                "action": "Review partner and PR angle",
                "href": "/partners#pipeline",
                "link_label": "Open partner pipeline",
                "required": False,
            },
        ]
        required_steps = [step for step in steps if step["required"]]
        done_count = sum(1 for step in required_steps if step["done"])
        total_count = len(required_steps)
        return {
            "status": "complete" if done_count == total_count else "in_progress",
            "done_count": done_count,
            "total_count": total_count,
            "steps": steps,
        }

    def list_planning(self, compact: bool = False, force_refresh: bool = False) -> Dict[str, Any]:
        """Return episode planning data separate from interview operations."""
        cache_key = "planning_compact" if compact else "planning"
        if force_refresh:
            self._invalidate_payload_cache("planning")
        else:
            cached = self._get_cached_payload(cache_key)
            if cached is not None:
                return cached
        
        episodes = [self._normalize_episode_record(episode) for episode in self.database.list_episodes()]
        self._attach_recommendation_feedback(episodes)
        self._attach_measured_performance(episodes)
        guests = [serialize_guest(guest) for guest in self.database.get_all_guests()]
        
        # Build guest lookup indexes ONCE for O(1) lookups instead of O(n) per episode
        guest_indexes = self._build_guest_lookup_indexes(guests)
        
        ai_copilot = self._build_openai_scheduling_copilot()
        release_heads_up_outbox = self.database.list_release_heads_up_outbox()
        post_release_activity = self._post_release_activity_indexes()
        rss_transcript_status_by_episode: Dict[int, str] = {}
        status_priority = {
            "imported": 0, "existing": 0, "pending": 1,
            "review_required": 2, "failed": 3, "unavailable": 4,
        }
        try:
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                for row in conn.execute(
                    """SELECT r.episode_id, f.transcript_url, f.transcript_status
                       FROM rss_release_reconciliations r
                       JOIN rss_feed_items f ON f.id = r.rss_item_id
                       WHERE r.episode_id IS NOT NULL"""
                ).fetchall():
                    episode_id_value = int(row["episode_id"])
                    transcript_status = _normalize_text(row["transcript_status"]).lower()
                    if not transcript_status:
                        transcript_status = "pending" if _normalize_text(row["transcript_url"]) else "unavailable"
                    current = rss_transcript_status_by_episode.get(episode_id_value)
                    if current is None or status_priority.get(transcript_status, 9) < status_priority.get(current, 9):
                        rss_transcript_status_by_episode[episode_id_value] = transcript_status
        except Exception:
            rss_transcript_status_by_episode = {}
        enriched_episodes = []
        for episode in episodes:
            enriched = dict(episode)
            enriched["guest_profile_context"] = self._match_guest_profile_context_with_indexes(enriched, guest_indexes)
            enriched["guest_research"] = self._match_guest_research_with_indexes(enriched, guest_indexes)
            enriched["promotion_readiness"] = build_promotion_readiness(enriched)
            enriched["copy_assist"] = build_episode_copy_assist(enriched)
            enriched["workflow"] = build_episode_workflow(enriched)
            enriched["rss_transcript_status"] = rss_transcript_status_by_episode.get(
                int(episode.get("id") or 0), ""
            )
            heads_up = release_heads_up_outbox.get(f"episode:{episode.get('id')}") or {}
            heads_up_matches_release = bool(
                heads_up
                and _normalize_text(heads_up.get("idempotency_key")).endswith(
                    f":{_normalize_text(episode.get('release_date'))}"
                )
            )
            enriched["release_heads_up"] = {
                "status": _normalize_text(heads_up.get("status")) if heads_up_matches_release else "not_scheduled",
                "send_at": heads_up.get("next_attempt_at") if heads_up_matches_release else None,
                "sent_at": heads_up.get("sent_at") if heads_up_matches_release else None,
                "requires_review": not heads_up_matches_release
                or _normalize_text(heads_up.get("status")).lower() in {"failed", "dead_letter", "cancelled"},
            }
            enriched["post_release_checklist"] = self._build_post_release_checklist(
                episode,
                activity=post_release_activity,
            )

            
            # Replace episode's potentially incorrect guest_name with actual guest's name from DB
            matched_guest = self._find_matching_guest_with_indexes(enriched, guest_indexes)
            if matched_guest:
                enriched["guest_name"] = matched_guest.get("full_name") or matched_guest.get("name")
            
            enriched_episodes.append(enriched)
        
        trusted_planning_episodes, trust_excluded_count = self._trusted_recommendation_planning_inputs(
            enriched_episodes, guest_indexes
        )
        recommendations = apply_active_policy(
            self.db_path, build_release_recommendations(trusted_planning_episodes, reference=datetime.now())
        )
        
        filtered_recommendations = self._filter_trusted_recommendations(recommendations, guest_indexes)
        rejected_recommendations = [
            episode for episode in enriched_episodes
            if _normalize_text(episode.get("recommendation_feedback_state")).lower() == "rejected"
            and _normalize_text(episode.get("release_status")).lower() not in {"released", "scheduled"}
        ]
        recommendation_diagnostics = {
            "base_candidates": len(recommendations),
            "trusted_recommendations": len(filtered_recommendations),
            "filtered_out_candidates": max(len(recommendations) - len(filtered_recommendations), 0),
            "trust_excluded_candidates": trust_excluded_count,
            "human_suppressed_candidates": len(rejected_recommendations),
        }
        
        response_episodes = [self._summarize_episode_for_list(episode) for episode in enriched_episodes] if compact else enriched_episodes
        response_recommendations = [self._summarize_episode_for_list(episode) for episode in filtered_recommendations] if compact else filtered_recommendations
        
        return self._store_cached_payload(cache_key, {
            "stats": self._build_episode_stats(enriched_episodes),
            "episodes": response_episodes,
            "recommendations": response_recommendations,
            "rejected_recommendations": [
                self._summarize_episode_for_list(episode) for episode in rejected_recommendations
            ],
            "available_categories": self.database.list_episode_categories(),
            "ask_sync_enabled": self._build_ask_mirror_talk_client() is not None,
            "ai_scheduling_enabled": ai_copilot is not None,
            "ai_copilot_status": {
                "status": "configured" if ai_copilot is not None else "not_configured",
                "message": (
                    f"Base recommendation algorithm returned {len(recommendations)} candidate{'s' if len(recommendations) != 1 else ''}; "
                    f"{len(filtered_recommendations)} passed strict guest/release safeguards. "
                    f"AI copilot will analyze the top 4 with monthly context and timing insights."
                    if ai_copilot is not None
                    else "AI copilot is not configured. Showing base recommendations from priority scoring algorithm."
                ),
                "current_month_context": build_month_context(datetime.now()),
                "diagnostics": recommendation_diagnostics,
            },
            "weekly_system": self._build_weekly_system_payload(),
            "action_queue": self._build_action_queue(),
            "team_members": self._team_members_payload(),
        })

    def list_planning_ai_copilot(self) -> Dict[str, Any]:
        """Return AI-enriched recommendations without blocking the base planning page load."""
        ai_scheduling_client = self._build_openai_scheduling_copilot()
        if ai_scheduling_client is None:
            return {"ai_scheduling_enabled": False, "recommendations": []}

        episodes = [self._normalize_episode_record(episode) for episode in self.database.list_episodes()]
        self._attach_recommendation_feedback(episodes)
        self._attach_measured_performance(episodes)
        guests = [serialize_guest(guest) for guest in self.database.get_all_guests()]
        
        # Build guest indexes for filtering recommendations
        guest_indexes = self._build_guest_lookup_indexes(guests)
        
        enriched_episodes = []
        for episode in episodes:
            enriched = dict(episode)
            enriched["guest_profile_context"] = self._match_guest_profile_context_with_indexes(enriched, guest_indexes)
            enriched["guest_research"] = self._match_guest_research_with_indexes(enriched, guest_indexes)
            enriched["promotion_readiness"] = build_promotion_readiness(enriched)
            enriched["copy_assist"] = build_episode_copy_assist(enriched)
            
            # Replace episode's potentially incorrect guest_name with actual guest's name from DB
            matched_guest = self._find_matching_guest_with_indexes(enriched, guest_indexes)
            if matched_guest:
                enriched["guest_name"] = matched_guest.get("full_name") or matched_guest.get("name")
            
            enriched_episodes.append(enriched)

        trusted_planning_episodes, _trust_excluded_count = self._trusted_recommendation_planning_inputs(
            enriched_episodes, guest_indexes
        )
        recommendations = apply_active_policy(
            self.db_path, build_release_recommendations(trusted_planning_episodes, reference=datetime.now())
        )
        
        filtered_recommendations = self._filter_trusted_recommendations(recommendations, guest_indexes)
        
        # Planning AI copilot is a read-only projection. It may reuse already
        # stored research in memory, but must never fetch external data or
        # persist guest rows during a GET request.
        auto_researched_count = 0
        for episode in enriched_episodes:
            if episode.get("guest_research"):
                continue
            matched_guest = self._find_matching_guest(episode, guests)
            if not matched_guest:
                continue
            stored = self._decorate_research_payload(
                self._research_payload(matched_guest.get("guest_research")),
                matched_guest.get("guest_research_updated_at"),
            )
            if stored and stored.get("cache_status") != "failed":
                episode["guest_research"] = stored

        ai_diagnostics = self._build_ai_candidate_diagnostics(filtered_recommendations)
        ai_diagnostics["human_suppressed_candidates"] = sum(
            1
            for episode in enriched_episodes
            if _normalize_text(episode.get("recommendation_feedback_state")).lower() == "rejected"
            and _normalize_text(episode.get("release_status")).lower() not in {"released", "scheduled"}
        )
        ai_result = ai_scheduling_client.enrich_recommendations(
            filtered_recommendations,
            reference=datetime.now(),
            released_history=[
                item for item in enriched_episodes
                if _normalize_text(item.get("release_status")).lower() == "released"
            ],
        )
        return {
            "ai_scheduling_enabled": True,
            "ai_copilot_status": {
                "status": ai_result.get("status", "fallback"),
                "message": self._compose_ai_copilot_status_message(ai_result, auto_researched_count, ai_diagnostics),
                "model": ai_result.get("model"),
                "current_month_context": ai_result.get("current_month_context"),
                "diagnostics": ai_diagnostics,
            },
            "recommendations": [
                self._summarize_episode_for_list(episode)
                for episode in ai_result.get("recommendations", filtered_recommendations)
            ],
        }

    def _filter_trusted_recommendations(
        self,
        recommendations: Iterable[Dict[str, Any]],
        guest_indexes: Dict[str, Any],
    ) -> list[Dict[str, Any]]:
        """Keep recommendations that are either matched to a guest or safe standalone episode rows."""
        filtered: list[Dict[str, Any]] = []
        for recommendation in recommendations:
            matched_guest = self._find_matching_guest_strict(recommendation, guest_indexes)
            if matched_guest:
                enriched_rec = dict(recommendation)
                enriched_rec["guest_name"] = matched_guest.get("full_name") or matched_guest.get("name")
                filtered.append(enriched_rec)
                continue

            if self._is_trusted_standalone_recommendation(recommendation, guest_indexes):
                filtered.append(dict(recommendation))
        return filtered

    def _trusted_recommendation_planning_inputs(
        self,
        episodes: Iterable[Dict[str, Any]],
        guest_indexes: Dict[str, Any],
    ) -> tuple[list[Dict[str, Any]], int]:
        """Filter open candidates before slot assignment so trust checks cannot create date gaps."""
        trusted: list[Dict[str, Any]] = []
        excluded = 0
        for episode in episodes:
            release_status = _normalize_text(episode.get("release_status")).lower()
            if release_status in {"released", "scheduled"}:
                trusted.append(dict(episode))
                continue

            matched_guest = self._find_matching_guest_strict(episode, guest_indexes)
            if matched_guest:
                trusted_episode = dict(episode)
                trusted_episode["guest_name"] = matched_guest.get("full_name") or matched_guest.get("name")
                trusted.append(trusted_episode)
                continue
            if self._is_trusted_standalone_recommendation(episode, guest_indexes):
                trusted.append(dict(episode))
                continue
            excluded += 1
        return trusted, excluded

    def _is_trusted_standalone_recommendation(
        self,
        episode: Dict[str, Any],
        guest_indexes: Dict[str, Any],
    ) -> bool:
        """Allow self-contained queue/manual episodes without reopening cross-guest mismatch leaks."""
        if _normalize_text(episode.get("release_status")).lower() in {"released", "scheduled"}:
            return False
        if _normalize_text(episode.get("guest_id")):
            return False
        if not _normalize_text(episode.get("guest_name")):
            return False

        email_key = _normalize_text(episode.get("guest_email")).casefold()
        website_host = self._website_host(episode.get("website"))
        email_index = guest_indexes["email_index"]
        website_index = guest_indexes["website_index"]

        # If a stable identifier points at a known guest but strict matching rejected it,
        # this is likely a shared inbox, stale import, or wrong guest link. Keep it out.
        if email_key and email_key in email_index:
            return False
        if website_host and website_host in website_index:
            return False

        if email_key or website_host:
            return True

        return not guest_indexes["all_guests"]

    @staticmethod
    def _compose_ai_copilot_status_message(
        ai_result: Dict[str, Any],
        auto_researched_count: int,
        diagnostics: Dict[str, int],
    ) -> str:
        """Blend AI runtime status with any automatic guest-research work."""
        base_message = _normalize_text(ai_result.get("message"))
        if _normalize_text(ai_result.get("status")) == "thin_context":
            base_message = (
                f"{base_message} "
                f"{diagnostics.get('with_profile_context', 0)} of {diagnostics.get('candidate_count', 0)} AI candidates had matched guest profile data, "
                f"and {diagnostics.get('with_guest_research', 0)} had reusable guest research."
            ).strip()
        if auto_researched_count <= 0:
            return base_message
        prefix = (
            f"Planning auto-researched {auto_researched_count} guest profile"
            f"{'s' if auto_researched_count != 1 else ''} from saved website or social data. "
        )
        return f"{prefix}{base_message}".strip()

    @staticmethod
    def _build_ai_candidate_diagnostics(recommendations: list[Dict[str, Any]]) -> Dict[str, int]:
        """Summarize how much grounded context the AI candidate window actually has."""
        candidate_window = recommendations[:4]
        return {
            "candidate_count": len(candidate_window),
            "with_profile_context": sum(1 for item in candidate_window if item.get("guest_profile_context")),
            "with_guest_research": sum(1 for item in candidate_window if item.get("guest_research")),
            "with_non_placeholder_topic": sum(
                1
                for item in candidate_window
                if _normalize_text(item.get("topic"))
                and _normalize_text(item.get("topic")).casefold() != _normalize_text(item.get("guest_name")).casefold()
            ),
        }

    def export_guests_csv(self) -> str:
        """Export all guests as a CSV string for occasional admin downloads."""
        guests = self.database.get_all_guests()
        fieldnames = [
            "id",
            "full_name",
            "email",
            "website",
            "social_media_handles",
            "background",
            "profession",
            "motivation",
            "life_experiences",
            "core_values",
            "faith_practice",
            "beliefs_align",
            "favorite_quote",
            "passionate_topics",
            "message_takeaway",
            "podcast_experience",
            "additional_info",
            "following_us",
            "marketing_opt_in",
            "is_processed",
            "email_status",
            "email_sent_at",
            "skip_reason",
            "original_file_name",
            "date_added",
            "updated_at",
        ]

        buffer = StringIO()
        writer = DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for guest in guests:
            writer.writerow({name: guest.get(name, "") for name in fieldnames})
        return buffer.getvalue()

    def export_records(self, list_name: str, fields: list[str], export_format: str) -> tuple[bytes, str, str]:
        """Export a chosen list with selected fields as CSV or Excel."""
        normalized_list = list_name.strip().lower()
        if normalized_list not in EXPORTABLE_FIELDS:
            raise WebInterfaceError("That list cannot be exported.")

        allowed_fields = EXPORTABLE_FIELDS[normalized_list]
        selected_fields = [field for field in fields if field in allowed_fields]
        if not selected_fields:
            raise WebInterfaceError("Please choose at least one valid field to export.")

        normalized_format = export_format.strip().lower()
        if normalized_format not in {"csv", "xlsx"}:
            raise WebInterfaceError("Export format must be CSV or Excel.")

        records = self._records_for_export(normalized_list)
        if normalized_format == "csv":
            csv_text = self._records_to_csv(records, selected_fields)
            return (
                csv_text.encode("utf-8"),
                f"mirror-talk-{normalized_list}.csv",
                "text/csv; charset=utf-8",
            )

        workbook_bytes = self._records_to_xlsx(records, selected_fields)
        return (
            workbook_bytes,
            f"mirror-talk-{normalized_list}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def export_system_backup(self) -> tuple[bytes, str, str]:
        """Create a full downloadable backup archive of the live system data."""
        timestamp = datetime.now(timezone.utc)
        timestamp_slug = timestamp.strftime("%Y%m%d-%H%M%SZ")

        guests = [serialize_guest(guest) for guest in self.database.get_all_guests()]
        interviews = self._sort_interviews_by_upcoming_priority(self.database.list_interviews())
        episodes = self.database.list_episodes()
        self._attach_recommendation_feedback(episodes)
        recommendations = apply_active_policy(
            self.db_path, build_release_recommendations(episodes, reference=datetime.now())
        )

        guest_csv = self._records_to_csv(guests, list(EXPORTABLE_FIELDS["guests"]))
        interview_csv = self._records_to_csv(interviews, list(EXPORTABLE_FIELDS["interviews"]))
        episode_csv = self._records_to_csv(episodes, list(EXPORTABLE_FIELDS["episodes"]))
        recommendation_csv = self._records_to_csv(recommendations, list(EXPORTABLE_FIELDS["recommendations"]))

        db_snapshot_bytes = b""
        with tempfile.TemporaryDirectory(prefix="mirror-talk-backup-") as temp_dir:
            snapshot_path = Path(temp_dir) / f"guest_database_snapshot_{timestamp_slug}.db"
            source = connect_database(self.db_path)
            destination = connect_database(snapshot_path)
            try:
                source.backup(destination)
            finally:
                destination.close()
                source.close()
            db_snapshot_bytes = snapshot_path.read_bytes()

        manifest = {
            "backup_generated_at_utc": timestamp.isoformat().replace("+00:00", "Z"),
            "database_path": str(self.db_path),
            "counts": {
                "guests": len(guests),
                "interviews": len(interviews),
                "episodes": len(episodes),
                "recommendations": len(recommendations),
            },
            "includes": [
                "database/guest_database_snapshot.db",
                "exports/guests.csv",
                "exports/interviews.csv",
                "exports/episodes.csv",
                "exports/recommendations.csv",
                "exports/guests.json",
                "exports/interviews.json",
                "exports/episodes.json",
                "exports/recommendations.json",
                "manifest.json",
            ],
        }

        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            archive.writestr("database/guest_database_snapshot.db", db_snapshot_bytes)
            archive.writestr("exports/guests.csv", guest_csv.encode("utf-8"))
            archive.writestr("exports/interviews.csv", interview_csv.encode("utf-8"))
            archive.writestr("exports/episodes.csv", episode_csv.encode("utf-8"))
            archive.writestr("exports/recommendations.csv", recommendation_csv.encode("utf-8"))
            archive.writestr("exports/guests.json", json.dumps(guests, ensure_ascii=False, indent=2))
            archive.writestr("exports/interviews.json", json.dumps(interviews, ensure_ascii=False, indent=2))
            archive.writestr("exports/episodes.json", json.dumps(episodes, ensure_ascii=False, indent=2))
            archive.writestr("exports/recommendations.json", json.dumps(recommendations, ensure_ascii=False, indent=2))

        return (
            zip_buffer.getvalue(),
            f"mirror-talk-backup-{timestamp_slug}.zip",
            "application/zip",
        )

    def _records_for_export(self, list_name: str) -> list[Dict[str, Any]]:
        """Collect the requested record set for export."""
        if list_name == "guests":
            return [serialize_guest(guest) for guest in self.database.get_all_guests()]
        if list_name == "interviews":
            return self._sort_interviews_by_upcoming_priority(self.database.list_interviews())
        if list_name == "episodes":
            return self.database.list_episodes()
        if list_name == "recommendations":
            episodes = self.database.list_episodes()
            self._attach_recommendation_feedback(episodes)
            guests = [serialize_guest(guest) for guest in self.database.get_all_guests()]
            guest_indexes = self._build_guest_lookup_indexes(guests)
            recommendations = apply_active_policy(
                self.db_path, build_release_recommendations(episodes, reference=datetime.now())
            )
            
            # Filter out recommendations for episodes without a corresponding guest
            # STRICT FILTERING: Only allow exact email or website matches
            # Also: Replace episode's potentially incorrect guest_name with actual guest's name from DB
            filtered = []
            for rec in recommendations:
                matched_guest = self._find_matching_guest_strict(rec, guest_indexes)
                if matched_guest:
                    # Create a copy and update with the correct guest name from the database
                    enriched_rec = dict(rec)
                    enriched_rec["guest_name"] = matched_guest.get("full_name") or matched_guest.get("name")
                    filtered.append(enriched_rec)
            return filtered
        raise WebInterfaceError("That list cannot be exported.")

    @staticmethod
    def _build_episode_stats(episodes: list[Dict[str, Any]]) -> Dict[str, int]:
        """Build lightweight planning stats from episode records."""
        released = 0
        scheduled = 0
        unreleased = 0
        promo_ready_queue = 0
        needs_assets_queue = 0

        for episode in episodes:
            release_status = _normalize_text(episode.get("release_status")).lower()
            promo_status = _normalize_text(episode.get("promotion_status")).lower()
            if release_status == "released":
                released += 1
            else:
                unreleased += 1
                if promo_status == "ready":
                    promo_ready_queue += 1
                elif promo_status == "needs_assets":
                    needs_assets_queue += 1
            if release_status == "scheduled":
                scheduled += 1

        return {
            "episodes_total": len(episodes),
            "episodes_released": released,
            "episodes_scheduled": scheduled,
            "episodes_unreleased": unreleased,
            "episodes_promo_ready": promo_ready_queue,
            "episodes_need_assets": needs_assets_queue,
        }

    @staticmethod
    def _build_weekly_system_payload() -> Dict[str, Any]:
        """Return the reusable Mirror Talk weekly outreach system."""
        return {
            "steps": OUTREACH_STEP_DEFINITIONS,
            "principles": OUTREACH_CORE_PRINCIPLES,
            "metrics": OUTREACH_METRICS,
            "editorial_pillars": EDITORIAL_PILLAR_TARGETS,
            "measurement_note": "Paid reach is acquisition spend, not evidence of organic podcast demand.",
        }

    @staticmethod
    def _build_guest_promotion_profile(guest: Dict[str, Any]) -> Dict[str, Any]:
        """Estimate how promotion-ready a guest profile is for outreach."""
        strengths: list[str] = []
        gaps: list[str] = []
        score = 0

        if _normalize_text(guest.get("website")):
            score += 30
            strengths.append("Website available for blog, show notes, and guest links.")
        else:
            gaps.append("Website missing, so blog and profile linking will take more manual work.")

        if _normalize_text(guest.get("social_media_handles")):
            score += 30
            strengths.append("Social profile details are available for outreach tagging and promotion.")
        else:
            gaps.append("Social profile details are missing, which limits fast post-release promotion.")

        if _normalize_text(guest.get("background")):
            score += 20
            strengths.append("Background is filled in, which helps with show notes and release copy.")
        else:
            gaps.append("Background is thin, so promo copy may need more manual shaping.")

        if _normalize_text(guest.get("podcast_experience")) or _normalize_text(guest.get("additional_info")):
            score += 10
            strengths.append("There is enough supporting context to brief the guest and shape promotion.")

        if _normalize_text(guest.get("email")):
            score += 10
            strengths.append("Email is available for thank-you and release follow-up.")
        else:
            gaps.append("Email is missing, which blocks the key follow-up emails.")

        if score >= 80:
            label = "Promotion-ready guest profile"
        elif score >= 55:
            label = "Good foundation"
        else:
            label = "Needs profile enrichment"

        return {
            "score": score,
            "label": label,
            "strengths": strengths[:3],
            "gaps": gaps[:3],
        }

    def _episode_belongs_to_guest(self, episode: Dict[str, Any], guest: Dict[str, Any]) -> bool:
        """Return whether a planning episode likely belongs to a given guest."""
        guest_id = str(guest.get("id") or "").strip()
        episode_guest_id = str(episode.get("guest_id") or "").strip()
        if guest_id and episode_guest_id and guest_id == episode_guest_id:
            return True

        guest_email = _normalize_text(guest.get("email")).casefold()
        episode_email = _normalize_text(episode.get("guest_email")).casefold()
        if guest_email and episode_email and guest_email == episode_email:
            return True

        guest_host = self._website_host(guest.get("website"))
        episode_host = self._website_host(episode.get("website"))
        if guest_host and episode_host and guest_host == episode_host:
            return True

        # Name-only linkage must be exact after normalizing honorifics. A fuzzy
        # match can incorrectly remove an unrelated guest from the review queue.
        return self._name_match_score(
            episode.get("guest_name"),
            guest.get("full_name") or guest.get("name"),
        ) == 100

    def _interview_belongs_to_guest(self, interview: Dict[str, Any], guest: Dict[str, Any]) -> bool:
        """Return whether an interview record likely belongs to a given guest."""
        guest_id = str(guest.get("id") or "").strip()
        interview_guest_id = str(interview.get("guest_id") or "").strip()
        if guest_id and interview_guest_id and guest_id == interview_guest_id:
            return True

        guest_email = _normalize_text(guest.get("email")).casefold()
        interview_email = _normalize_text(interview.get("guest_email")).casefold()
        if guest_email and interview_email and guest_email == interview_email:
            return True

        # The same conservative rule prevents unrelated interviews from
        # suppressing an intake-review action.
        return self._name_match_score(
            interview.get("guest_name") or interview.get("title"),
            guest.get("full_name") or guest.get("name"),
        ) == 100

    def _build_guest_planning_summary(
        self,
        guest: Dict[str, Any],
        episodes: list[Dict[str, Any]],
        *,
        linked_episodes: Optional[list[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Attach compact planning context to a dashboard guest card."""
        linked = (
            linked_episodes
            if linked_episodes is not None
            else [episode for episode in episodes if self._episode_belongs_to_guest(episode, guest)]
        )
        if not linked:
            return None

        def sort_key(item: Dict[str, Any]) -> tuple[datetime, int]:
            release_date = self._parse_datetime_static(item.get("release_date"))
            interview_date = self._parse_datetime_static(item.get("interview_date"))
            recording_date = self._parse_datetime_static(item.get("recording_date"))
            best_date = release_date or interview_date or recording_date or datetime.min
            return best_date, int(item.get("id") or 0)

        linked_sorted = sorted(linked, key=sort_key, reverse=True)
        featured = linked_sorted[0]
        open_items = [
            item for item in linked
            if _normalize_text(item.get("release_status")).lower() not in {"released"}
        ]
        scheduled_items = [
            item for item in linked
            if _normalize_text(item.get("release_status")).lower() == "scheduled"
        ]
        next_scheduled = sorted(
            scheduled_items,
            key=lambda item: self._parse_datetime_static(item.get("release_date")) or datetime.max,
        )

        featured_title = _normalize_text(featured.get("episode_title")) or _normalize_text(featured.get("topic")) or "Untitled episode"
        featured_release_status = _normalize_text(featured.get("release_status")) or "unplanned"
        featured_production_status = _normalize_text(featured.get("production_status")) or "idea"
        featured_release_date = _normalize_text(featured.get("release_date"))

        summary_lines = [f"{len(linked)} linked episode{'s' if len(linked) != 1 else ''}"]
        if scheduled_items:
            summary_lines.append(
                f"{len(scheduled_items)} scheduled"
            )
        if open_items:
            summary_lines.append(
                f"{len(open_items)} still active in planning"
            )

        return {
            "episode_count": len(linked),
            "open_count": len(open_items),
            "scheduled_count": len(scheduled_items),
            "featured_episode_id": featured.get("id"),
            "featured_title": featured_title,
            "featured_release_status": featured_release_status,
            "featured_production_status": featured_production_status,
            "featured_release_date": featured_release_date,
            "next_scheduled_release_date": _normalize_text((next_scheduled[0] if next_scheduled else {}).get("release_date")),
            "summary_label": " · ".join(summary_lines),
        }

    def _build_guest_workflow_context(
        self,
        guest: Dict[str, Any],
        interviews: list[Dict[str, Any]],
        episodes: list[Dict[str, Any]],
        *,
        linked_interviews: Optional[list[Dict[str, Any]]] = None,
        linked_episodes: Optional[list[Dict[str, Any]]] = None,
        application_status: str = "",
    ) -> Dict[str, Any]:
        """Summarize whether a dashboard guest is already active beyond intake review."""
        linked_interviews = (
            linked_interviews
            if linked_interviews is not None
            else [item for item in interviews if self._interview_belongs_to_guest(item, guest)]
        )
        linked_episodes = (
            linked_episodes
            if linked_episodes is not None
            else [item for item in episodes if self._episode_belongs_to_guest(item, guest)]
        )
        reference = datetime.now(timezone.utc)

        def as_reference(value: Any) -> Optional[datetime]:
            parsed = self._parse_datetime_static(value)
            if not parsed:
                return None
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)

        future_interviews = 0
        past_interviews = 0
        for interview in linked_interviews:
            if _normalize_text(interview.get("status")).lower() == "cancelled":
                continue
            scheduled_for = as_reference(interview.get("scheduled_for"))
            if not scheduled_for:
                continue
            if scheduled_for >= reference:
                future_interviews += 1
            else:
                past_interviews += 1

        released_episodes = sum(
            1
            for episode in linked_episodes
            if _normalize_text(episode.get("release_status")).lower() == "released"
        )
        scheduled_episodes = sum(
            1
            for episode in linked_episodes
            if _normalize_text(episode.get("release_status")).lower() == "scheduled"
        )

        canonical_status = _normalize_text(application_status).lower()
        canonical_dashboard = {
            "accepted": ("accepted", "Accepted"),
            "declined": ("rejected", "Declined"),
            "withdrawn": ("skipped", "Withdrawn"),
        }.get(canonical_status)
        if canonical_dashboard:
            dashboard_status, dashboard_status_label = canonical_dashboard
        elif canonical_status in {"submitted", "triage", "needs_information"}:
            # Canonical pending/review states override a stale legacy decision field.
            if released_episodes:
                dashboard_status, dashboard_status_label = "released_episode", "released episode"
            elif scheduled_episodes:
                dashboard_status, dashboard_status_label = "scheduled_episode", "scheduled episode"
            elif linked_episodes:
                dashboard_status, dashboard_status_label = "in_planning", "in planning"
            elif future_interviews:
                dashboard_status, dashboard_status_label = "scheduled_interview", "scheduled interview"
            elif past_interviews:
                dashboard_status, dashboard_status_label = "interviewed", "interviewed"
            else:
                dashboard_status, dashboard_status_label = "unprocessed", "unprocessed"
        elif _normalize_text(guest.get("email_status")):
            dashboard_status = _normalize_text(guest.get("email_status")).lower()
            dashboard_status_label = _normalize_text(guest.get("email_status"))
        elif released_episodes:
            dashboard_status = "released_episode"
            dashboard_status_label = "released episode"
        elif scheduled_episodes:
            dashboard_status = "scheduled_episode"
            dashboard_status_label = "scheduled episode"
        elif linked_episodes:
            dashboard_status = "in_planning"
            dashboard_status_label = "in planning"
        elif future_interviews:
            dashboard_status = "scheduled_interview"
            dashboard_status_label = "scheduled interview"
        elif past_interviews:
            dashboard_status = "interviewed"
            dashboard_status_label = "interviewed"
        elif guest.get("is_processed"):
            dashboard_status = "processed"
            dashboard_status_label = "processed"
        else:
            dashboard_status = "unprocessed"
            dashboard_status_label = "unprocessed"

        return {
            "interview_count": len(linked_interviews),
            "future_interview_count": future_interviews,
            "past_interview_count": past_interviews,
            "planning_episode_count": len(linked_episodes),
            "released_episode_count": released_episodes,
            "scheduled_episode_count": scheduled_episodes,
            "dashboard_processed": dashboard_status != "unprocessed",
            "dashboard_status": dashboard_status,
            "dashboard_status_label": dashboard_status_label,
        }

    @staticmethod
    def _research_payload(value: Any) -> Optional[Dict[str, Any]]:
        """Parse stored guest research JSON into a stable object."""
        if isinstance(value, dict):
            return value
        text = _normalize_text(value)
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _research_freshness(updated_at: Any) -> Dict[str, Any]:
        """Summarize how fresh stored guest research is."""
        updated_text = _normalize_text(updated_at)
        if not updated_text:
            return {"status": "missing", "label": "Not researched yet", "age_days": None}
        normalized = updated_text.replace("Z", "+00:00")
        try:
            updated_dt = datetime.fromisoformat(normalized)
        except ValueError:
            return {"status": "unknown", "label": "Research date unavailable", "age_days": None}
        if updated_dt.tzinfo is None:
            updated_dt = updated_dt.replace(tzinfo=timezone.utc)
        age_days = max(0, int((datetime.now(timezone.utc) - updated_dt.astimezone(timezone.utc)).total_seconds() // 86400))
        if age_days <= 30:
            return {"status": "fresh", "label": f"Fresh · {age_days}d ago", "age_days": age_days}
        if age_days <= 90:
            return {"status": "aging", "label": f"Aging · {age_days}d ago", "age_days": age_days}
        return {"status": "stale", "label": f"Stale · {age_days}d ago", "age_days": age_days}

    @staticmethod
    def _decorate_research_payload(research: Any, updated_at: Any = None) -> Optional[Dict[str, Any]]:
        """Attach stable metadata to stored guest research payloads."""
        if not isinstance(research, dict):
            return None
        decorated = dict(research)
        research_updated_at = _normalize_text(decorated.get("updated_at")) or _normalize_text(updated_at)
        mode = _normalize_text(decorated.get("research_mode")) or "manual"
        cache_status = _normalize_text(decorated.get("cache_status")) or "ready"
        decorated["updated_at"] = research_updated_at
        decorated["research_mode"] = mode
        decorated["cache_status"] = cache_status
        decorated["freshness"] = GuestWebService._research_freshness(research_updated_at)
        # Older successful research records predate release-timing guidance.
        # Derive it for presentation without mutating the guest on a read.
        if cache_status == "ready" and not isinstance(decorated.get("release_timing_recommendation"), dict):
            decorated["release_timing_recommendation"] = build_release_timing_recommendation(decorated)
        return decorated

    @staticmethod
    def _guest_has_public_profile_hint(guest: Dict[str, Any]) -> bool:
        """Check whether a guest has enough public profile data for web research."""
        return bool(
            _normalize_text(guest.get("website"))
            or _normalize_text(guest.get("social_media_handles"))
            or _normalize_text(guest.get("social_handles"))
        )

    @staticmethod
    def _website_host(value: Any) -> str:
        text = _normalize_text(value)
        if not text:
            return ""
        first_chunk = re.split(r"[\s\r\n,;]+", text, maxsplit=1)[0].strip()
        if not first_chunk:
            return ""
        normalized = first_chunk if "://" in first_chunk else f"https://{first_chunk}"
        try:
            host = urlsplit(normalized).netloc.casefold()
        except ValueError:
            return ""
        return re.sub(r"^www\.", "", host)

    @staticmethod
    def _name_tokens(value: Any) -> list[str]:
        text = _normalize_text(value)
        if not text:
            return []
        tokens = re.findall(r"[a-z0-9]+", text.casefold())
        honorifics = {"mr", "mrs", "ms", "dr", "prof", "rev", "sir", "jr", "sr", "ii", "iii", "iv"}
        filtered = [token for token in tokens if token not in honorifics]
        return filtered

    def _name_match_score(self, episode_name: Any, guest_name: Any) -> int:
        episode_tokens = self._name_tokens(episode_name)
        guest_tokens = self._name_tokens(guest_name)
        if not episode_tokens or not guest_tokens:
            return 0
        if episode_tokens == guest_tokens:
            return 100

        episode_set = set(episode_tokens)
        guest_set = set(guest_tokens)
        overlap = episode_set & guest_set
        if not overlap:
            return 0

        first_episode = episode_tokens[0]
        first_guest = guest_tokens[0]
        last_episode = episode_tokens[-1]
        last_guest = guest_tokens[-1]

        if (
            first_episode != first_guest
            and last_episode == last_guest
            and len(overlap) >= min(2, len(episode_set), len(guest_set))
        ):
            return 90
        # A missing middle name/initial is a safe variant only when the first and
        # last name still agree.  Treating any two-token subset as compatible
        # caused "John Graham" to match "John Graham Harper" and made Planning
        # relabel one person's episode with another person's guest profile.
        if (
            episode_set <= guest_set
            and len(episode_set) >= 2
            and first_episode == first_guest
            and last_episode == last_guest
        ):
            return 85
        if (
            guest_set <= episode_set
            and len(guest_set) >= 2
            and first_episode == first_guest
            and last_episode == last_guest
        ):
            return 85
        if last_episode == last_guest and len(overlap) >= 1 and len(episode_set) >= 2 and len(guest_set) >= 2:
            return 70
        return 0

    def _build_guest_lookup_indexes(self, guests: list[Dict[str, Any]]) -> Dict[str, Any]:
        """Build O(1) lookup indexes for guests to avoid repeated linear searches."""
        guest_id_index: Dict[str, Dict[str, Any]] = {}
        email_index: Dict[str, list[Dict[str, Any]]] = {}
        website_index: Dict[str, list[Dict[str, Any]]] = {}
        
        for guest in guests:
            guest_id = _normalize_text(guest.get("id"))
            if guest_id:
                guest_id_index[guest_id] = guest

            # Index by email (case-insensitive)
            email = _normalize_text(guest.get("email")).casefold()
            if email:
                email_index.setdefault(email, []).append(guest)
            
            # Index by website host
            host = self._website_host(guest.get("website"))
            if host:
                website_index.setdefault(host, []).append(guest)
        
        return {
            "guest_id_index": guest_id_index,
            "email_index": email_index,
            "website_index": website_index,
            "all_guests": guests,
        }

    def _build_guest_link_indexes(
        self,
        interviews: list[Dict[str, Any]],
        episodes: list[Dict[str, Any]],
    ) -> Dict[str, Dict[str, Dict[Any, list[Dict[str, Any]]]]]:
        """Index interviews and episodes by the same safe identity keys used for matching.

        Dashboard rendering needs each guest's linked records. Scanning every
        episode/interview per guest is O(guests × records); these buckets make it
        a handful of dictionary lookups while preserving the exact match rules.
        """
        episode_index: Dict[str, Dict[Any, list[Dict[str, Any]]]] = {
            "guest_id": {}, "email": {}, "host": {}, "name": {},
        }
        interview_index: Dict[str, Dict[Any, list[Dict[str, Any]]]] = {
            "guest_id": {}, "email": {}, "name": {},
        }

        def add(bucket: Dict[Any, list[Dict[str, Any]]], key: Any, record: Dict[str, Any]) -> None:
            if key:
                bucket.setdefault(key, []).append(record)

        for episode in episodes:
            add(episode_index["guest_id"], str(episode.get("guest_id") or "").strip(), episode)
            add(episode_index["email"], _normalize_text(episode.get("guest_email")).casefold(), episode)
            add(episode_index["host"], self._website_host(episode.get("website")), episode)
            add(episode_index["name"], tuple(self._name_tokens(episode.get("guest_name"))), episode)

        for interview in interviews:
            add(interview_index["guest_id"], str(interview.get("guest_id") or "").strip(), interview)
            add(interview_index["email"], _normalize_text(interview.get("guest_email")).casefold(), interview)
            add(
                interview_index["name"],
                tuple(self._name_tokens(interview.get("guest_name") or interview.get("title"))),
                interview,
            )

        return {"interviews": interview_index, "episodes": episode_index}

    def _guest_link_keys(self, guest: Dict[str, Any]) -> Dict[str, Any]:
        """Return the identity keys used to look up a guest's linked records."""
        return {
            "guest_id": str(guest.get("id") or "").strip(),
            "email": _normalize_text(guest.get("email")).casefold(),
            "host": self._website_host(guest.get("website")),
            "name": tuple(self._name_tokens(guest.get("full_name") or guest.get("name"))),
        }

    @staticmethod
    def _linked_guest_records(
        index: Dict[str, Dict[Any, list[Dict[str, Any]]]],
        keys: Dict[str, Any],
    ) -> list[Dict[str, Any]]:
        """Union the records that safely match any of a guest's identity keys."""
        linked: list[Dict[str, Any]] = []
        seen: set[int] = set()
        for dimension, bucket in index.items():
            key = keys.get(dimension)
            if not key:
                continue
            for record in bucket.get(key, ()):
                marker = id(record)
                if marker in seen:
                    continue
                seen.add(marker)
                linked.append(record)
        return linked

    def _guest_name_compatible(self, episode: Dict[str, Any], guest: Dict[str, Any], *, minimum_score: int = 85) -> bool:
        """Return whether an episode name safely points at a specific guest."""
        episode_name = _normalize_text(episode.get("guest_name"))
        guest_name = _normalize_text(guest.get("full_name") or guest.get("name"))
        if not episode_name or not guest_name:
            return True
        return self._name_match_score(episode_name, guest_name) >= minimum_score

    def _episode_title_guest_prefix_conflicts(self, episode: Dict[str, Any], guest: Dict[str, Any]) -> bool:
        """Catch imported titles that still carry a different guest name prefix."""
        title = _normalize_text(episode.get("episode_title"))
        guest_name = _normalize_text(guest.get("full_name") or guest.get("name"))
        if not title or not guest_name or ":" not in title:
            return False

        prefix = title.split(":", 1)[0].strip()
        prefix_tokens = self._name_tokens(prefix)
        guest_tokens = self._name_tokens(guest_name)
        if len(prefix_tokens) < 2 or len(prefix_tokens) > 4 or len(guest_tokens) < 2:
            return False

        # A colon-prefixed two-name title such as "Mark Robinson: ..." should not
        # be recommended under a different dashboard guest like Jonathan Robinson.
        return self._name_match_score(prefix, guest_name) < 85

    def _unique_compatible_guest(
        self,
        episode: Dict[str, Any],
        candidates: list[Dict[str, Any]],
        *,
        require_name_when_many: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Pick one safe guest from identity candidates without crossing agency/shared inbox wires."""
        if not candidates:
            return None
        if len(candidates) == 1 and (not require_name_when_many or self._guest_name_compatible(episode, candidates[0])):
            return candidates[0]
        compatible = [guest for guest in candidates if self._guest_name_compatible(episode, guest)]
        if len(compatible) == 1:
            return compatible[0]
        return None

    def _find_matching_guest_with_indexes(
        self, episode: Dict[str, Any], guest_indexes: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Find the best matching guest using pre-built indexes for O(1) lookups."""
        episode_guest_id = _normalize_text(episode.get("guest_id"))
        email_key = _normalize_text(episode.get("guest_email")).casefold()
        website_host = self._website_host(episode.get("website"))
        episode_name = episode.get("guest_name")
        
        guest_id_index = guest_indexes["guest_id_index"]
        email_index = guest_indexes["email_index"]
        website_index = guest_indexes["website_index"]
        all_guests = guest_indexes["all_guests"]

        if episode_guest_id and episode_guest_id in guest_id_index:
            matched = guest_id_index[episode_guest_id]
            if self._guest_name_compatible(episode, matched):
                return matched

        # Fast email lookup, but avoid shared agency inbox collisions.
        if email_key and email_key in email_index:
            matched = self._unique_compatible_guest(episode, email_index[email_key])
            if matched:
                return matched

        # Fast O(1) website host lookup
        if website_host and website_host in website_index:
            matched = self._unique_compatible_guest(episode, website_index[website_host])
            if matched:
                return matched

        # Name matching - still need to check all guests, but only if no email/website match
        scored_matches: list[tuple[int, Dict[str, Any]]] = []
        for guest in all_guests:
            guest_name = guest.get("full_name") or guest.get("name")
            score = self._name_match_score(episode_name, guest_name)
            if score > 0:
                scored_matches.append((score, guest))

        if not scored_matches:
            return None

        scored_matches.sort(key=lambda item: (item[0], int(item[1].get("id") or 0)), reverse=True)
        best_score = scored_matches[0][0]
        best_matches = [guest for score, guest in scored_matches if score == best_score]
        if best_score >= 85 and len(best_matches) == 1:
            return best_matches[0]

        return None

    def _find_matching_guest_strict(
        self, episode: Dict[str, Any], guest_indexes: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Strict guest matching for recommendations without fuzzy cross-guest rewrites.
        
        This is used for filtering recommendations to ensure we only show episodes
        where we have high confidence the guest exists in our database.
        """
        episode_guest_id = _normalize_text(episode.get("guest_id"))
        email_key = _normalize_text(episode.get("guest_email")).casefold()
        website_host = self._website_host(episode.get("website"))
        
        guest_id_index = guest_indexes["guest_id_index"]
        email_index = guest_indexes["email_index"]
        website_index = guest_indexes["website_index"]

        if episode_guest_id and episode_guest_id in guest_id_index:
            matched = guest_id_index[episode_guest_id]
            if self._guest_name_compatible(episode, matched) and not self._episode_title_guest_prefix_conflicts(episode, matched):
                return matched

        # Allow exact email only when it points to one name-compatible guest.
        if email_key and email_key in email_index:
            matched = self._unique_compatible_guest(episode, email_index[email_key])
            if matched and not self._episode_title_guest_prefix_conflicts(episode, matched):
                return matched

        # Allow exact website only when it points to one name-compatible guest.
        if website_host and website_host in website_index:
            matched = self._unique_compatible_guest(episode, website_index[website_host])
            if matched and not self._episode_title_guest_prefix_conflicts(episode, matched):
                return matched

        if not email_key and not website_host:
            scored_matches: list[tuple[int, Dict[str, Any]]] = []
            for guest in guest_indexes["all_guests"]:
                score = self._name_match_score(episode.get("guest_name"), guest.get("full_name") or guest.get("name"))
                if score >= 95:
                    scored_matches.append((score, guest))
            scored_matches.sort(key=lambda item: (item[0], int(item[1].get("id") or 0)), reverse=True)
            if scored_matches and len([item for item in scored_matches if item[0] == scored_matches[0][0]]) == 1:
                matched = scored_matches[0][1]
                if not self._episode_title_guest_prefix_conflicts(episode, matched):
                    return matched

        return None

    def _find_matching_guest(self, episode: Dict[str, Any], guests: list[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Find the best matching guest for an episode by stable identifiers, then safe name variants."""
        email_key = _normalize_text(episode.get("guest_email")).casefold()
        website_host = self._website_host(episode.get("website"))
        episode_name = episode.get("guest_name")

        for guest in guests:
            if email_key and _normalize_text(guest.get("email")).casefold() == email_key:
                return guest

        host_matches: list[Dict[str, Any]] = []
        for guest in guests:
            guest_host = self._website_host(guest.get("website"))
            if website_host and guest_host and guest_host == website_host:
                host_matches.append(guest)

        if len(host_matches) == 1:
            return host_matches[0]

        scored_matches: list[tuple[int, Dict[str, Any]]] = []
        for guest in guests:
            guest_name = guest.get("full_name") or guest.get("name")
            score = self._name_match_score(episode_name, guest_name)
            if score > 0:
                scored_matches.append((score, guest))

        if not scored_matches:
            return None

        scored_matches.sort(key=lambda item: (item[0], int(item[1].get("id") or 0)), reverse=True)
        best_score = scored_matches[0][0]
        best_matches = [guest for score, guest in scored_matches if score == best_score]
        if best_score >= 85 and len(best_matches) == 1:
            return best_matches[0]

        return None

    def _persist_guest_research(self, guest: Dict[str, Any], research: Dict[str, Any]) -> Dict[str, Any]:
        """Save refreshed public-profile research back onto the guest record."""
        guest_id = guest.get("id")
        if not str(guest_id or "").isdigit():
            return guest
        current = self.database.get_guest_by_id(int(guest_id))
        if not current:
            return guest
        research = dict(research)
        research["release_timing_recommendation"] = build_release_timing_recommendation(research)
        updated_guest = dict(current)
        updated_guest["guest_research"] = json.dumps(research, ensure_ascii=False)
        updated_guest["guest_research_updated_at"] = research.get("updated_at")
        self.database.update_guest_by_id(int(guest_id), updated_guest)
        refreshed = self.database.get_guest_by_id(int(guest_id))
        return serialize_guest(refreshed) if refreshed else guest

    def _persist_guest_research_failure(self, guest: Dict[str, Any], error_message: str, mode: str = "auto") -> Dict[str, Any]:
        """Cache a failed research attempt so repeated runs do not retry the same bad source forever."""
        guest_id = guest.get("id")
        if not str(guest_id or "").isdigit():
            return guest
        current = self.database.get_guest_by_id(int(guest_id))
        if not current:
            return guest
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        failure_payload = {
            "summary": "",
            "likely_topics": [],
            "timely_signals": [],
            "sources": [],
            "updated_at": now,
            "research_mode": mode,
            "cache_status": "failed",
            "last_error": _normalize_text(error_message),
        }
        updated_guest = dict(current)
        updated_guest["guest_research"] = json.dumps(failure_payload, ensure_ascii=False)
        updated_guest["guest_research_updated_at"] = now
        self.database.update_guest_by_id(int(guest_id), updated_guest)
        refreshed = self.database.get_guest_by_id(int(guest_id))
        return serialize_guest(refreshed) if refreshed else guest

    def _auto_research_guest_for_episode(self, episode: Dict[str, Any], guests: list[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Auto-research a matched guest so planning can rely on real profile evidence."""
        matched_guest = self._find_matching_guest(episode, guests)
        if not matched_guest:
            return None
        existing_research = self._decorate_research_payload(
            self._research_payload(matched_guest.get("guest_research")),
            matched_guest.get("guest_research_updated_at"),
        )
        if existing_research:
            if existing_research.get("cache_status") == "failed":
                return None
            return existing_research
        if not self._guest_has_public_profile_hint(matched_guest):
            return existing_research
        try:
            research = research_guest_from_public_web(matched_guest)
        except ValueError as exc:
            self._persist_guest_research_failure(matched_guest, str(exc), mode="auto")
            return existing_research
        research["research_mode"] = "auto"
        research["cache_status"] = "ready"
        refreshed_guest = self._persist_guest_research(matched_guest, research)
        matched_guest.update(refreshed_guest)
        return self._decorate_research_payload(
            self._research_payload(refreshed_guest.get("guest_research")) or research,
            refreshed_guest.get("guest_research_updated_at") or research.get("updated_at"),
        )

    def _auto_research_episode_profile(self, episode: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Use the episode's own guest name and website as a direct research fallback."""
        if not _normalize_text(episode.get("guest_name")) or not _normalize_text(episode.get("website")):
            return None
        try:
            research = research_guest_from_public_web(
                {
                    "full_name": episode.get("guest_name"),
                    "email": episode.get("guest_email"),
                    "website": episode.get("website"),
                    "social_media_handles": "",
                    "social_handles": "",
                }
            )
        except ValueError:
            return None
        research["research_mode"] = "auto_episode"
        research["cache_status"] = "ready"
        return self._decorate_research_payload(research, research.get("updated_at"))

    def _match_guest_research(self, episode: Dict[str, Any], guests: list[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Attach guest research to planning records by guest email first, then by name."""
        matched_guest = self._find_matching_guest(episode, guests)
        if not matched_guest:
            return None
        research = self._decorate_research_payload(
            self._research_payload(matched_guest.get("guest_research")),
            matched_guest.get("guest_research_updated_at"),
        )
        if research and research.get("cache_status") == "failed":
            return None
        return research

    def _match_guest_research_with_indexes(self, episode: Dict[str, Any], guest_indexes: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Attach guest research to planning records using pre-built indexes."""
        matched_guest = self._find_matching_guest_with_indexes(episode, guest_indexes)
        if not matched_guest:
            return None
        research = self._decorate_research_payload(
            self._research_payload(matched_guest.get("guest_research")),
            matched_guest.get("guest_research_updated_at"),
        )
        if research and research.get("cache_status") == "failed":
            return None
        return research

    def _match_guest_profile_context(self, episode: Dict[str, Any], guests: list[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Attach compact guest profile context from the Mirror Talk database."""
        matched_guest = self._find_matching_guest(episode, guests)
        if matched_guest is None:
            return None

        return {
            "profession": _normalize_text(matched_guest.get("profession")),
            "background": _normalize_text(matched_guest.get("background")),
            "faith_practice": _normalize_text(matched_guest.get("faith_practice")),
            "core_values": _normalize_text(matched_guest.get("core_values")),
            "passionate_topics": _normalize_text(matched_guest.get("passionate_topics")),
        }

    def _match_guest_profile_context_with_indexes(self, episode: Dict[str, Any], guest_indexes: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Attach compact guest profile context using pre-built indexes."""
        matched_guest = self._find_matching_guest_with_indexes(episode, guest_indexes)
        if matched_guest is None:
            return None

        return {
            "profession": _normalize_text(matched_guest.get("profession")),
            "background": _normalize_text(matched_guest.get("background")),
            "faith_practice": _normalize_text(matched_guest.get("faith_practice")),
            "core_values": _normalize_text(matched_guest.get("core_values")),
            "passionate_topics": _normalize_text(matched_guest.get("passionate_topics")),
        }

    def _build_episode_outreach_summary(self, episode: Dict[str, Any]) -> Dict[str, Any]:
        """Summarize the outreach checklist and next activation step for an episode."""
        plan = _normalize_outreach_plan(episode.get("outreach_plan"))
        completed_steps = [step for step in OUTREACH_STEP_DEFINITIONS if plan.get(step["key"])]
        pending_steps = [step for step in OUTREACH_STEP_DEFINITIONS if not plan.get(step["key"])]
        completed_count = len(completed_steps)
        total_count = len(OUTREACH_STEP_DEFINITIONS)
        release_status = _normalize_text(episode.get("release_status")).lower()

        if release_status == "released" and not pending_steps:
            next_step = "Launch cycle complete. Use the weekend review to fold insights into the next episode."
        elif pending_steps:
            first_pending = pending_steps[0]
            next_step = f"Next outreach step: {first_pending['day']} {first_pending['title'].lower()}."
        else:
            next_step = "No outreach tasks have been started yet."

        return {
            "plan": plan,
            "completed_count": completed_count,
            "total_count": total_count,
            "progress_label": f"{completed_count}/{total_count} outreach steps complete",
            "next_step": next_step,
            "completed_labels": [step["title"] for step in completed_steps[:3]],
            "pending_labels": [step["title"] for step in pending_steps[:3]],
        }

    def _build_weekly_outreach_focus(self, episodes: list[Dict[str, Any]]) -> Dict[str, Any]:
        """Build a weekly outreach spotlight for operations."""
        reference = datetime.now()

        def episode_rank(item: Dict[str, Any]) -> tuple[int, float]:
            release_date = self._parse_datetime_static(item.get("release_date"))
            if release_date:
                delta_days = abs((release_date - reference).total_seconds())
                return (0, delta_days)
            interview_date = self._parse_datetime_static(item.get("interview_date"))
            if interview_date:
                delta_days = abs((interview_date - reference).total_seconds())
                return (1, delta_days)
            return (2, float(item.get("id") or 0) * -1)

        eligible = [
            item
            for item in episodes
            if _normalize_text(item.get("release_status")).lower() in {"scheduled", "released"}
        ]
        spotlight = min(eligible, key=episode_rank) if eligible else None

        return {
            "social_focus": [
                {"day": "Tuesday", "theme": "Launch and attention spike"},
                {"day": "Wednesday", "theme": "Momentum and engagement"},
                {"day": "Thursday", "theme": "Discovery and SEO amplification"},
                {"day": "Friday", "theme": "Connection and relationship building"},
            ],
            "spotlight_episode": spotlight,
            "spotlight_summary": self._build_episode_outreach_summary(spotlight) if spotlight else None,
        }

    def _build_operations_alerts(self, interviews: list[Dict[str, Any]]) -> Dict[str, Any]:
        """Highlight duplicate future bookings and stale calendar holds."""
        reference = datetime.now(timezone.utc)
        duplicate_groups: Dict[str, list[Dict[str, Any]]] = {}
        cleanup_candidates: list[Dict[str, Any]] = []
        missing_calendar: list[Dict[str, Any]] = []
        active_future_interviews: list[tuple[datetime, Dict[str, Any]]] = []

        for interview in interviews:
            scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
            normalized_scheduled = self._interview_datetime_utc(interview, scheduled_for)
            if not scheduled_for or not normalized_scheduled:
                continue
            future_or_current = normalized_scheduled >= reference
            status = _normalize_text(interview.get("status")).lower()
            confirmation = _normalize_text(interview.get("confirmation_status")).lower()
            guest_id = _normalize_text(interview.get("guest_id"))
            guest_name = _normalize_text(interview.get("guest_name"))
            guest_email = _normalize_text(interview.get("guest_email"))
            guest_key = (
                f"id:{guest_id}" if guest_id else f"name:{guest_name}" if guest_name else f"email:{guest_email}" if guest_email else ""
            )

            if future_or_current and status != "cancelled" and confirmation != "declined" and guest_key:
                duplicate_groups.setdefault(guest_key, []).append(interview)
            if future_or_current and status != "cancelled" and confirmation not in {"declined", "reschedule_requested"}:
                active_future_interviews.append((normalized_scheduled, interview))

            if _normalize_text(interview.get("calendar_event_id")) and (
                status == "cancelled" or confirmation in {"declined", "reschedule_requested"}
            ):
                reason = "Cancelled interview still linked to Google Calendar." if status == "cancelled" else "Guest declined or asked to reschedule, but the calendar slot still exists."
                cleanup_candidates.append(
                    {
                        "id": interview.get("id"),
                        "guest_name": _normalize_text(interview.get("guest_name")),
                        "title": _normalize_text(interview.get("title")),
                        "scheduled_for": interview.get("scheduled_for"),
                        "reason": reason,
                    }
                )

            is_public_booking = "through the Mirror Talk guest booking flow." in _normalize_text(interview.get("notes"))
            if (
                future_or_current
                and status != "cancelled"
                and confirmation not in {"declined", "reschedule_requested"}
                and is_public_booking
                and not _normalize_text(interview.get("calendar_event_id"))
            ):
                missing_calendar.append(
                    {
                        "id": interview.get("id"),
                        "guest_name": guest_name,
                        "title": _normalize_text(interview.get("title")),
                        "scheduled_for": interview.get("scheduled_for"),
                        "reason": "This guest booking was saved, but no Google Calendar event is linked.",
                    }
                )

        duplicate_alerts = []
        for items in duplicate_groups.values():
            if len(items) < 2:
                continue
            sorted_items = self._sort_interviews_by_upcoming_priority(items, reference=reference)
            duplicate_alerts.append(
                {
                    "guest_name": _normalize_text(sorted_items[0].get("guest_name")) or "Guest",
                    "count": len(sorted_items),
                    "interviews": [
                        {
                            "id": item.get("id"),
                            "title": _normalize_text(item.get("title")),
                            "scheduled_for": item.get("scheduled_for"),
                        }
                        for item in sorted_items
                    ],
                }
            )

        duplicate_alerts.sort(key=lambda item: item["guest_name"].lower())
        slot_conflicts: list[Dict[str, Any]] = []
        duration = timedelta(minutes=self._booking_duration_minutes())
        active_future_interviews.sort(key=lambda item: item[0])
        for index, (left_start, left) in enumerate(active_future_interviews):
            left_end = left_start + duration
            for right_start, right in active_future_interviews[index + 1:]:
                if right_start >= left_end:
                    break
                slot_conflicts.append({
                    "scheduled_for": left_start.isoformat(),
                    "interviews": [
                        {"id": left.get("id"), "guest_name": _normalize_text(left.get("guest_name")), "scheduled_for": left.get("scheduled_for")},
                        {"id": right.get("id"), "guest_name": _normalize_text(right.get("guest_name")), "scheduled_for": right.get("scheduled_for")},
                    ],
                    "reason": "Two active interviews overlap within the configured recording duration.",
                })
        cleanup_candidates.sort(key=lambda item: _normalize_text(item.get("scheduled_for")))
        missing_calendar.sort(key=lambda item: _normalize_text(item.get("scheduled_for")))
        missing_confirmation = [
            {
                "id": item.get("id"),
                "guest_name": _normalize_text(item.get("guest_name")),
                "title": _normalize_text(item.get("title")),
                "scheduled_for": item.get("scheduled_for"),
                "reason": "This guest booking has no booking-confirmation delivery record.",
            }
            for item in self.database.list_public_bookings_missing_confirmation(include_historical=True)
        ]
        return {
            "double_bookings": duplicate_alerts,
            "slot_conflicts": slot_conflicts,
            "calendar_cleanup": cleanup_candidates,
            "calendar_missing": missing_calendar,
            "confirmation_missing": missing_confirmation,
        }

    @staticmethod
    def _parse_datetime_static(value: Any) -> Optional[datetime]:
        """Parse simple date/datetime strings used in planning records."""
        text = _normalize_text(value)
        if not text:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            return None

    def _normalize_episode_record(self, episode: Dict[str, Any]) -> Dict[str, Any]:
        """Fix stale imported planning states based on current release dates."""
        normalized = dict(episode)
        normalized_status = _normalize_episode_release_status(
            _normalize_text(episode.get("release_date")),
            _normalize_text(episode.get("release_status")),
        )
        normalized["release_status"] = normalized_status
        if normalized_status == "released":
            normalized["production_status"] = "released"
        if normalized_status == "scheduled" and _normalize_text(normalized.get("production_status")).lower() == "released":
            normalized["production_status"] = "ready"
        normalized["outreach_plan"] = _normalize_outreach_plan(normalized.get("outreach_plan"))
        normalized["outreach_summary"] = self._build_episode_outreach_summary(normalized)
        return normalized

    def _summarize_episode_for_list(self, episode: Dict[str, Any]) -> Dict[str, Any]:
        """Return an episode payload suitable for large list views."""
        summarized = dict(episode)
        transcript_text = _normalize_text(summarized.get("transcript_text"))
        summarized["transcript_available"] = bool(transcript_text)
        if transcript_text:
            summarized["transcript_text"] = ""
            summarized["transcript_omitted"] = True
        else:
            summarized["transcript_omitted"] = False

        # List payloads are transferred for every episode on each planning load.
        # Drop fields that the planning workspace never renders (they remain
        # available from /api/episodes/{id}) so the queue stays fast to open.
        for field_name in (
            "published_description",
            "guest_profile_context",
            "audio_enclosure_url",
            "public_episode_url",
            "rss_artwork_url",
        ):
            summarized.pop(field_name, None)

        # The card only renders the next step; the full outreach summary is
        # reserved for the detail/editor surfaces.
        outreach_summary = summarized.get("outreach_summary")
        if isinstance(outreach_summary, dict):
            summarized["outreach_summary"] = {"next_step": outreach_summary.get("next_step")}

        # Recommendation history is displayed as a short recent-activity list.
        history = summarized.get("recommendation_history")
        if isinstance(history, list) and len(history) > 5:
            summarized["recommendation_history"] = history[:5]

        # Remove other large text fields to reduce payload size
        for field_name in ["recommendation_reason", "show_notes", "promotional_copy"]:
            if field_name in summarized and len(str(summarized.get(field_name, ""))) > 500:
                summarized[field_name] = str(summarized[field_name])[:500] + "..."

        return summarized

    def get_episode(self, episode_id: int) -> Dict[str, Any]:
        """Return one full episode record for editing."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")
        return self._normalize_episode_record(episode)

    @staticmethod
    def _episode_match_key(value: Any) -> str:
        """Create a conservative normalized title key for transcript sync."""
        normalized = _normalize_text(value).lower()
        normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
        return " ".join(part for part in normalized.split() if part)

    @staticmethod
    def _word_tokens(value: Any) -> list[str]:
        """Split a text into normalized comparison tokens."""
        normalized = _normalize_text(value).lower()
        normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
        return [part for part in normalized.split() if len(part) > 1]

    @classmethod
    def _person_tokens(cls, value: Any) -> list[str]:
        """Split a guest name into meaningful person tokens."""
        stop_words = {"and", "with", "the", "podcast", "mirror", "talk"}
        return [part for part in cls._word_tokens(value) if part not in stop_words]

    @staticmethod
    def _extract_guest_name_from_interview_title(title: Any, fallback_name: Any) -> str:
        """Prefer the real guest participant list when an interview title includes the host too."""

        def strip_host_participants(value: str) -> str:
            if not value:
                return ""
            value = re.sub(
                r"^(?:a\s+)?(?:soulful conversation|mirror talk|conversation|interview)\s+with\s+",
                "",
                value,
                flags=re.IGNORECASE,
            ).strip(" -,:")
            parts = [
                part.strip(" -,:")
                for part in re.split(r"\s*(?:,|&|\band\b)\s*", value, flags=re.IGNORECASE)
                if part.strip(" -,:")
            ]
            if len(parts) < 2:
                return value

            guest_parts = [part for part in parts if not any(hint in part.lower() for hint in HOST_NAME_HINTS)]
            if not guest_parts or len(guest_parts) == len(parts):
                return value
            if len(guest_parts) == 1:
                return guest_parts[0]
            return " & ".join(guest_parts)

        fallback = strip_host_participants(_normalize_text(fallback_name))
        text = strip_host_participants(_normalize_text(title))
        return text or fallback

    @classmethod
    def _episode_title_overlap_score(cls, episode: Dict[str, Any], remote_episode: Dict[str, Any]) -> int:
        """Score title/topic overlap to break ties for guest-based matches."""
        local_tokens = set(cls._word_tokens(episode.get("episode_title"))) | set(cls._word_tokens(episode.get("topic")))
        remote_tokens = set(cls._word_tokens(remote_episode.get("title")))
        if not local_tokens or not remote_tokens:
            return 0
        overlap = len(local_tokens & remote_tokens)
        return min(overlap * 10, 60)

    @classmethod
    def _episode_date_proximity_score(cls, episode: Dict[str, Any], remote_episode: Dict[str, Any]) -> int:
        """Use publish/release proximity as a supporting match signal."""
        local_date = (
            cls._parse_datetime_static(episode.get("release_date"))
            or cls._parse_datetime_static(episode.get("interview_date"))
        )
        remote_date = cls._parse_datetime_static(remote_episode.get("published_at"))
        if not local_date or not remote_date:
            return 0
        day_gap = abs((local_date.date() - remote_date.date()).days)
        if day_gap <= 3:
            return 80
        if day_gap <= 14:
            return 50
        if day_gap <= 45:
            return 20
        return 0

    @classmethod
    def _score_ask_episode_match(cls, episode: Dict[str, Any], remote_episode: Dict[str, Any]) -> tuple[int, str]:
        """Return a conservative score and method for Ask Mirror Talk matching."""
        local_title_key = cls._episode_match_key(episode.get("episode_title"))
        remote_title_key = cls._episode_match_key(remote_episode.get("title"))
        if local_title_key and remote_title_key and local_title_key == remote_title_key:
            return 1000, "title"

        guest_tokens = cls._person_tokens(episode.get("guest_name"))
        if not guest_tokens:
            return 0, ""

        remote_title_tokens = set(cls._word_tokens(remote_episode.get("title")))
        remote_description_tokens = set(cls._word_tokens(remote_episode.get("description")))
        overlap_bonus = cls._episode_title_overlap_score(episode, remote_episode)
        date_bonus = cls._episode_date_proximity_score(episode, remote_episode)
        surname_token = guest_tokens[-1] if len(guest_tokens) > 1 else guest_tokens[0]

        if all(token in remote_title_tokens for token in guest_tokens):
            return 800 + overlap_bonus + date_bonus, "guest_title"
        if all(token in remote_description_tokens for token in guest_tokens):
            return 700 + overlap_bonus + date_bonus, "guest_description"

        title_hits = sum(token in remote_title_tokens for token in guest_tokens)
        if len(guest_tokens) >= 2 and title_hits >= len(guest_tokens) - 1 and surname_token in remote_title_tokens:
            return 500 + overlap_bonus + date_bonus, "guest_partial"

        primary_tokens = [surname_token] if len(guest_tokens) > 1 else [guest_tokens[0]]

        partial_title_hits = sum(token in remote_title_tokens for token in primary_tokens)
        partial_description_hits = sum(token in remote_description_tokens for token in primary_tokens)
        if partial_title_hits and (date_bonus >= 50 or overlap_bonus >= 20):
            return 360 + overlap_bonus + date_bonus, "guest_name_fragment"
        if partial_description_hits and date_bonus >= 50:
            return 320 + overlap_bonus + date_bonus, "guest_name_fragment"

        return 0, ""

    @classmethod
    def _summarize_ask_match_candidate(
        cls,
        episode: Dict[str, Any],
        remote_episode: Dict[str, Any],
        score: int,
        method: str,
    ) -> Dict[str, Any]:
        """Return a compact candidate summary for ambiguous Ask matches."""
        local_date = episode.get("release_date") or episode.get("interview_date")
        remote_date = remote_episode.get("published_at")
        return {
            "id": remote_episode.get("id"),
            "title": _normalize_text(remote_episode.get("title")),
            "published_at": _normalize_text(remote_date),
            "score": score,
            "method": method,
            "has_transcript": bool(_normalize_text(remote_episode.get("transcript_text"))),
            "date_gap_days": cls._ask_candidate_date_gap_days(local_date, remote_date),
        }

    @classmethod
    def _ask_candidate_date_gap_days(cls, local_value: Any, remote_value: Any) -> Optional[int]:
        """Return the absolute day gap between local and remote dates when both are available."""
        local_date = cls._parse_datetime_static(local_value)
        remote_date = cls._parse_datetime_static(remote_value)
        if not local_date or not remote_date:
            return None
        return abs((local_date.date() - remote_date.date()).days)

    @staticmethod
    def _records_to_csv(records: list[Dict[str, Any]], fields: list[str]) -> str:
        """Serialize records to CSV using the selected fields."""
        buffer = StringIO()
        writer = DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for record in records:
            writer.writerow({field: record.get(field, "") for field in fields})
        return buffer.getvalue()

    @staticmethod
    def _records_to_xlsx(records: list[Dict[str, Any]], fields: list[str]) -> bytes:
        """Serialize records to an Excel workbook using the selected fields."""
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Export"
        worksheet.append(fields)
        for record in records:
            worksheet.append([record.get(field, "") for field in fields])

        output = BytesIO()
        workbook.save(output)
        return output.getvalue()

    def create_guest(self, payload: Dict[str, Any], source_name: str = FORM_SOURCE_NAME) -> Dict[str, Any]:
        """Create a guest directly from the web form."""
        guest_data = build_guest_payload(payload, source_name=source_name)
        guest_id, _ = self.database.upsert_guest(guest_data)
        # A newly created identity must be visible immediately. Expensive
        # enrichment remains lazy, but cached guest lists cannot retain a stale count.
        self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        guest = self.database.get_guest_by_id(guest_id)
        return serialize_guest(guest) if guest else {"id": guest_id}

    def _email_used_by_other_guest(self, email: str, guest_name: str) -> bool:
        """Return whether an email is already associated with another guest name."""
        normalized_email = _normalize_text(email).casefold()
        normalized_name = _normalize_text(guest_name).casefold()
        if not normalized_email or not normalized_name:
            return False
        for guest in self.database.get_all_guests():
            if _normalize_text(guest.get("email")).casefold() != normalized_email:
                continue
            existing_name = _normalize_text(guest.get("full_name") or guest.get("name")).casefold()
            if existing_name and existing_name != normalized_name:
                return True
        return False

    @staticmethod
    def _public_intake_link(full_name: str = "", email: str = "") -> str:
        """Return the guest-facing intake URL, optionally prefilled."""
        configured = os.environ.get(PUBLIC_INTAKE_URL_ENV_VAR, "").strip()
        if configured:
            base_url = configured
        else:
            booking_base = os.environ.get(BOOKING_BASE_URL_ENV_VAR, "").strip()
            if booking_base:
                normalized_booking_base = booking_base.rstrip("/")
                if normalized_booking_base.endswith("/book"):
                    base_url = f"{normalized_booking_base[:-len('/book')]}/intake"
                else:
                    base_url = f"{normalized_booking_base}/intake"
            else:
                base_url = "https://go.mirrortalkpodcast.com/intake"
        # Never place guest PII (name/email) in a URL. URLs leak into access logs,
        # browser history and referrers; the guest types these fields on the form.
        return base_url

    def _activate_referral_agent_contact(self, guest: Dict[str, Any]) -> None:
        """Attach the recorded agency representative after the guest applies directly."""
        try:
            original = json.loads(str(guest.get("original_data") or "{}"))
        except (TypeError, ValueError):
            original = {}
        if not isinstance(original, dict):
            return
        if _normalize_text(original.get("application_role")).lower() != "on_behalf":
            return
        agency_email = _normalize_text(original.get("agency_email"))
        agency_name = _normalize_text(original.get("agency_name")) or "Agency representative"
        guest_email = _normalize_text(guest.get("email"))
        if not agency_email or not _is_valid_email_address(agency_email):
            return
        if guest_email and agency_email.casefold() == guest_email.casefold():
            return
        guest_id = guest.get("id")
        if not str(guest_id or "").isdigit():
            return
        existing_contacts = self.database.list_guest_communication_contacts(int(guest_id))
        if any(_normalize_text(item.get("email")).casefold() == agency_email.casefold() for item in existing_contacts):
            return
        self.database.upsert_guest_communication_contact(
            int(guest_id),
            email=agency_email,
            name=agency_name,
            role="representative",
            cc_policy="all_guest_emails",
            source="verified_agency_referral",
        )

    def _create_agency_referral(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Create a soft agency referral and send the real intake link to the guest."""
        agency_name = _normalize_text(payload.get("agency_name"))
        agency_email = _normalize_text(payload.get("agency_email"))
        guest_name = _normalize_text(payload.get("represented_guest_name"))
        guest_email = _normalize_text(payload.get("represented_guest_email"))
        if not agency_name:
            raise WebInterfaceError("Please share the agency or representative name.")
        if agency_email and not _is_valid_email_address(agency_email):
            raise WebInterfaceError("Please enter a valid agency email address or leave it blank.")
        if not guest_name:
            raise WebInterfaceError("Please share the guest's full name.")
        if not _is_valid_email_address(guest_email):
            raise WebInterfaceError("Please share the guest's real email address so we can contact them directly.")

        referral_note = (
            f"Agency referral from {agency_name}"
            + (f" ({agency_email})" if agency_email else "")
            + ". Awaiting a personal intake submission from the guest."
        )
        # Public referrals must never overwrite an existing guest or attach a CC
        # recipient. Unverified agencies only trigger a guest-owned invitation.
        guest_data = build_guest_payload(
            {
                "application_role": "on_behalf",
                "agency_name": agency_name,
                "agency_email": agency_email,
                "represented_guest_name": guest_name,
                "represented_guest_email": guest_email,
                "full_name": guest_name,
                "email": guest_email,
                "additional_info": referral_note,
                "background": "Agency-introduced referral awaiting the guest's own application.",
                "profession": "",
                "passionate_topics": "",
                "message": "",
                "has_social_media": "",
            },
            source_name=AGENCY_REFERRAL_SOURCE_NAME,
        )
        validate_intake_payload(guest_data)
        existing = self.database.find_existing_guest({"full_name": "", "email": guest_email})
        if existing:
            guest = serialize_guest(existing)
        else:
            guest_id = self.database.insert_guest(guest_data)
            self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
            guest = serialize_guest(self.database.get_guest_by_id(int(guest_id)) or {"id": guest_id})
        self._send_guest_self_application_request_email(
            guest_name,
            guest_email,
            self._public_intake_link(),
            agency_name,
            agency_email,
        )
        response = dict(guest)
        response["submission_mode"] = "agency_referral"
        response["message"] = (
            f"Thank you. We’ve emailed {guest_name} their personal Mirror Talk application link so they can apply in their own voice."
        )
        return response

    def create_intake_submission(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Create a guest submission from the public intake questionnaire."""
        application_role = _normalize_text(payload.get("application_role")).lower()
        if application_role == "on_behalf":
            return self._create_agency_referral(payload)

        if application_role != "self":
            raise WebInterfaceError("Please choose whether you are applying for yourself or on behalf of someone else.")

        full_name = _normalize_text(payload.get("full_name"))
        email = _normalize_text(payload.get("email"))
        if _normalize_text(payload.get("self_attestation")).lower() != "yes":
            raise WebInterfaceError("Please confirm that you are the guest applying for yourself before submitting.")
        if self._email_used_by_other_guest(email, full_name):
            raise WebInterfaceError(
                "Please use the guest's own personal or professional email address. We noticed this email is already associated with a different guest."
            )
        validate_intake_payload(payload, require_required_fields=True)
        guest_data = build_guest_payload(payload, source_name=INTAKE_SOURCE_NAME)
        # A public submission may append an application for an existing verified
        # email identity, but it must never select a guest by name alone or clear
        # an existing acceptance/booking token.
        existing = self.database.find_existing_guest({"full_name": "", "email": email})
        if existing:
            guest_id = int(existing["id"])
            self.database.create_guest_application(guest_id, guest_data)
            # An agency representative is attached only after the guest has
            # personally completed the application from the referral invite.
            # This keeps agents in the loop without letting the public referral
            # endpoint attach arbitrary CC recipients.
            self._activate_referral_agent_contact(existing)
            if bool(existing.get("is_processed")):
                self.database.mark_guest_unprocessed(guest_id)
            self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        else:
            guest_id = self.database.insert_guest(guest_data)
            self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        guest = serialize_guest(self.database.get_guest_by_id(guest_id) or {"id": guest_id})
        self._send_intake_confirmation_email(guest)
        return guest

    def import_guest_file(self, filename: str, content: bytes, encoding: str = "utf-8") -> Dict[str, int]:
        """Import guests from an uploaded CSV or Excel file."""
        suffix = Path(filename).suffix.lower()
        if suffix not in {".csv", ".xlsx", ".xls"}:
            raise WebInterfaceError("Please upload a CSV or Excel file.")

        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp_file:
            tmp_file.write(content)
            temp_path = Path(tmp_file.name)

        try:
            return self.database.import_from_file(str(temp_path), encoding=encoding, source_name=filename)
        finally:
            temp_path.unlink(missing_ok=True)

    def update_guest_status(self, guest_id: int, status: str, skip_reason: str = "") -> Dict[str, Any]:
        """Update a guest processing status."""
        normalized_status = status.strip().lower()

        application_status = {
            "accepted": "accepted",
            "rejected": "declined",
            "skipped": "withdrawn",
            "unprocessed": "submitted",
            "processed": "triage",
        }.get(normalized_status)
        if not application_status:
            raise WebInterfaceError(f"Unsupported status: {status}")
        # One transactional service updates canonical application state and the
        # legacy guest projection together; no partial writes can survive.
        try:
            self.database.apply_guest_application_status(
                guest_id, application_status, reason=skip_reason,
                actor="operator", source="guest_dashboard", email_sent=False,
            )
        except (ValueError, RuntimeError) as exc:
            raise WebInterfaceError(str(exc)) from exc

        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")
        self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        return serialize_guest(guest)

    def update_guest_application_status(
        self, guest_id: int, status: str, *, reason: str = "", actor: str = "operator"
    ) -> Dict[str, Any]:
        """Move the latest application through its explicit review lifecycle."""
        try:
            application = self.database.apply_guest_application_status(
                guest_id, status, reason=reason, actor=actor,
                source="guest_dashboard", email_sent=False,
            )
        except (ValueError, RuntimeError) as exc:
            raise WebInterfaceError(str(exc)) from exc
        self._invalidate_payload_cache("guests", "guests_lite")
        return application

    def send_guest_decision_email(self, guest_id: int, status: str, custom_message: str = "") -> Dict[str, Any]:
        """Send an approval/decline email and persist the resulting decision."""
        return self.send_guest_decision_email_message(guest_id, status, subject="", body="", custom_message=custom_message)

    def _email_personalization(self, email_manager: Any, record: Mapping[str, Any]) -> Dict[str, str]:
        """Build bounded, previewable email context for a guest-linked record."""
        if not hasattr(email_manager, "build_personalization_context"):
            return {}
        guest = record
        guest_id = record.get("guest_id") or record.get("id") if "guest_research" in record else record.get("guest_id")
        if guest_id and "guest_research" not in record:
            guest = self.database.get_guest_by_id(int(guest_id)) or record
        return email_manager.build_personalization_context(guest)

    def _representative_cc_recipients(
        self, guest: Mapping[str, Any], *, email_type: str,
    ) -> list[str]:
        """Return every active representative for any guest-facing email."""
        guest_email = _normalize_text(guest.get("email"))
        recipients: list[str] = []
        guest_id = guest.get("id") or guest.get("guest_id")
        if guest_id:
            for contact in self.database.list_guest_communication_contacts(int(guest_id)):
                representative_email = _normalize_text(contact.get("email"))
                if contact.get("role") != "representative" or contact.get("cc_policy") not in {"coordination", "all_guest_emails"}:
                    continue
                if _is_valid_email_address(representative_email) and representative_email.casefold() != guest_email.casefold():
                    recipients.append(representative_email)
        if recipients:
            return self._resolve_email_recipients(guest_email, recipients)[1:]

        # Compatibility fallback for an unmigrated in-memory guest payload.
        meta = _build_submission_meta(dict(guest)) or {}
        representative_email = _normalize_text(meta.get("agency_email")) if meta.get("mode") == "agency_referral" else ""
        if _is_valid_email_address(representative_email) and representative_email.casefold() != guest_email.casefold():
            return [representative_email]
        return []

    def _representative_cc_for_record(
        self, record: Mapping[str, Any], *, email_type: str,
    ) -> list[str]:
        """Resolve a representative only through an explicit guest link or guest record."""
        guest: Mapping[str, Any] = record
        if not record.get("original_data"):
            guest_id = record.get("guest_id")
            if not guest_id and record.get("interview_id"):
                linked_interview = self.database.get_interview_by_id(int(record["interview_id"])) or {}
                guest_id = linked_interview.get("guest_id")
            if not guest_id:
                return []
            guest = self.database.get_guest_by_id(int(guest_id)) or {}
        return self._representative_cc_recipients(guest, email_type=email_type)

    def _smart_email_draft(
        self,
        *,
        email_type: str,
        record: Mapping[str, Any],
        template: Mapping[str, Any],
        operational_context: Optional[Mapping[str, Any]] = None,
        tailor: bool = False,
        representative_copied: bool = False,
    ) -> Dict[str, Any]:
        """Return one validated draft contract with an explainable deterministic fallback."""
        subject = _normalize_text(template.get("subject"))
        body = str(template.get("body") or "").strip()
        automatic_cc = self._representative_cc_for_record(record, email_type=email_type)
        representative_copied = representative_copied or bool(automatic_cc)
        result = {
            **dict(template),
            "subject": subject,
            "body": body,
            "draft_source": "approved_template",
            "tailored": False,
            "tailoring_notice": "",
            "cc_recipients": automatic_cc,
        }
        if not tailor:
            return result

        assistant = self._get_ai_assistant()
        if not assistant or not hasattr(assistant, "tailor_email_draft"):
            result["tailoring_notice"] = "AI tailoring is unavailable; the approved template is shown."
            return result

        guest: Mapping[str, Any] = record
        guest_id = record.get("guest_id")
        if guest_id:
            guest = self.database.get_guest_by_id(int(guest_id)) or record
        try:
            tailored = assistant.tailor_email_draft(
                email_type=email_type,
                guest_data=dict(guest),
                base_subject=subject,
                base_body=body,
                operational_context=dict(operational_context or {}),
                representative_copied=representative_copied,
            )
        except Exception:
            tailored = None
        if not tailored:
            result["tailoring_notice"] = "Tailoring could not be completed; the approved template is shown."
            return result

        tailored_subject = _normalize_text(tailored.get("subject"))
        tailored_body = str(tailored.get("body") or "").strip()
        required_urls = set(re.findall(r"https?://[^\s<>]+", body))
        missing_urls = [url for url in required_urls if url not in tailored_body]
        if (
            not tailored_subject
            or not tailored_body
            or len(tailored_subject) > 200
            or len(tailored_body) > 12000
            or missing_urls
        ):
            result["tailoring_notice"] = "Tailoring failed safety validation; the approved template is shown."
            return result
        result.update(
            subject=tailored_subject,
            body=tailored_body,
            draft_source="ai_tailored_from_approved_template",
            tailored=True,
            tailoring_notice="Review the tailored draft before sending.",
        )
        return result

    def get_guest_decision_email_template(
        self, guest_id: int, status: str, variant: str = "", *, tailor: bool = False,
        representative_copied: bool = False,
    ) -> Dict[str, Any]:
        """Return the default approval/decline email template for dashboard editing."""
        normalized_status = status.strip().lower()
        if normalized_status not in {"accepted", "rejected"}:
            raise WebInterfaceError("Only accepted or rejected emails can be sent.")

        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")

        guest_name = (guest.get("full_name") or guest.get("name") or "Guest").strip()
        email_manager = self._build_email_manager()

        if normalized_status == "accepted":
            acceptance_kwargs = {"booking_url": self._booking_link_for_guest(guest_id)}
            personalization = self._email_personalization(email_manager, guest)
            if personalization:
                acceptance_kwargs["personalization"] = personalization
            if variant:
                acceptance_kwargs["variant"] = variant
            try:
                template = email_manager.get_acceptance_template(guest_name, **acceptance_kwargs)
            except ValueError as exc:
                raise WebInterfaceError(str(exc)) from exc
        else:
            try:
                template = email_manager.get_rejection_template(guest_name, **({"variant": variant} if variant else {}))
            except ValueError as exc:
                raise WebInterfaceError(str(exc)) from exc
        variants = email_manager.template_variants(normalized_status) if hasattr(email_manager, "template_variants") else []
        draft = self._smart_email_draft(
            email_type=normalized_status,
            record=guest,
            template=template,
            operational_context={"decision": normalized_status, "booking_url": self._booking_link_for_guest(guest_id)},
            tailor=tailor,
            representative_copied=representative_copied,
        )
        return {**draft, "variant": variant or ("warm" if normalized_status == "accepted" else "considered"), "variants": variants}

    def send_guest_decision_email_message(
        self,
        guest_id: int,
        status: str,
        subject: str = "",
        body: str = "",
        custom_message: str = "",
        additional_recipients: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Send an approval/decline email and persist the resulting decision."""
        normalized_status = status.strip().lower()
        if normalized_status not in {"accepted", "rejected"}:
            raise WebInterfaceError("Only accepted or rejected emails can be sent.")

        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")

        guest_email = (guest.get("email") or "").strip()
        if not guest_email:
            raise WebInterfaceError("This guest does not have an email address.")

        automatic_cc = self._representative_cc_recipients(guest, email_type=normalized_status)
        cc_recipients = self._resolve_email_recipients(
            guest_email, [*automatic_cc, *(additional_recipients or [])]
        )[1:]

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        guest_name = (guest.get("full_name") or guest.get("name") or "Guest").strip()
        applications = self.database.list_guest_applications(guest_id)
        application_id = applications[0]["id"] if applications else guest_id
        decision_key = f"guest_decision:{application_id}:{normalized_status}"

        subject = subject.strip()
        body = body.strip()

        if not subject or not body:
            template_manager = self._template_capable_manager(email_manager, "get_acceptance_template")
            template = (
                template_manager.get_acceptance_template(
                    guest_name, custom_message, booking_url=self._booking_link_for_guest(guest_id)
                )
                if normalized_status == "accepted"
                else template_manager.get_rejection_template(guest_name, custom_message)
            )
            subject = subject or template["subject"]
            body = body or template["body"]

        outbox_id = self._queue_approved_email(
            email_type=f"guest_decision_{normalized_status}", sent_to=guest_email,
            subject=subject, body=body, idempotency_key=decision_key,
            correlation_id=f"guest:{guest_id}", cc_recipients=cc_recipients,
        )

        try:
            self.database.apply_guest_application_status(
                guest_id, "accepted" if normalized_status == "accepted" else "declined",
                reason=custom_message, actor="operator", source="decision_email", email_sent=True,
            )
        except (ValueError, RuntimeError) as exc:
            # Outbox entry is already idempotently queued; record the failure
            # visibly instead of leaving a misleading legacy projection.
            raise WebInterfaceError(f"The email was queued but the decision could not be recorded: {exc}") from exc

        self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        updated_guest = self.database.get_guest_by_id(guest_id)
        if not updated_guest:
            raise WebInterfaceError("Guest not found after email send.")
        result = serialize_guest(updated_guest)
        result["email_delivery"] = self.database.get_email_outbox_by_id(outbox_id)
        return result

    def _queue_approved_email(
        self, *, email_type: str, sent_to: str, subject: str, body: str,
        idempotency_key: str, correlation_id: str = "", interview_id: Optional[int] = None,
        attachments: Optional[Sequence[Dict[str, object]]] = None,
        cc_recipients: Optional[Sequence[str]] = None,
    ) -> int:
        """Persist an approved message before attempting its external side effect."""
        manager = self._build_email_manager()
        provider = "resend" if manager.resend_api_key else "smtp"
        attachments_json = ""
        if attachments:
            attachments_json = json.dumps([
                {"filename": str(item["filename"]),
                 "content_b64": b64encode(bytes(item["content"])).decode("ascii")}
                for item in attachments
            ], ensure_ascii=False, separators=(",", ":"))
        outbox_id = self.database.enqueue_email_outbox(
            interview_id=interview_id, email_type=email_type, sent_to=sent_to,
            subject=subject, body=body, attachments_json=attachments_json,
            provider=provider, max_attempts=BOOKING_CONFIRMATION_OUTBOX_MAX_ATTEMPTS,
            idempotency_key=idempotency_key, correlation_id=correlation_id,
            cc_recipients=cc_recipients,
        )
        # Keep the UI responsive while still making the first attempt immediately.
        self.process_pending_email_outbox(
            limit=1, worker_id=f"request-{secrets.token_hex(6)}", outbox_id=outbox_id
        )
        self._invalidate_payload_cache("operations")
        return outbox_id

    @staticmethod
    def _resolve_email_recipients(
        primary_recipient: str,
        additional_recipients: Optional[Sequence[str]] = None,
    ) -> list[str]:
        """Validate and deduplicate operator-supplied recipients while retaining the primary address."""
        if isinstance(additional_recipients, str):
            additional_recipients = [additional_recipients]
        recipients = [primary_recipient]
        seen_recipients = {primary_recipient.casefold()}
        for raw_recipient in additional_recipients or []:
            recipient = str(raw_recipient).strip()
            if not recipient:
                continue
            if any(character in recipient for character in "\r\n,;") or recipient.count("@") != 1:
                raise WebInterfaceError(f"Invalid additional recipient email address: {recipient}")
            local_part, domain = recipient.rsplit("@", 1)
            if not local_part or "." not in domain or domain.startswith(".") or domain.endswith("."):
                raise WebInterfaceError(f"Invalid additional recipient email address: {recipient}")
            normalized_recipient = recipient.casefold()
            if normalized_recipient not in seen_recipients:
                recipients.append(recipient)
                seen_recipients.add(normalized_recipient)
        if len(recipients) > 20:
            raise WebInterfaceError("A maximum of 20 recipients can be included in one email.")
        return recipients

    def delete_guest(self, guest_id: int, confirm_name: str = "") -> Dict[str, Any]:
        """Delete a guest and return a small confirmation payload."""
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")

        guest_name = _normalize_text(guest.get("full_name") or guest.get("name"))
        normalized_confirm_name = _normalize_text(confirm_name)
        needs_strong_confirmation = bool(guest.get("is_processed")) or bool(_normalize_text(guest.get("email_status")))
        if needs_strong_confirmation and guest_name and normalized_confirm_name != guest_name:
            raise WebInterfaceError(
                f'Type "{guest.get("full_name") or guest.get("name")}" to delete this processed guest.'
            )

        self.database.delete_guest(guest_id)
        # Invalidate all caches on delete since list changes
        self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        return {"deleted": True, "id": guest_id}

    def update_guest(self, guest_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Update core guest details without overwriting source/status metadata."""
        current = self.database.get_guest_by_id(guest_id)
        if not current:
            raise WebInterfaceError("Guest not found.")

        updated_guest = {
            "row_version": payload.get("row_version") or current.get("row_version"),
            "owner": _normalize_text(payload.get("owner")) if "owner" in payload else current.get("owner"),
            "full_name": _normalize_text(payload.get("full_name")) or _normalize_text(current.get("full_name") or current.get("name")),
            "email": _normalize_text(payload.get("email")) or _normalize_text(current.get("email")),
            "website": _normalize_text(payload.get("website")) or _normalize_text(current.get("website")),
            "profession": _normalize_text(payload.get("profession")) or _normalize_text(current.get("profession")),
            "social_handles": _normalize_text(payload.get("social_handles")) or _normalize_text(current.get("social_media_handles")),
            "background": _normalize_text(payload.get("background")) or _normalize_text(current.get("background")),
            "motivation": _normalize_text(payload.get("motivation")) or _normalize_text(current.get("motivation")),
            "life_experiences": _normalize_text(payload.get("life_experiences")) or _normalize_text(current.get("life_experiences")),
            "core_values": _normalize_text(payload.get("core_values")) or _normalize_text(current.get("core_values")),
            "faith": _normalize_text(payload.get("faith")) or _normalize_text(current.get("faith_practice")),
            "alignment": _normalize_text(payload.get("alignment")) or _normalize_text(current.get("beliefs_align")),
            "favorite_quote": _normalize_text(payload.get("favorite_quote")) or _normalize_text(current.get("favorite_quote")),
            "passionate_topics": _normalize_text(payload.get("passionate_topics")) or _normalize_text(current.get("passionate_topics")),
            "message": _normalize_text(payload.get("message")) or _normalize_text(current.get("message_takeaway")),
            "experience": _normalize_text(payload.get("experience")) or _normalize_text(current.get("podcast_experience")),
            "additional_info": _normalize_text(payload.get("additional_info")) or _normalize_text(current.get("additional_info")),
            "has_social_media": _normalize_text(payload.get("has_social_media")) or _normalize_text(current.get("following_us")),
            "marketing_opt_in": (
                _is_marketing_opted_in(payload.get("marketing_opt_in"))
                if "marketing_opt_in" in payload
                else bool(current.get("marketing_opt_in"))
            ),
            "is_processed": current.get("is_processed"),
            "email_status": current.get("email_status"),
            "email_sent_at": current.get("email_sent_at"),
            "skip_reason": current.get("skip_reason"),
            "original_file_name": current.get("original_file_name"),
            "original_data": current.get("original_data"),
            "guest_research": current.get("guest_research"),
            "guest_research_updated_at": current.get("guest_research_updated_at"),
            "booking_override": current.get("booking_override"),
        }

        if "booking_override" in payload:
            updated_guest["booking_override"] = self._normalize_booking_override_payload(payload.get("booking_override"))

        if not updated_guest["full_name"]:
            raise WebInterfaceError("Full name is required.")

        if updated_guest["email"] and "@" not in updated_guest["email"]:
            raise WebInterfaceError("Email address must contain '@'.")

        try:
            self.database.update_guest_by_id(guest_id, updated_guest)
        except RuntimeError as exc:
            # The editor carries a row version.  A background refresh or another
            # operator may have saved first; never turn that expected conflict into
            # an opaque 500 response.
            raise WebInterfaceError("This guest changed while you were editing. Refresh and apply your changes again.") from exc
        except sqlite3.Error as exc:
            logger.exception("Guest save failed for guest_id=%s", guest_id)
            raise WebInterfaceError("Guest could not be saved. Check the name and email, then try again.") from exc
        self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest could not be saved.")
        return serialize_guest(guest)

    def _research_guest_with_comprehensive_fallback(self, guest: Dict[str, Any]) -> Dict[str, Any]:
        """Read known profile URLs first, then run comprehensive web search on failure."""
        try:
            return research_guest_from_public_web(guest)
        except ValueError as direct_error:
            try:
                research = research_guest_from_google_search(guest)
            except ValueError as search_error:
                raise ValueError(
                    f"{direct_error} Search fallback: {search_error}"
                ) from search_error
            fallback = dict(research.get("search_fallback") or {})
            fallback["triggered_by"] = "direct_public_web_failed"
            fallback["direct_error"] = str(direct_error)[:240]
            research["search_fallback"] = fallback
            return research

    def research_guest(self, guest_id: int) -> Dict[str, Any]:
        """Fetch public profile context for a guest and store it for copilot use."""
        current = self.database.get_guest_by_id(guest_id)
        if not current:
            raise WebInterfaceError("Guest not found.")

        try:
            research = self._research_guest_with_comprehensive_fallback(current)
        except ValueError as exc:
            raise WebInterfaceError(str(exc))
        research["research_mode"] = "manual"
        research["cache_status"] = "ready"
        self._persist_guest_research(current, research)
        self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest could not be saved after research.")
        return serialize_guest(guest)

    def retry_guest_research_with_search(self, guest_id: int) -> Dict[str, Any]:
        """Retry failed guest research by using Google search results as a rescue source."""
        current = self.database.get_guest_by_id(guest_id)
        if not current:
            raise WebInterfaceError("Guest not found.")

        existing_research = self._decorate_research_payload(
            self._research_payload(current.get("guest_research")),
            current.get("guest_research_updated_at"),
        )
        if not existing_research or existing_research.get("cache_status") != "failed":
            raise WebInterfaceError("Search-assisted retry is only available for guests whose research has already failed.")

        try:
            research = research_guest_from_google_search(current)
        except ValueError as exc:
            raise WebInterfaceError(str(exc))
        research["research_mode"] = "manual"
        research["cache_status"] = "ready"
        self._persist_guest_research(current, research)
        self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest could not be saved after search-assisted research.")
        return serialize_guest(guest)

    def bulk_research_guests(self, limit: int = BULK_GUEST_RESEARCH_BATCH_SIZE) -> Dict[str, Any]:
        """Research missing guest profiles in bounded batches for faster planning copilot prep."""
        limit = max(1, min(100, int(limit or BULK_GUEST_RESEARCH_BATCH_SIZE)))
        guests = [serialize_guest(guest) for guest in self.database.get_all_guests()]
        actionable: list[Dict[str, Any]] = []
        skipped_cached = 0
        skipped_failed = 0
        skipped_missing_profile = 0

        for guest in guests:
            existing_research = self._decorate_research_payload(
                self._research_payload(guest.get("guest_research")),
                guest.get("guest_research_updated_at"),
            )
            if existing_research:
                if existing_research.get("cache_status") == "failed":
                    skipped_failed += 1
                else:
                    skipped_cached += 1
                continue
            if not self._guest_has_public_profile_hint(guest):
                skipped_missing_profile += 1
                continue
            actionable.append(guest)

        researched = 0
        errors: list[str] = []
        for guest in actionable[:limit]:
            try:
                research = self._research_guest_with_comprehensive_fallback(guest)
            except ValueError as exc:
                errors.append(f"{_normalize_text(guest.get('full_name')) or 'Guest'}: {exc}")
                self._persist_guest_research_failure(guest, str(exc), mode="manual")
                continue
            research["research_mode"] = "manual"
            research["cache_status"] = "ready"
            self._persist_guest_research(guest, research)
            researched += 1

        if researched or errors:
            # Only invalidate on bulk research since multiple guests changed
            self._invalidate_payload_cache("guests", "guests_lite", "planning", "planning_ai_copilot")
        return {
            "researched": researched,
            "errors": errors[:5],
            "skipped_cached": skipped_cached,
            "skipped_failed": skipped_failed,
            "skipped_missing_profile": skipped_missing_profile,
            "remaining_eligible": max(0, len(actionable) - limit),
            "processed_batch_size": min(limit, len(actionable)),
            "eligible_total": len(actionable),
        }

    def delete_interview(self, interview_id: int, confirm_label: str = "") -> Dict[str, Any]:
        """Delete an interview and return a small confirmation payload."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")
        expected_label = _normalize_text(interview.get("guest_name")) or _normalize_text(interview.get("title"))
        if expected_label and _normalize_text(confirm_label) != expected_label:
            raise WebInterfaceError(
                f'Type "{interview.get("guest_name") or interview.get("title")}" to delete this interview.'
            )
        self.database.delete_interview(interview_id)
        self._invalidate_payload_cache("operations", "planning", "planning_ai_copilot")
        return {"deleted": True, "id": interview_id}

    def create_interview(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Create or update an interview record."""
        guest_timezone = _normalize_text(payload.get("guest_timezone"))
        if guest_timezone:
            guest_timezone = self._resolve_booking_timezone_name(guest_timezone)
        interview_data = {
            "id": payload.get("id"),
            "row_version": payload.get("row_version"),
            "guest_id": int(payload["guest_id"]) if str(payload.get("guest_id") or "").isdigit() else None,
            "guest_name": _normalize_text(payload.get("guest_name")),
            "guest_email": _normalize_text(payload.get("guest_email")),
            "calendar_event_id": _normalize_text(payload.get("calendar_event_id")),
            "calendar_source": _normalize_text(payload.get("calendar_source")),
            "event_updated_at": _normalize_text(payload.get("event_updated_at")),
            "last_synced_at": _normalize_text(payload.get("last_synced_at")),
            "title": _normalize_text(payload.get("title")),
            "scheduled_for": _normalize_text(payload.get("scheduled_for")),
            "timezone": _normalize_text(payload.get("timezone")) or "Europe/Berlin",
            "guest_timezone": guest_timezone,
            "join_url": _normalize_text(payload.get("join_url")),
            "status": _normalize_text(payload.get("status")) or "scheduled",
            "confirmation_status": _normalize_text(payload.get("confirmation_status")) or "pending",
            "reminder_status": _normalize_text(payload.get("reminder_status")) or "not_scheduled",
            "reminder_sent_at": _normalize_text(payload.get("reminder_sent_at")),
            "reschedule_token": _normalize_text(payload.get("reschedule_token")),
            "reschedule_token_created_at": _normalize_text(payload.get("reschedule_token_created_at")),
            "notes": _normalize_text(payload.get("notes")),
            "owner": _normalize_text(payload.get("owner")),
            "actor": _normalize_text(payload.get("actor")),
            "source": _normalize_text(payload.get("source")),
            "reason": _normalize_text(payload.get("reason")),
            "correlation_id": _normalize_text(payload.get("correlation_id")),
            "enforce_conflict_check": bool(payload.get("enforce_conflict_check")),
            "conflict_duration_minutes": payload.get("conflict_duration_minutes"),
            "conflict_buffer_minutes": payload.get("conflict_buffer_minutes"),
        }

        if not interview_data["guest_name"]:
            raise WebInterfaceError("Interview guest name is required.")
        if not interview_data["scheduled_for"]:
            raise WebInterfaceError("Interview date and time are required.")

        linked_guest = self._ensure_guest_record_for_interview(interview_data)
        if linked_guest:
            interview_data["guest_id"] = linked_guest.get("id")
            if not interview_data["guest_email"]:
                interview_data["guest_email"] = _normalize_text(linked_guest.get("email"))
            if not interview_data["owner"]:
                interview_data["owner"] = _normalize_text(linked_guest.get("owner"))
            if not interview_data["guest_timezone"]:
                try:
                    booking_override = json.loads(_normalize_text(linked_guest.get("booking_override")) or "{}")
                except (TypeError, ValueError):
                    booking_override = {}
                if isinstance(booking_override, dict) and booking_override.get("timezone"):
                    interview_data["guest_timezone"] = self._resolve_booking_timezone_name(
                        _normalize_text(booking_override.get("timezone"))
                    )
        if not interview_data["title"]:
            interview_data["title"] = f"A soulful conversation with {interview_data['guest_name']}"
        interview_data["actor"] = interview_data["actor"] or "operator"
        interview_data["source"] = interview_data["source"] or "operations"

        try:
            interview_id, _ = self.database.upsert_interview(interview_data)
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "interviews.calendar_event_id" in message:
                raise WebInterfaceError(
                    "This interview could not be saved because its Google Calendar event id is already linked to another interview record."
                ) from exc
            raise WebInterfaceError(f"This interview could not be saved: {message}") from exc
        except ValueError as exc:
            raise WebInterfaceError(str(exc)) from exc
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview could not be saved.")
        # Interview changes don't require guest cache invalidation
        self._invalidate_payload_cache("operations", "planning", "planning_ai_copilot")
        return interview

    def _ensure_guest_record_for_interview(self, interview_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Link an interview to an existing guest when possible, or create a lightweight guest stub."""
        guest_id = interview_data.get("guest_id")
        if str(guest_id or "").isdigit():
            existing = self.database.get_guest_by_id(int(guest_id))
            if existing:
                return existing

        guest_name = _normalize_text(interview_data.get("guest_name"))
        guest_email = _normalize_text(interview_data.get("guest_email"))
        if not guest_name and not guest_email:
            return None

        email_conflict_guest: Optional[Dict[str, Any]] = None
        if guest_name:
            existing = self.database.get_guest_by_name(guest_name)
            if existing:
                return existing

        if guest_email:
            existing = self.database.find_existing_guest({"full_name": "", "email": guest_email})
            if existing:
                existing_name = _normalize_text(existing.get("full_name") or existing.get("name"))
                if not guest_name or not existing_name or existing_name.casefold() == guest_name.casefold():
                    return existing
                email_conflict_guest = existing

        guest_payload = {
            "full_name": guest_name,
            "email": guest_email,
            "website": "",
            "profession": "",
            "background": "",
            "social_handles": "",
            "original_data": json.dumps(
                {
                    "created_from": "operations_interview",
                    "scheduled_for": _normalize_text(interview_data.get("scheduled_for")),
                    "shared_email_with_guest_id": email_conflict_guest.get("id") if email_conflict_guest else None,
                },
                ensure_ascii=False,
            ),
        }
        if email_conflict_guest:
            guest_data = build_guest_payload(guest_payload, source_name=INTERVIEW_SOURCE_NAME)
            guest_id = self.database.insert_guest(guest_data)
            created = {"id": guest_id}
        else:
            created = self.create_guest(guest_payload, source_name=INTERVIEW_SOURCE_NAME)
        return self.database.get_guest_by_id(int(created["id"])) if str(created.get("id") or "").isdigit() else None

    def update_interview(self, interview_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Update an interview record."""
        current = self.database.get_interview_by_id(interview_id)
        if not current:
            raise WebInterfaceError("Interview not found.")

        interview_data = dict(current)
        interview_data.update(payload)
        saved = self.create_interview(interview_data)
        return saved

    def _guest_from_booking_token(self, booking_token: str) -> Dict[str, Any]:
        """Fetch a guest by booking token and ensure the guest can still book."""
        normalized_token = _normalize_text(booking_token)
        if not normalized_token:
            raise WebInterfaceError("This booking link is missing or incomplete. Please use the personal Mirror Talk link sent to your email.")
        guest = self.database.get_guest_by_booking_token(normalized_token)
        if not guest:
            raise WebInterfaceError("This booking link has expired or is no longer active. Please reply to the Mirror Talk email and we’ll gladly send you a fresh personal link.")
        email_status = _normalize_text(guest.get("email_status")).lower()
        if email_status != "accepted":
            raise WebInterfaceError("This guest is not currently eligible to book an interview.")
        return guest

    def _interview_from_reschedule_token(self, booking_token: str) -> Optional[Dict[str, Any]]:
        """Fetch an interview by a secure reschedule token."""
        normalized_token = _normalize_text(booking_token)
        if not normalized_token:
            return None
        interview = self.database.get_interview_by_reschedule_token(normalized_token)
        if not interview:
            return None
        if _normalize_text(interview.get("status")).lower() in {"cancelled", "completed", "no_show"}:
            raise WebInterfaceError(
                "This reschedule link is no longer active. Please reply to the Mirror Talk email and we’ll help you personally."
            )
        created_at = self._parse_datetime(interview.get("reschedule_token_created_at"))
        if created_at and datetime.now(timezone.utc) - created_at.astimezone(timezone.utc) > timedelta(days=30):
            raise WebInterfaceError(
                "This reschedule link has expired. Please reply to the Mirror Talk email and we’ll send a fresh link."
            )
        if not _normalize_text(interview.get("guest_email")):
            raise WebInterfaceError("This interview cannot be rescheduled yet because it is missing the guest email.")
        return interview

    def _public_booking_target(self, booking_token: str) -> Dict[str, Any]:
        """Resolve a public token into a normal booking or a reschedule flow."""
        reschedule_interview = self._interview_from_reschedule_token(booking_token)
        if reschedule_interview:
            guest = None
            guest_id = reschedule_interview.get("guest_id")
            if guest_id:
                guest = self.database.get_guest_by_id(int(guest_id))
            if not guest:
                guest = {
                    "id": guest_id,
                    "full_name": _normalize_text(reschedule_interview.get("guest_name")),
                    "email": _normalize_text(reschedule_interview.get("guest_email")),
                    "booking_override": None,
                }
            proposal = self.database.get_active_interview_reschedule_proposal(int(reschedule_interview["id"]))
            return {
                "guest": guest,
                "reschedule_interview": reschedule_interview,
                "reschedule_mode": True,
                "reschedule_proposal": proposal,
            }

        guest = self._guest_from_booking_token(booking_token)
        return {"guest": guest, "reschedule_interview": None, "reschedule_mode": False, "reschedule_proposal": None}

    @staticmethod
    def _serialize_public_reschedule_proposal(proposal: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Expose only proposal details needed by the secure guest booking page."""
        if not proposal:
            return None
        return {
            "id": proposal.get("id"),
            "mode": proposal.get("mode"),
            "timezone": proposal.get("timezone"),
            "options": list(proposal.get("options") or []),
        }

    def _serialize_public_booking_interview(self, interview: Dict[str, Any]) -> Dict[str, Any]:
        """Return a small safe booking summary for the guest-facing page."""
        serialized = {
            "id": interview.get("id"),
            "scheduled_for": interview.get("scheduled_for"),
            "timezone": interview.get("timezone"),
            "guest_timezone": interview.get("guest_timezone") or interview.get("timezone"),
            "join_url": interview.get("join_url"),
            "status": interview.get("status"),
            "confirmation_status": interview.get("confirmation_status"),
            "title": interview.get("title"),
        }
        delivery = interview.get("booking_confirmation")
        if isinstance(delivery, dict):
            serialized["booking_confirmation"] = {
                "status": _normalize_text(delivery.get("status")) or "queued",
                "message": _normalize_text(delivery.get("message")),
            }
        return serialized

    def _normalize_booking_datetime(self, value: Any) -> Optional[datetime]:
        """Normalize a booking-related datetime into UTC for safe comparisons."""
        parsed = self._parse_datetime(value)
        if not parsed:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _resolve_booking_timezone_name(value: Any) -> Optional[str]:
        """Resolve timezone aliases and validate an IANA timezone for booking configuration."""
        timezone_name = _normalize_text(value)
        if not timezone_name:
            return None
        alias = BOOKING_TIMEZONE_ALIASES.get(timezone_name.upper())
        if alias:
            timezone_name = alias
        try:
            ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise WebInterfaceError("Timezone is invalid. Please refresh the booking page and try again.") from exc
        return timezone_name

    def _guest_facing_timezone(self, interview: Dict[str, Any]) -> str:
        """Return the guest timezone, falling back safely for legacy records."""
        candidate = _normalize_text(interview.get("guest_timezone"))
        if candidate:
            try:
                resolved = self._resolve_booking_timezone_name(candidate)
            except WebInterfaceError:
                resolved = None
            if resolved:
                return resolved
        return _normalize_text(interview.get("timezone")) or self._booking_timezone_name()

    @staticmethod
    def _normalize_booking_override_payload(value: Any) -> Optional[str]:
        """Validate and normalize a guest-specific booking override payload."""
        if value in ("", None, {}):
            return None
        payload = value
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                payload = json.loads(text)
            except (TypeError, ValueError) as exc:
                raise WebInterfaceError("Booking override must be valid JSON.") from exc
        if not isinstance(payload, dict):
            raise WebInterfaceError("Booking override must be a structured object.")

        timezone_name = GuestWebService._resolve_booking_timezone_name(payload.get("timezone"))
        weekdays_raw = payload.get("weekdays")
        slot_times_raw = payload.get("slot_times")
        min_notice_raw = _normalize_text(payload.get("min_notice_hours"))
        days_ahead_raw = _normalize_text(payload.get("days_ahead"))

        weekdays: list[str] = []
        if isinstance(weekdays_raw, str):
            source = [item.strip().upper() for item in weekdays_raw.split(",")]
        elif isinstance(weekdays_raw, (list, tuple)):
            source = [str(item).strip().upper() for item in weekdays_raw]
        else:
            source = []
        for item in source:
            if item in BOOKING_WEEKDAY_CODE_TO_INT and item not in weekdays:
                weekdays.append(item)

        slot_times: list[str] = []
        if isinstance(slot_times_raw, str):
            slot_source = [item.strip() for item in slot_times_raw.split(",")]
        elif isinstance(slot_times_raw, (list, tuple)):
            slot_source = [str(item).strip() for item in slot_times_raw]
        else:
            slot_source = []
        for item in slot_source:
            if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item) and item not in slot_times:
                slot_times.append(item)

        min_notice_hours = None
        if min_notice_raw:
            try:
                min_notice_hours = max(2, min(168, int(min_notice_raw)))
            except ValueError as exc:
                raise WebInterfaceError("Booking override min notice must be a whole number of hours.") from exc

        days_ahead = None
        if days_ahead_raw:
            try:
                days_ahead = max(7, min(180, int(days_ahead_raw)))
            except ValueError as exc:
                raise WebInterfaceError("Booking override days ahead must be a whole number of days.") from exc

        if not any([timezone_name, weekdays, slot_times, min_notice_hours is not None, days_ahead is not None]):
            return None

        normalized = {
            "timezone": timezone_name,
            "weekdays": weekdays,
            "slot_times": slot_times,
            "min_notice_hours": min_notice_hours,
            "days_ahead": days_ahead,
        }
        return json.dumps(normalized, separators=(",", ":"))

    def _guest_booking_settings(self, guest: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve the effective booking settings for a guest, including any safe override."""
        override_raw = guest.get("booking_override")
        override = override_raw if isinstance(override_raw, dict) else {}
        if isinstance(override_raw, str) and override_raw.strip():
            try:
                override = json.loads(override_raw)
            except (TypeError, ValueError):
                override = {}
        override = override if isinstance(override, dict) else {}

        defaults = self.get_booking_availability()
        timezone_name = self._resolve_booking_timezone_name(override.get("timezone")) or defaults["timezone"]
        configured_weekdays = tuple(BOOKING_WEEKDAY_CODE_TO_INT[code] for code in defaults["weekdays"])
        reverse_weekday_codes = {value: key for key, value in BOOKING_WEEKDAY_CODE_TO_INT.items()}
        weekday_codes = [
            code for code in override.get("weekdays", [])
            if isinstance(code, str) and code in BOOKING_WEEKDAY_CODE_TO_INT
        ]
        weekday_values = tuple(BOOKING_WEEKDAY_CODE_TO_INT[code] for code in weekday_codes) if weekday_codes else configured_weekdays
        weekday_codes = tuple(weekday_codes or [reverse_weekday_codes.get(value, "") for value in weekday_values if value in reverse_weekday_codes])

        slot_times = tuple(
            item for item in override.get("slot_times", [])
            if isinstance(item, str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item)
        ) or tuple(defaults["slot_times"])

        days_ahead = override.get("days_ahead")
        if not isinstance(days_ahead, int):
            days_ahead = defaults["days_ahead"]
        min_notice_hours = override.get("min_notice_hours")
        if not isinstance(min_notice_hours, int):
            min_notice_hours = defaults["min_notice_hours"]

        months_ahead = max(1, min(12, (days_ahead + 30) // 31))
        return {
            "timezone": timezone_name,
            "timezone_obj": ZoneInfo(timezone_name),
            "weekday_codes": tuple(code for code in weekday_codes if code),
            "weekdays": tuple(weekday_values),
            "slot_times": tuple(slot_times),
            "days_ahead": days_ahead,
            "months_ahead": months_ahead,
            "min_notice_hours": min_notice_hours,
            "has_override": bool(override),
        }

    @staticmethod
    def _normalize_closed_periods(value: Any) -> list[Dict[str, Any]]:
        """Validate first-class booking closure periods (podcast breaks, holidays)."""
        if isinstance(value, str):
            try:
                value = json.loads(value or "[]")
            except (TypeError, ValueError) as exc:
                raise WebInterfaceError("Closed booking periods must be a valid list.") from exc
        if value in (None, ""):
            return []
        if not isinstance(value, (list, tuple)):
            raise WebInterfaceError("Closed booking periods must be a list.")
        periods: list[Dict[str, Any]] = []
        for item in value:
            if not isinstance(item, dict):
                raise WebInterfaceError("Each closed booking period must be structured data.")
            raw_start = _normalize_text(item.get("start_date") or item.get("start"))
            raw_end = _normalize_text(item.get("end_date") or item.get("end") or raw_start)
            try:
                start_date = date.fromisoformat(raw_start)
                end_date = date.fromisoformat(raw_end)
            except ValueError as exc:
                raise WebInterfaceError("Closed booking periods must use valid YYYY-MM-DD dates.") from exc
            if end_date < start_date:
                raise WebInterfaceError("A closed booking period cannot end before it starts.")
            if (end_date - start_date).days > 366:
                raise WebInterfaceError("A closed booking period cannot exceed 366 days.")
            reason = _normalize_text(item.get("reason"))[:200] or "Podcast break"
            blocks_new = item.get("blocks_new_booking", True)
            blocks_reschedule = item.get("blocks_reschedule", True)
            periods.append({
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "reason": reason,
                "blocks_new_booking": bool(blocks_new) if not isinstance(blocks_new, str) else blocks_new.strip().lower() in {"1", "true", "yes", "on"},
                "blocks_reschedule": bool(blocks_reschedule) if not isinstance(blocks_reschedule, str) else blocks_reschedule.strip().lower() in {"1", "true", "yes", "on"},
            })
        periods.sort(key=lambda item: (item["start_date"], item["end_date"]))
        for previous, current in zip(periods, periods[1:]):
            if current["start_date"] <= previous["end_date"]:
                raise WebInterfaceError("Closed booking periods cannot overlap.")
        return periods

    @staticmethod
    def _closed_period_for_day(
        day: date, periods: list[Dict[str, Any]], *, reschedule: bool = False,
    ) -> Optional[Dict[str, Any]]:
        iso_day = day.isoformat()
        for period in periods or []:
            if period.get("start_date", "") <= iso_day <= period.get("end_date", ""):
                if reschedule and not period.get("blocks_reschedule", True):
                    return None
                if not reschedule and not period.get("blocks_new_booking", True):
                    return None
                return period
        return None

    @staticmethod
    def _closure_payload(period: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not period:
            return None
        payload = dict(period)
        try:
            payload["reopens_on"] = (date.fromisoformat(str(period.get("end_date"))) + timedelta(days=1)).isoformat()
        except (TypeError, ValueError):
            payload["reopens_on"] = ""
        return payload

    def get_booking_availability(self) -> Dict[str, Any]:
        """Return the effective operator availability, with environment defaults for first use."""
        stored = self.database.get_booking_availability()
        if stored:
            try:
                weekdays = json.loads(stored["weekdays_json"])
                slot_times = json.loads(stored["slot_times_json"])
            except (TypeError, json.JSONDecodeError):
                weekdays, slot_times = [], []
            if weekdays and slot_times:
                try:
                    closed_periods = self._normalize_closed_periods(stored.get("closed_periods_json") or "[]")
                except WebInterfaceError:
                    closed_periods = []
                return {"timezone": stored["timezone"], "weekdays": weekdays, "slot_times": slot_times,
                        "days_ahead": stored["days_ahead"], "min_notice_hours": stored["min_notice_hours"],
                        "conflict_buffer_minutes": int(stored.get("conflict_buffer_minutes") or BOOKING_DEFAULT_BUFFER_MINUTES),
                        "blackouts": json.loads(stored.get("blackouts_json") or "[]"),
                        "closed_periods": closed_periods,
                        "source": "saved", "updated_at": stored["updated_at"], "updated_by": stored["updated_by"]}
        reverse = {value: key for key, value in BOOKING_WEEKDAY_CODE_TO_INT.items()}
        return {"timezone": self._booking_timezone_name(), "weekdays": [reverse[value] for value in self._booking_slot_weekdays()],
                "slot_times": list(self._booking_slot_times()), "days_ahead": self._booking_days_ahead(),
                "min_notice_hours": self._booking_min_notice_hours(), "conflict_buffer_minutes": self._booking_buffer_minutes(),
                "blackouts": [], "closed_periods": [], "source": "environment", "updated_at": None, "updated_by": None}

    def get_availability_calendar_snapshot(self, *, year: int, month: int) -> Dict[str, Any]:
        """Read-only calendar view for operators; never reconciles or changes interviews."""
        if not 1 <= month <= 12:
            raise WebInterfaceError("Month is invalid.")
        start = datetime(year, month, 1, tzinfo=timezone.utc)
        end = datetime(year + (month == 12), 1 if month == 12 else month + 1, 1, tzinfo=timezone.utc)
        events: list[Dict[str, Any]] = []
        client = self._build_google_calendar_client()
        if client is None:
            status = {"connected": False, "message": "Google Calendar is not configured."}
        else:
            try:
                for item in client.list_calendar_snapshot(start=start, end=end):
                    event_start = item.get("start") or {}
                    event_end = item.get("end") or {}
                    events.append({"source": "google", "title": _normalize_text(item.get("summary")) or "Busy",
                        "all_day": bool(event_start.get("date")), "start": event_start.get("date") or event_start.get("dateTime"),
                        "end": event_end.get("date") or event_end.get("dateTime")})
                status = {"connected": True, "message": "Live Google Calendar read."}
            except GOOGLE_CALENDAR_CLIENT_ERRORS:
                status = {
                    "connected": False,
                    "message": "Google Calendar is temporarily unavailable. Saved availability is still shown.",
                }
        for item in self.database.list_interviews():
            scheduled = self._parse_datetime(item.get("scheduled_for"))
            if scheduled and start <= scheduled.astimezone(timezone.utc) < end and _normalize_text(item.get("status")).lower() != "cancelled":
                events.append({"source": "app", "title": _normalize_text(item.get("guest_name")) or "Interview", "all_day": False, "start": scheduled.isoformat(), "end": None})
        return {"events": events, "status": status, "read_only": True, "generated_at": datetime.now(timezone.utc).isoformat()}

    def save_booking_availability(self, payload: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        timezone_name = self._resolve_booking_timezone_name(payload.get("timezone"))
        weekdays = [str(day).strip().upper() for day in payload.get("weekdays", [])]
        slot_times = [str(item).strip() for item in payload.get("slot_times", [])]
        blackouts = sorted({str(item).strip() for item in payload.get("blackouts", [])})
        if not timezone_name or not weekdays or not slot_times:
            raise WebInterfaceError("Choose a timezone, at least one day, and at least one time.")
        if any(day not in BOOKING_WEEKDAY_CODE_TO_INT for day in weekdays) or len(set(weekdays)) != len(weekdays):
            raise WebInterfaceError("Booking days are invalid.")
        if any(not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item) for item in slot_times) or len(set(slot_times)) != len(slot_times):
            raise WebInterfaceError("Booking times must be unique 24-hour times.")
        try:
            days_ahead, min_notice = int(payload.get("days_ahead")), int(payload.get("min_notice_hours"))
            conflict_buffer = int(payload.get("conflict_buffer_minutes", BOOKING_DEFAULT_BUFFER_MINUTES))
        except (TypeError, ValueError) as exc:
            raise WebInterfaceError("Booking window, notice, and conflict buffer must be whole numbers.") from exc
        if not 7 <= days_ahead <= 180 or not 2 <= min_notice <= 168:
            raise WebInterfaceError("Booking window must be 7–180 days and notice 2–168 hours.")
        if not 0 <= conflict_buffer <= 120:
            raise WebInterfaceError("Calendar conflict buffer must be between 0 and 120 minutes.")
        for item in blackouts:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", item):
                raise WebInterfaceError("Blackout dates must use YYYY-MM-DD.")
            try:
                date.fromisoformat(item)
            except ValueError as exc:
                raise WebInterfaceError("Blackout dates must be real calendar dates.") from exc
        if "closed_periods" in payload:
            closed_periods = self._normalize_closed_periods(payload.get("closed_periods"))
        else:
            closed_periods = self.get_booking_availability().get("closed_periods", [])
        saved = self.database.save_booking_availability({"timezone": timezone_name, "weekdays": weekdays,
            "slot_times": sorted(slot_times), "days_ahead": days_ahead, "min_notice_hours": min_notice,
            "conflict_buffer_minutes": conflict_buffer, "blackouts": blackouts,
            "closed_periods": closed_periods}, actor=actor)
        return self.get_booking_availability() | {"updated_at": saved["updated_at"], "updated_by": saved["updated_by"]}

    def _find_future_interview_for_guest(self, guest: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Return the next still-active interview for a guest, if one exists."""
        guest_id = str(guest.get("id") or "").strip()
        guest_email = _normalize_text(guest.get("email")).casefold()
        reference = datetime.now(timezone.utc)
        for interview in self.database.list_interviews():
            scheduled_for = self._normalize_booking_datetime(interview.get("scheduled_for"))
            if not scheduled_for or scheduled_for < reference:
                continue
            status = _normalize_text(interview.get("status")).lower()
            confirmation_status = _normalize_text(interview.get("confirmation_status")).lower()
            if status == "cancelled" or confirmation_status == "declined":
                continue
            if guest_id and str(interview.get("guest_id") or "").strip() == guest_id:
                return interview
            if guest_email and _normalize_text(interview.get("guest_email")).casefold() == guest_email:
                return interview
        return None

    def _ensure_interview_reschedule_token(self, interview_id: int) -> str:
        """Ensure an interview has a stable reschedule token."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")
        existing_token = _normalize_text(interview.get("reschedule_token"))
        if existing_token:
            return existing_token

        reschedule_token = secrets.token_urlsafe(24)
        self.database.update_interview(
            interview_id,
            {
                "reschedule_token": reschedule_token,
                "reschedule_token_created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            },
        )
        return reschedule_token

    def _reschedule_link_for_interview(self, interview_id: int) -> str:
        """Build the public reschedule link for an interview."""
        reschedule_token = self._ensure_interview_reschedule_token(interview_id)
        separator = "&" if "?" in self._booking_base_url() else "?"
        return f"{self._booking_base_url()}{separator}token={reschedule_token}"

    def _repair_existing_public_booking(
        self,
        guest: Dict[str, Any],
        interview: Dict[str, Any],
        *,
        scheduled_for: str,
        timezone_label: str,
        browser_timezone_label: str,
        guest_note: str,
    ) -> Optional[Dict[str, Any]]:
        """Repair a stale local booking by attaching the missing calendar event when possible."""
        if _normalize_text(interview.get("calendar_event_id")):
            return None
        existing_start = self._normalize_booking_datetime(interview.get("scheduled_for"))
        requested_start = self._normalize_booking_datetime(scheduled_for)
        if not existing_start or not requested_start or existing_start != requested_start:
            return None

        updated_interview = self.update_interview(
            int(interview["id"]),
            {
                "guest_email": _normalize_text(guest.get("email")) or _normalize_text(interview.get("guest_email")),
                "guest_timezone": (
                    self._resolve_booking_timezone_name(browser_timezone_label)
                    if browser_timezone_label else timezone_label
                ),
                "join_url": _normalize_text(interview.get("join_url")) or self._booking_join_url(),
                "status": "scheduled",
                "confirmation_status": "confirmed",
                "reminder_status": _normalize_text(interview.get("reminder_status")) or "not_scheduled",
                "notes": "\n".join(
                    part
                    for part in [
                        _normalize_text(interview.get("notes")),
                        "Calendar invite repaired through the Mirror Talk guest booking flow.",
                        f"Guest browser timezone: {browser_timezone_label}" if browser_timezone_label else "",
                        guest_note,
                    ]
                    if part
                ),
            },
        )

        client = self._build_google_calendar_client()
        if client is not None:
            try:
                created_event = client.create_event_from_interview(updated_interview)
            except GOOGLE_CALENDAR_CLIENT_ERRORS as exc:
                raise WebInterfaceError(str(exc)) from exc
            self.database.update_interview(
                updated_interview["id"],
                {
                    "calendar_event_id": created_event.get("id"),
                    "calendar_source": "google_calendar",
                    "event_updated_at": created_event.get("updated"),
                    "last_synced_at": datetime.now().astimezone().isoformat(),
                },
            )
            updated_interview = self.database.get_interview_by_id(updated_interview["id"]) or updated_interview

        updated_interview["booking_confirmation"] = self._send_booking_confirmation_email(guest, updated_interview)
        return updated_interview

    def _booking_timezone(self) -> ZoneInfo:
        """Return the configured booking timezone object."""
        try:
            return ZoneInfo(self._booking_timezone_name())
        except ZoneInfoNotFoundError as exc:
            raise WebInterfaceError("Booking timezone is invalid on the server.") from exc

    def _booking_busy_windows(self, *, reference: datetime, days_ahead: int, exclude_interview_id: Optional[int] = None) -> list[tuple[datetime, datetime]]:
        """Return busy windows from Google Calendar and existing interviews."""
        busy: list[tuple[datetime, datetime]] = []
        client = self._build_google_calendar_client()
        duration = timedelta(minutes=self._booking_duration_minutes())
        if client is not None:
            try:
                events = client.list_busy_events(days_ahead=days_ahead, reference=reference)
            except GOOGLE_CALENDAR_CLIENT_ERRORS:
                logger.warning("Google Calendar busy lookup failed; falling back to locally booked interviews only.")
                events = []
            for event in events:
                event_start = event.get("start") or {}
                event_end = event.get("end") or {}
                start = self._parse_datetime(event_start.get("dateTime"))
                end = self._parse_datetime(event_end.get("dateTime"))
                if not start and event_start.get("date"):
                    try:
                        calendar_timezone = self._booking_timezone()
                        start_date = date.fromisoformat(str(event_start["date"]))
                        end_date = date.fromisoformat(str(event_end.get("date") or event_start["date"]))
                        start = datetime.combine(start_date, datetime.min.time(), tzinfo=calendar_timezone).astimezone(timezone.utc)
                        end = datetime.combine(end_date, datetime.min.time(), tzinfo=calendar_timezone).astimezone(timezone.utc)
                        if end <= start:
                            end = start + timedelta(days=1)
                    except (TypeError, ValueError):
                        start = end = None
                if start and end and end > start:
                    busy.append((start, end))

        for interview in self.database.list_interviews():
            if exclude_interview_id and int(interview.get("id") or 0) == int(exclude_interview_id):
                continue
            status = _normalize_text(interview.get("status")).lower()
            if status == "cancelled":
                continue
            start = self._parse_datetime(interview.get("scheduled_for"))
            if not start:
                continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            else:
                start = start.astimezone(timezone.utc)
            end = start + duration
            busy.append((start, end))
        return busy

    @staticmethod
    def _slot_overlaps_busy(
        slot_start: datetime,
        slot_end: datetime,
        busy_windows: list[tuple[datetime, datetime]],
        *,
        buffer_minutes: int = BOOKING_DEFAULT_BUFFER_MINUTES,
    ) -> bool:
        """Return True when a slot overlaps any busy window."""
        slot_start = slot_start - timedelta(minutes=max(0, buffer_minutes))
        slot_end = slot_end + timedelta(minutes=max(0, buffer_minutes))
        for busy_start, busy_end in busy_windows:
            if slot_start < busy_end and slot_end > busy_start:
                return True
        return False

    def get_public_booking_context(self, booking_token: str) -> Dict[str, Any]:
        """Return guest-facing booking context from a secure token."""
        target = self._public_booking_target(booking_token)
        guest = target["guest"]
        existing_interview = target["reschedule_interview"] or self._find_future_interview_for_guest(guest)
        booking_settings = self._guest_booking_settings(guest)
        proposal = target.get("reschedule_proposal")
        availability_settings = self.get_booking_availability()
        closure = self._closed_period_for_day(
            datetime.now(timezone.utc).astimezone(booking_settings["timezone_obj"]).date(),
            availability_settings.get("closed_periods", []),
            reschedule=bool(target["reschedule_mode"]),
        )
        return {
            "guest_name": _normalize_text(guest.get("full_name") or guest.get("name")) or "Guest",
            "guest_email": _normalize_text(guest.get("email")),
            "booking_timezone": _normalize_text((proposal or {}).get("timezone")) or booking_settings["timezone"],
            "booking_override_active": booking_settings["has_override"],
            "reschedule_mode": bool(target["reschedule_mode"]),
            "booking_closed": self._closure_payload(closure),
            "existing_booking": self._serialize_public_booking_interview(existing_interview) if existing_interview else None,
            "reschedule_proposal": self._serialize_public_reschedule_proposal(proposal),
        }

    def list_public_booking_slots(self, booking_token: str, *, limit: Optional[int] = None) -> Dict[str, Any]:
        """Return available booking slots for a guest-facing booking link."""
        target = self._public_booking_target(booking_token)
        guest = target["guest"]
        existing_interview = target["reschedule_interview"] or self._find_future_interview_for_guest(guest)
        booking_settings = self._guest_booking_settings(guest)
        timezone_obj = booking_settings["timezone_obj"]
        reference = datetime.now(timezone.utc)
        min_notice = reference + timedelta(hours=booking_settings["min_notice_hours"])
        duration = timedelta(minutes=self._booking_duration_minutes())
        busy_windows = self._booking_busy_windows(
            reference=reference,
            days_ahead=booking_settings["days_ahead"],
            exclude_interview_id=(existing_interview.get("id") if target["reschedule_mode"] and existing_interview else None),
        )
        weekdays = set(booking_settings["weekdays"])
        slot_times = booking_settings["slot_times"]
        proposal = target.get("reschedule_proposal")
        availability_settings = self.get_booking_availability()
        buffer_minutes = int(availability_settings.get("conflict_buffer_minutes", self._booking_buffer_minutes()))
        blackouts = set(availability_settings.get("blackouts", []))
        closed_periods = availability_settings.get("closed_periods", [])
        reschedule_mode = bool(target["reschedule_mode"])
        closure_today = self._closed_period_for_day(
            datetime.now(timezone.utc).astimezone(timezone_obj).date(),
            closed_periods,
            reschedule=reschedule_mode,
        )

        slots: list[Dict[str, Any]] = []
        conflicts: list[Dict[str, Any]] = []
        # Booking window length is measured from today's date in the booking
        # timezone, not from the notice cutoff (which can cross midnight and
        # otherwise extend availability one extra day past closures/policies).
        current_local = reference.astimezone(timezone_obj)
        for day_offset in range(booking_settings["days_ahead"] + 1):
            candidate_day = (current_local + timedelta(days=day_offset)).date()
            if candidate_day.isoformat() in blackouts:
                continue
            if self._closed_period_for_day(candidate_day, closed_periods, reschedule=reschedule_mode):
                continue
            weekday = datetime(candidate_day.year, candidate_day.month, candidate_day.day).weekday()
            if weekday not in weekdays:
                continue
            for slot_time in slot_times:
                try:
                    hour_text, minute_text = slot_time.split(":", 1)
                    slot_start = datetime(
                        candidate_day.year,
                        candidate_day.month,
                        candidate_day.day,
                        int(hour_text),
                        int(minute_text),
                        tzinfo=timezone_obj,
                    )
                except ValueError:
                    continue
                if slot_start.astimezone(timezone.utc) < min_notice:
                    continue
                slot_end = slot_start + duration
                if self._slot_overlaps_busy(
                    slot_start.astimezone(timezone.utc),
                    slot_end.astimezone(timezone.utc),
                    busy_windows,
                    buffer_minutes=buffer_minutes,
                ):
                    conflicts.append({
                        "start": slot_start.astimezone(timezone.utc).isoformat(),
                        "end": slot_end.astimezone(timezone.utc).isoformat(),
                        "timezone": booking_settings["timezone"],
                        "available": False,
                        "reason": f"Calendar conflict within the {buffer_minutes}-minute buffer.",
                    })
                    continue
                slots.append(
                    {
                        "start": slot_start.astimezone(timezone.utc).isoformat(),
                        "end": slot_end.astimezone(timezone.utc).isoformat(),
                        "timezone": booking_settings["timezone"],
                    }
                )
                if limit is not None and len(slots) >= limit:
                    break
                if limit is not None and len(slots) >= limit:
                    break

        # Explicitly offered times are operator-approved exceptions to the regular
        # weekday/time pattern, but remain unavailable when they are past or busy.
        offered_availability: Dict[str, bool] = {}
        existing_starts = {item["start"] for item in slots}
        for option in (proposal or {}).get("options") or []:
            proposed_start = self._parse_datetime(option)
            if not proposed_start:
                offered_availability[str(option)] = False
                continue
            if proposed_start.tzinfo is None:
                proposed_start = proposed_start.replace(tzinfo=timezone.utc)
            proposed_start = proposed_start.astimezone(timezone.utc)
            normalized_start = proposed_start.isoformat()
            local_proposed_day = proposed_start.astimezone(timezone_obj).date()
            is_available = (
                proposed_start >= min_notice
                and local_proposed_day.isoformat() not in blackouts
                and self._closed_period_for_day(local_proposed_day, closed_periods, reschedule=reschedule_mode) is None
                and not self._slot_overlaps_busy(
                    proposed_start,
                    proposed_start + duration,
                    busy_windows,
                    buffer_minutes=buffer_minutes,
                )
            )
            offered_availability[str(option)] = is_available
            if is_available and normalized_start not in existing_starts:
                slots.append({
                    "start": normalized_start,
                    "end": (proposed_start + duration).isoformat(),
                    "timezone": _normalize_text((proposal or {}).get("timezone")) or booking_settings["timezone"],
                    "proposed": True,
                })
                existing_starts.add(normalized_start)

        slots.sort(key=lambda item: self._parse_datetime(item.get("start")) or datetime.max.replace(tzinfo=timezone.utc))
        serialized_proposal = self._serialize_public_reschedule_proposal(proposal)
        if serialized_proposal:
            serialized_proposal["options"] = [
                {"start": option, "available": bool(offered_availability.get(str(option)))}
                for option in serialized_proposal["options"]
            ]

        return {
            "guest_name": _normalize_text(guest.get("full_name") or guest.get("name")) or "Guest",
            "booking_timezone": _normalize_text((proposal or {}).get("timezone")) or booking_settings["timezone"],
            "booking_override_active": booking_settings["has_override"],
            "reschedule_mode": reschedule_mode,
            "booking_closed": self._closure_payload(closure_today),
            "existing_booking": self._serialize_public_booking_interview(existing_interview) if existing_interview else None,
            "booking_window": {
                "months_ahead": booking_settings["months_ahead"],
                "days_ahead": booking_settings["days_ahead"],
            },
            "conflict_buffer_minutes": buffer_minutes,
            "slots": slots,
            "conflicts": conflicts,
            "reschedule_proposal": serialized_proposal,
        }

    def create_public_booking(self, booking_token: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Create an interview from a public booking token and selected slot."""
        target = self._public_booking_target(booking_token)
        guest = target["guest"]
        reschedule_interview = target["reschedule_interview"]
        scheduled_for = _normalize_text(payload.get("scheduled_for"))
        booking_settings = self._guest_booking_settings(guest)
        conflict_buffer_minutes = int(
            self.get_booking_availability().get("conflict_buffer_minutes", self._booking_buffer_minutes())
        )
        timezone_label = booking_settings["timezone"]
        browser_timezone_label = _normalize_text(payload.get("timezone"))
        guest_timezone = self._resolve_booking_timezone_name(browser_timezone_label) if browser_timezone_label else timezone_label
        guest_note = _normalize_text(payload.get("note"))
        if not scheduled_for:
            raise WebInterfaceError("Please choose one of the available interview slots.")

        existing_interview = reschedule_interview or self._find_future_interview_for_guest(guest)
        if existing_interview:
            if target["reschedule_mode"] and int(existing_interview["id"]) == int(reschedule_interview["id"]):
                available = self.list_public_booking_slots(booking_token)
                available_starts = {item["start"] for item in available.get("slots", [])}
                normalized_scheduled_for = scheduled_for.replace("Z", "+00:00")
                if normalized_scheduled_for not in available_starts:
                    raise WebInterfaceError("That slot is no longer available. Please choose another time.")

                update_payload = {
                    "scheduled_for": normalized_scheduled_for,
                    "timezone": timezone_label,
                    "guest_timezone": guest_timezone,
                    "join_url": _normalize_text(existing_interview.get("join_url")) or self._booking_join_url(),
                    "status": "scheduled",
                    "confirmation_status": "confirmed",
                    "reschedule_token": None,
                    "reschedule_token_created_at": None,
                    "enforce_conflict_check": True,
                    "conflict_duration_minutes": self._booking_duration_minutes(),
                    "conflict_buffer_minutes": conflict_buffer_minutes,
                    "notes": "\n".join(
                        part
                        for part in [
                            _normalize_text(existing_interview.get("notes")),
                            "Rescheduled through the Mirror Talk guest booking flow.",
                            f"Guest browser timezone: {browser_timezone_label}" if browser_timezone_label else "",
                            guest_note,
                        ]
                        if part
                    ),
                }

                client = self._build_google_calendar_client()
                if client is not None:
                    calendar_candidate = dict(existing_interview)
                    calendar_candidate.update(update_payload)
                    try:
                        if _normalize_text(calendar_candidate.get("calendar_event_id")):
                            event_payload = client.update_event_from_interview(calendar_candidate)
                        else:
                            event_payload = client.create_event_from_interview(calendar_candidate)
                    except GOOGLE_CALENDAR_CLIENT_ERRORS as exc:
                        raise WebInterfaceError(str(exc)) from exc
                    update_payload.update({
                        "calendar_event_id": event_payload.get("id") or existing_interview.get("calendar_event_id"),
                        "calendar_source": "google_calendar",
                        "event_updated_at": event_payload.get("updated"),
                        "last_synced_at": datetime.now().astimezone().isoformat(),
                    })

                updated = self.update_interview(int(existing_interview["id"]), update_payload)

                updated["booking_confirmation"] = self._send_booking_confirmation_email(guest, updated)
                proposal = target.get("reschedule_proposal")
                if proposal:
                    self.database.mark_interview_reschedule_proposal_accepted(int(proposal["id"]))
                return self._serialize_public_booking_interview(updated)

            repaired = self._repair_existing_public_booking(
                guest,
                existing_interview,
                scheduled_for=scheduled_for,
                timezone_label=timezone_label,
                browser_timezone_label=browser_timezone_label,
                guest_note=guest_note,
            )
            if repaired:
                return self._serialize_public_booking_interview(repaired)
            raise WebInterfaceError("A future interview is already booked for this guest.")

        available = self.list_public_booking_slots(booking_token)
        available_starts = {item["start"] for item in available.get("slots", [])}
        normalized_scheduled_for = scheduled_for.replace("Z", "+00:00")
        if normalized_scheduled_for not in available_starts:
            raise WebInterfaceError("That slot is no longer available. Please choose another time.")

        interview = self.create_interview(
            {
                "guest_id": guest.get("id"),
                "guest_name": _normalize_text(guest.get("full_name") or guest.get("name")),
                "guest_email": _normalize_text(guest.get("email")),
                "title": f"Soulful Conversation with {_normalize_text(guest.get('full_name') or guest.get('name') or 'Guest')}",
                "scheduled_for": normalized_scheduled_for,
                "timezone": timezone_label,
                "guest_timezone": guest_timezone,
                "join_url": self._booking_join_url(),
                "status": "scheduled",
                "confirmation_status": "confirmed",
                "reminder_status": "not_scheduled",
                "enforce_conflict_check": True,
                "conflict_duration_minutes": self._booking_duration_minutes(),
                "conflict_buffer_minutes": conflict_buffer_minutes,
                "notes": "\n".join(
                    part for part in [
                        "Booked through the Mirror Talk guest booking flow.",
                        f"Guest browser timezone: {browser_timezone_label}" if browser_timezone_label else "",
                        guest_note,
                    ] if part
                ),
                "actor": "guest",
                "source": "public_booking",
                "reason": "Guest confirmed an available interview slot.",
            }
        )

        client = self._build_google_calendar_client()
        if client is not None:
            try:
                created_event = client.create_event_from_interview(interview)
            except GOOGLE_CALENDAR_CLIENT_ERRORS as exc:
                self.database.delete_interview(
                    interview["id"],
                    actor="system",
                    source="public_booking",
                    reason="Google Calendar rejected the booking before external confirmation.",
                )
                self._invalidate_payload_cache("operations", "planning", "planning_ai_copilot")
                raise WebInterfaceError(str(exc)) from exc
            self.database.update_interview(
                interview["id"],
                {
                    "calendar_event_id": created_event.get("id"),
                    "calendar_source": "google_calendar",
                    "event_updated_at": created_event.get("updated"),
                    "last_synced_at": datetime.now().astimezone().isoformat(),
                },
            )
            interview = self.database.get_interview_by_id(interview["id"]) or interview

        interview["booking_confirmation"] = self._send_booking_confirmation_email(guest, interview)
        return self._serialize_public_booking_interview(interview)

    def create_episode(self, payload: Dict[str, Any], *, renumber_sequence: bool = True) -> Dict[str, Any]:
        """Create or update an episode record."""
        normalized_release_date = _normalize_text(payload.get("release_date"))
        normalized_release_status = _normalize_episode_release_status(
            normalized_release_date,
            _normalize_text(payload.get("release_status")),
        )
        normalized_production_status = _normalize_text(payload.get("production_status")) or "idea"
        normalized_promotion_status = _normalize_text(payload.get("promotion_status")) or "unknown"
        editorial_disposition = _normalize_text(payload.get("editorial_disposition")) or "active"
        if editorial_disposition not in {"active", "hold", "archive", "retire"}:
            raise WebInterfaceError("Editorial disposition must be active, hold, archive, or retire.")
        content_class = _normalize_text(payload.get("content_class")).lower().replace(" ", "_") or "unclassified"
        format_type = _normalize_text(payload.get("format_type")).lower().replace(" ", "_")
        if content_class == "host_reflection":
            content_class = "flagship"
            format_type = "host_reflection"
        allowed_content_classes = {
            "unclassified", "flagship", "spotify_clip", "youtube_short_or_reel",
            "wordpress_article", "substack_companion", "archive_resurface",
        }
        if content_class not in allowed_content_classes:
            raise WebInterfaceError("Content class is not recognized by production governance.")
        allowed_format_types = {"", "guest_conversation", "host_reflection"}
        if format_type not in allowed_format_types:
            raise WebInterfaceError("Episode format must be guest conversation or host reflection.")
        if content_class == "flagship" and not format_type:
            raise WebInterfaceError("Flagship episodes require a guest-conversation or host-reflection format.")
        primary_pillar = _normalize_text(payload.get("primary_pillar")).upper()
        secondary_pillar = _normalize_text(payload.get("secondary_pillar")).upper()
        allowed_pillars = {"", "HEAL", "BECOME", "LOVE", "PURPOSE", "LEAD"}
        if primary_pillar not in allowed_pillars or secondary_pillar not in allowed_pillars:
            raise WebInterfaceError("Editorial pillar must be Heal, Become, Love, Purpose, or Lead.")
        if primary_pillar and primary_pillar == secondary_pillar:
            raise WebInterfaceError("Secondary pillar must differ from the primary pillar.")
        parsed_priority_score = _parse_priority_score(payload.get("priority_score"))
        if parsed_priority_score <= 0:
            parsed_priority_score = self._suggest_episode_priority_score(
                {
                    "release_status": normalized_release_status,
                    "production_status": normalized_production_status,
                    "promotion_status": normalized_promotion_status,
                }
            )
        parsed_priority_score = _clamp_priority_score(parsed_priority_score)
        if normalized_release_status == "scheduled" and bool(payload.get("enforce_readiness")):
            missing = []
            schedule_override_reason = _normalize_text(payload.get("schedule_override_reason"))
            if not normalized_release_date:
                missing.append("release date")
            if not _normalize_text(payload.get("guest_name")):
                missing.append("guest name")
            if not _normalize_text(payload.get("episode_title")):
                missing.append("episode title")
            if normalized_production_status not in {"ready", "released"} and not schedule_override_reason:
                missing.append("production ready or an override reason")
            if normalized_promotion_status != "ready" and not schedule_override_reason:
                missing.append("promotion ready or an override reason")
            if missing:
                raise WebInterfaceError(f"Cannot schedule until ready: {', '.join(missing)}.")
        requested_legacy_episode_number = _normalize_text(payload.get("legacy_episode_number"))
        if requested_legacy_episode_number:
            legacy_episode_number = requested_legacy_episode_number
        elif (
            normalized_release_status == "scheduled"
            and (self._parse_datetime_static(normalized_release_date) or datetime.min) > datetime.now()
        ):
            # Save the row first, then sequence all future scheduled rows together.
            # This avoids upsert collisions with later planned episodes that already
            # have the would-be next number.
            legacy_episode_number = ""
        else:
            legacy_episode_number = self._next_legacy_episode_number(payload.get("id"), normalized_release_date)
        episode_data = {
            "id": payload.get("id"),
            "row_version": payload.get("row_version"),
            "actor": _normalize_text(payload.get("actor")) or "operator",
            "source": _normalize_text(payload.get("source")) or "planning",
            "reason": _normalize_text(payload.get("schedule_override_reason")) or _normalize_text(payload.get("reason")),
            "correlation_id": _normalize_text(payload.get("correlation_id")),
            "guest_id": int(payload["guest_id"]) if str(payload.get("guest_id") or "").isdigit() else None,
            "interview_id": int(payload["interview_id"]) if str(payload.get("interview_id") or "").isdigit() else None,
            "guest_name": _normalize_text(payload.get("guest_name")),
            "guest_email": _normalize_text(payload.get("guest_email")),
            "website": _normalize_text(payload.get("website")),
            "episode_title": _normalize_text(payload.get("episode_title")),
            "working_title": _normalize_text(payload.get("working_title"))
            or _normalize_text(payload.get("episode_title")),
            "published_title": _normalize_text(payload.get("published_title")),
            "topic": _normalize_text(payload.get("topic")),
            "category": _normalize_text(payload.get("category")),
            "interview_date": _normalize_text(payload.get("interview_date")),
            "recording_date": _normalize_text(payload.get("recording_date")),
            "release_date": normalized_release_date,
            "release_status": normalized_release_status,
            "production_status": normalized_production_status,
            "promotion_status": normalized_promotion_status,
            "priority_score": parsed_priority_score,
            "recommendation_reason": _normalize_text(payload.get("recommendation_reason")),
            "legacy_episode_number": legacy_episode_number,
            "riverside_status": _normalize_text(payload.get("riverside_status")),
            "source_file_name": _normalize_text(payload.get("source_file_name")),
            "source_type": _normalize_text(payload.get("source_type")),
            "show_notes_url": _normalize_text(payload.get("show_notes_url")),
            "release_files_url": _normalize_text(payload.get("release_files_url")),
            "transcript_text": _normalize_text(payload.get("transcript_text")),
            "transcript_source_id": _normalize_text(payload.get("transcript_source_id")),
            "transcript_synced_at": _normalize_text(payload.get("transcript_synced_at")),
            "transcript_match_method": _normalize_text(payload.get("transcript_match_method")),
            "transcript_match_score": int(payload.get("transcript_match_score") or 0),
            "outreach_plan": _normalize_outreach_plan(payload.get("outreach_plan")),
            "ai_monthly_angle_state": _normalize_text(payload.get("ai_monthly_angle_state")),
            "ai_monthly_angle_theme": _normalize_text(payload.get("ai_monthly_angle_theme")),
            "notes": _normalize_text(payload.get("notes")),
            "content_class": content_class,
            "format_type": format_type,
            "primary_pillar": primary_pillar,
            "secondary_pillar": secondary_pillar,
            "governance_version": _normalize_text(payload.get("governance_version")),
            "governance_exception_reason": _normalize_text(payload.get("governance_exception_reason")),
            "owner": _normalize_text(payload.get("owner")),
            "editorial_disposition": editorial_disposition,
        }

        if not episode_data["guest_name"]:
            raise WebInterfaceError("Episode guest name is required.")
        if not episode_data["episode_title"]:
            raise WebInterfaceError("Episode title is required.")
        if episode_data["guest_id"]:
            linked_guest = self.database.get_guest_by_id(int(episode_data["guest_id"]))
            linked_name = _normalize_text((linked_guest or {}).get("full_name") or (linked_guest or {}).get("name"))
            if not linked_guest:
                raise WebInterfaceError("The selected guest no longer exists.")
            if linked_name and linked_name.casefold() != episode_data["guest_name"].casefold():
                raise WebInterfaceError(
                    f'Episode guest name must match the linked guest "{linked_name}".'
                )
        if episode_data["interview_id"]:
            linked_interview = self.database.get_interview_by_id(int(episode_data["interview_id"]))
            interview_guest = _normalize_text((linked_interview or {}).get("guest_name"))
            if not linked_interview:
                raise WebInterfaceError("The selected interview no longer exists.")
            normalized_interview_guest = self._extract_guest_name_from_interview_title(
                (linked_interview or {}).get("title"), interview_guest
            )
            if (
                normalized_interview_guest
                and normalized_interview_guest.casefold() != episode_data["guest_name"].casefold()
            ):
                raise WebInterfaceError(
                    "Episode guest name must match the normalized linked interview guest "
                    f'"{normalized_interview_guest}".'
                )

        try:
            episode_id, _ = self.database.upsert_episode(episode_data)
        except RuntimeError as exc:
            if "Episode was changed by another request" in str(exc):
                current = self.database.get_episode_by_id(int(episode_data["id"])) or {}
                raise EpisodeConflictError(
                    "A newer version of this episode was saved while you were editing.",
                    current,
                ) from exc
            raise WebInterfaceError(f"Episode could not be saved: {exc}") from exc
        except (sqlite3.IntegrityError, ValueError) as exc:
            raise WebInterfaceError(f"Episode could not be saved: {exc}") from exc
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode could not be saved.")
        if renumber_sequence:
            sequence_error: Optional[Exception] = None
            for attempt in range(2):
                try:
                    self._renumber_future_scheduled_episodes()
                    sequence_error = None
                    break
                except RuntimeError as exc:
                    sequence_error = exc
                    if attempt == 0:
                        continue
                except (sqlite3.Error, ValueError) as exc:
                    sequence_error = exc
                    break
            episode = self.database.get_episode_by_id(episode_id) or episode
            if sequence_error is not None:
                episode = dict(episode)
                episode["sequence_maintenance_status"] = "pending"
                try:
                    self.database.append_audit_event(
                        entity_type="episode",
                        entity_id=episode_id,
                        event_type="sequence_maintenance_deferred",
                        actor="system",
                        source="planning_sequence",
                        reason="Automatic sequence maintenance will be retried after a database consistency check.",
                        after={"sequence_maintenance_status": "pending"},
                    )
                except sqlite3.Error:
                    pass
        self._invalidate_payload_cache("operations", "planning", "planning_ai_copilot")
        decision = payload.get("recommendation_decision")
        if normalized_release_status == "scheduled" and isinstance(decision, dict):
            recommendation = decision.get("recommendation") if isinstance(decision.get("recommendation"), dict) else {}
            request_key = _normalize_text(decision.get("idempotency_key")) or str(uuid4())
            snapshot = {**recommendation, **episode, "id": episode_id}
            try:
                observed = self.recommendation_learning.observe(
                    [snapshot], actor="operator", correlation_id=request_key
                )
                self.recommendation_learning.record_outcome(
                    episode_id,
                    outcome_type="accepted",
                    value=None,
                    metadata={"recommended_release_date": recommendation.get("recommended_release_date")},
                    actor="operator",
                    source="scheduling_intelligence",
                    occurred_at="",
                    idempotency_key=f"recommendation-accepted:{request_key}",
                )
                episode = dict(episode)
                episode["learning_capture"] = {
                    "status": "recorded",
                    "policy_version": observed.get("policy_version"),
                }
            except (LearningError, ValueError) as exc:
                logger.warning("Recommendation acceptance was not linked for episode_id=%s: %s", episode_id, exc)
                episode = dict(episode)
                episode["learning_capture"] = {"status": "not_recorded"}
        return episode

    def _renumber_future_scheduled_episodes(self) -> None:
        """Keep future scheduled episode numbers sequential as release dates change."""
        episodes = [self._normalize_episode_record(episode) for episode in self.database.list_episodes()]
        reference = datetime.now(timezone.utc).replace(tzinfo=None)

        future_scheduled: list[tuple[datetime, Dict[str, Any]]] = []
        for episode in episodes:
            if _normalize_text(episode.get("release_status")).lower() != "scheduled":
                continue
            release_dt = self._parse_datetime_static(episode.get("release_date"))
            if not release_dt or release_dt < reference:
                continue
            future_scheduled.append((release_dt, episode))

        if not future_scheduled:
            return

        future_scheduled.sort(key=lambda item: (item[0], int(item[1].get("id") or 0)))
        first_future_date = future_scheduled[0][0]
        scheduled_ids = {str(episode.get("id") or "") for _release_dt, episode in future_scheduled}

        anchors: list[tuple[datetime, int, str]] = []
        for episode in episodes:
            if str(episode.get("id") or "") in scheduled_ids:
                continue
            number_text = _normalize_text(episode.get("legacy_episode_number"))
            number = self._episode_number_value(number_text)
            if number is None:
                continue
            release_dt = self._parse_datetime_static(episode.get("release_date"))
            if not release_dt or release_dt >= first_future_date:
                continue
            release_status = _normalize_text(episode.get("release_status")).lower()
            source_type = _normalize_text(episode.get("source_type")).lower()
            if release_status not in {"released", "scheduled"} and source_type != "released_archive":
                continue
            anchors.append((release_dt, number, number_text))

        if not anchors:
            return

        anchors.sort(key=lambda item: (item[0], item[1]), reverse=True)
        next_number = anchors[0][1] + 1
        number_template = anchors[0][2]
        updates: list[tuple[int, str, Optional[int]]] = []
        for _release_dt, episode in future_scheduled:
            desired = self._format_episode_number(next_number, number_template)
            next_number += 1
            if _normalize_text(episode.get("legacy_episode_number")) == desired:
                continue
            updates.append(
                (
                    int(episode["id"]),
                    desired,
                    int(episode.get("row_version") or 1),
                )
            )

        if updates:
            self.database.update_episode_sequence_numbers(updates)
            self._invalidate_payload_cache("operations", "planning", "planning_ai_copilot")

    def create_episode_from_interview(
        self,
        interview_id: int,
        *,
        complete_interview: bool = False,
    ) -> Dict[str, Any]:
        """Create or refresh a planning episode from a completed interview."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        guest_name = self._extract_guest_name_from_interview_title(
            interview.get("title"),
            interview.get("guest_name"),
        )
        if not guest_name:
            raise WebInterfaceError("This interview does not have a guest name yet.")

        linked_episode = self.database.get_episode_by_interview_id(interview_id)
        linked_guest = None
        guest_id = interview.get("guest_id")
        if guest_id:
            candidate_guest = self.database.get_guest_by_id(int(guest_id))
            candidate_name = _normalize_text(
                (candidate_guest or {}).get("full_name") or (candidate_guest or {}).get("name")
            )
            if candidate_name.casefold() == guest_name.casefold():
                linked_guest = candidate_guest
        if not linked_guest:
            linked_guest = self.database.get_guest_by_name(guest_name)

        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        scheduled_date = scheduled_for.date().isoformat() if scheduled_for else ""
        preserved_title = _normalize_text(linked_episode.get("episode_title")) if linked_episode else ""
        interview_title = _normalize_text(interview.get("title"))

        episode_payload = {
            "id": linked_episode.get("id") if linked_episode else None,
            "guest_id": (linked_guest or {}).get("id"),
            "interview_id": interview_id,
            "guest_name": guest_name,
            "guest_email": _normalize_text(interview.get("guest_email"))
            or _normalize_text((linked_episode or {}).get("guest_email"))
            or _normalize_text((linked_guest or {}).get("email")),
            "website": _normalize_text((linked_episode or {}).get("website"))
            or _normalize_text((linked_guest or {}).get("website")),
            "episode_title": preserved_title or interview_title or guest_name,
            "topic": _normalize_text((linked_episode or {}).get("topic")),
            "category": _normalize_text((linked_episode or {}).get("category")),
            "interview_date": _normalize_text((linked_episode or {}).get("interview_date")) or scheduled_date,
            "recording_date": _normalize_text((linked_episode or {}).get("recording_date")) or scheduled_date,
            "release_date": _normalize_text((linked_episode or {}).get("release_date")),
            "release_status": _normalize_text((linked_episode or {}).get("release_status")) or "unplanned",
            "production_status": _normalize_text((linked_episode or {}).get("production_status")) or "recorded",
            "promotion_status": _normalize_text((linked_episode or {}).get("promotion_status")) or "needs_assets",
            "priority_score": (linked_episode or {}).get("priority_score") or 0,
            "recommendation_reason": _normalize_text((linked_episode or {}).get("recommendation_reason")),
            "legacy_episode_number": _normalize_text((linked_episode or {}).get("legacy_episode_number")),
            "riverside_status": _normalize_text((linked_episode or {}).get("riverside_status")),
            "source_file_name": _normalize_text((linked_episode or {}).get("source_file_name")),
            "source_type": _normalize_text((linked_episode or {}).get("source_type")) or "operations_handoff",
            "show_notes_url": _normalize_text((linked_episode or {}).get("show_notes_url")),
            "release_files_url": _normalize_text((linked_episode or {}).get("release_files_url")),
            "transcript_text": _normalize_text((linked_episode or {}).get("transcript_text")),
            "outreach_plan": _normalize_outreach_plan((linked_episode or {}).get("outreach_plan")),
            "ai_monthly_angle_state": _normalize_text((linked_episode or {}).get("ai_monthly_angle_state")),
            "ai_monthly_angle_theme": _normalize_text((linked_episode or {}).get("ai_monthly_angle_theme")),
            "notes": _normalize_text((linked_episode or {}).get("notes")) or _normalize_text(interview.get("notes")),
            "content_class": _normalize_text((linked_episode or {}).get("content_class")) or "unclassified",
            "format_type": _normalize_text((linked_episode or {}).get("format_type")) or "guest_conversation",
            "primary_pillar": _normalize_text((linked_episode or {}).get("primary_pillar")),
            "secondary_pillar": _normalize_text((linked_episode or {}).get("secondary_pillar")),
            "governance_version": _normalize_text((linked_episode or {}).get("governance_version")) or POLICY_VERSION,
            "governance_exception_reason": _normalize_text((linked_episode or {}).get("governance_exception_reason")),
            "owner": _normalize_text((linked_episode or {}).get("owner")) or _normalize_text(interview.get("owner")),
            "editorial_disposition": _normalize_text((linked_episode or {}).get("editorial_disposition")) or "active",
            "row_version": (linked_episode or {}).get("row_version"),
            "actor": "operator",
            "source": "operations_handoff",
            "reason": "Interview completed and handed to episode planning" if complete_interview else "Interview handed to episode planning",
            "correlation_id": f"interview:{interview_id}:planning-handoff",
        }

        episode = self.create_episode(episode_payload)
        if not episode:
            raise WebInterfaceError("Planning episode could not be created.")
        if complete_interview and _normalize_text(interview.get("status")).lower() == "scheduled":
            self.update_interview(
                interview_id,
                {
                    "row_version": interview.get("row_version"),
                    "status": "completed",
                    "actor": "operator",
                    "source": "operations_handoff",
                    "reason": "Interview completed and handed to episode planning",
                    "correlation_id": f"interview:{interview_id}:planning-handoff",
                },
            )
        normalized_episode = self._normalize_episode_record(episode)
        normalized_episode["handoff_ready_for_planning"] = True
        return normalized_episode

    def create_episode_from_guest(self, guest_id: int) -> Dict[str, Any]:
        """Create or refresh a planning episode directly from a dashboard guest."""
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")

        guest_name = _normalize_text(guest.get("full_name") or guest.get("name"))
        if not guest_name:
            raise WebInterfaceError("This guest does not have a name yet.")

        guest_email = _normalize_text(guest.get("email"))
        guest_id_text = str(guest_id)
        normalized_guest_name = _normalize_text(guest_name).casefold()
        normalized_guest_email = guest_email.casefold()
        linked_episode = None
        for episode in self.database.list_episodes():
            episode_guest_id = _normalize_text(episode.get("guest_id"))
            episode_email = _normalize_text(episode.get("guest_email")).casefold()
            episode_name = _normalize_text(episode.get("guest_name")).casefold()
            if episode_guest_id and episode_guest_id == guest_id_text:
                linked_episode = episode
                break
            # Agency inboxes can be reused for multiple people, so email alone is
            # not strong enough to safely attach an existing planning record.
            if normalized_guest_name and normalized_guest_email and episode_name == normalized_guest_name and episode_email == normalized_guest_email:
                linked_episode = episode
                break
            if normalized_guest_name and episode_name == normalized_guest_name:
                linked_episode = episode
                break

        topic = (
            _normalize_text((linked_episode or {}).get("topic"))
            or _normalize_text(guest.get("passionate_topics"))
            or _normalize_text(guest.get("profession"))
            or _normalize_text(guest.get("background"))
        )
        handoff_note = (
            "Created from the dashboard because no operations interview record was available. "
            "Please confirm the interview date and production details before release planning."
        )
        existing_notes = _normalize_text((linked_episode or {}).get("notes"))
        focus = classify_focus(guest)

        episode_payload = {
            "id": linked_episode.get("id") if linked_episode else None,
            "guest_id": guest_id,
            "interview_id": (linked_episode or {}).get("interview_id"),
            "guest_name": _normalize_text((linked_episode or {}).get("guest_name")) or guest_name,
            "guest_email": _normalize_text((linked_episode or {}).get("guest_email")) or guest_email,
            "website": _normalize_text((linked_episode or {}).get("website")) or _normalize_text(guest.get("website")),
            "episode_title": _normalize_text((linked_episode or {}).get("episode_title")) or f"Soulful Conversation with {guest_name}",
            "topic": topic,
            "category": _normalize_text((linked_episode or {}).get("category")),
            "interview_date": _normalize_text((linked_episode or {}).get("interview_date")),
            "recording_date": _normalize_text((linked_episode or {}).get("recording_date")),
            "release_date": _normalize_text((linked_episode or {}).get("release_date")),
            "release_status": _normalize_text((linked_episode or {}).get("release_status")) or "unplanned",
            "production_status": _normalize_text((linked_episode or {}).get("production_status")) or "recorded",
            "promotion_status": _normalize_text((linked_episode or {}).get("promotion_status")) or "needs_assets",
            "priority_score": (linked_episode or {}).get("priority_score") or 0,
            "recommendation_reason": _normalize_text((linked_episode or {}).get("recommendation_reason")),
            "legacy_episode_number": _normalize_text((linked_episode or {}).get("legacy_episode_number")),
            "riverside_status": _normalize_text((linked_episode or {}).get("riverside_status")),
            "source_file_name": _normalize_text((linked_episode or {}).get("source_file_name")) or "Dashboard",
            "source_type": _normalize_text((linked_episode or {}).get("source_type")) or "dashboard_handoff",
            "show_notes_url": _normalize_text((linked_episode or {}).get("show_notes_url")),
            "release_files_url": _normalize_text((linked_episode or {}).get("release_files_url")),
            "transcript_text": _normalize_text((linked_episode or {}).get("transcript_text")),
            "outreach_plan": _normalize_outreach_plan((linked_episode or {}).get("outreach_plan")),
            "ai_monthly_angle_state": _normalize_text((linked_episode or {}).get("ai_monthly_angle_state")),
            "ai_monthly_angle_theme": _normalize_text((linked_episode or {}).get("ai_monthly_angle_theme")),
            "notes": existing_notes or handoff_note,
            "content_class": _normalize_text((linked_episode or {}).get("content_class")) or "unclassified",
            "format_type": _normalize_text((linked_episode or {}).get("format_type")) or "guest_conversation",
            "primary_pillar": _normalize_text((linked_episode or {}).get("primary_pillar")),
            "secondary_pillar": _normalize_text((linked_episode or {}).get("secondary_pillar")),
            "governance_version": _normalize_text((linked_episode or {}).get("governance_version")) or focus["policy_version"],
            "governance_exception_reason": _normalize_text((linked_episode or {}).get("governance_exception_reason")),
        }

        episode = self.create_episode(episode_payload)
        if not episode:
            raise WebInterfaceError("Planning episode could not be created.")
        normalized_episode = self._normalize_episode_record(episode)
        normalized_episode["handoff_ready_for_planning"] = True
        normalized_episode["dashboard_handoff"] = True
        return normalized_episode

    def import_episode_file(self, filename: str, content: bytes) -> Dict[str, int]:
        """Import released-history or not-yet-released episode CSV data."""
        suffix = Path(filename).suffix.lower()
        if suffix != ".csv":
            raise WebInterfaceError("Please upload a CSV file for episode planning import.")

        episodes = parse_episode_import_csv(content, filename, reference=datetime.now())
        if not episodes:
            raise WebInterfaceError("No episode rows were found in that CSV file.")

        imported = 0
        updated = 0
        for episode_data in episodes:
            _, action = self.database.upsert_episode(episode_data)
            if action == "created":
                imported += 1
            else:
                updated += 1

        self._invalidate_payload_cache("planning", "planning_ai_copilot", "operations")
        return {
            "imported": imported,
            "updated": updated,
            "total": imported + updated,
        }

    def sync_ask_mirror_talk_transcripts(
        self,
        *,
        overwrite_existing: bool = False,
        limit: int = 1000,
        search: str = "",
        preview_only: bool = False,
        approved_matches: Optional[list[Dict[str, Any]]] = None,
        approved_sources_only: bool = False,
        require_explicit_approval: bool = False,
        actor: str = "operator",
    ) -> Dict[str, Any]:
        """Preview or apply lossless transcript matches from Ask Mirror Talk."""
        client = self._build_ask_mirror_talk_client()
        if client is None:
            raise WebInterfaceError("Ask Mirror Talk sync is not configured.")
        if (
            require_explicit_approval
            and not preview_only
            and approved_matches is None
            and not approved_sources_only
        ):
            raise WebInterfaceError("Preview and approve transcript matches before applying them.")

        try:
            remote_episodes = client.export_episodes(limit=limit, search=search, include_transcript=True)
        except AskMirrorTalkClientError as exc:
            raise WebInterfaceError(str(exc)) from exc

        for remote_episode in remote_episodes:
            transcript = remote_episode.get("transcript_text")
            if transcript is not None and not isinstance(transcript, str):
                raise WebInterfaceError("Ask Mirror Talk returned an invalid transcript payload.")
            if len(transcript or "") > MAX_TRANSCRIPT_CHARACTERS:
                raise WebInterfaceError("Ask Mirror Talk returned an oversized transcript.")

        # Build indexes for O(1) lookups instead of O(n*m) nested loops
        # With 528 local episodes and 1000 remote episodes, this reduces from 528,000 to ~1,528 operations
        remote_by_title_key: Dict[str, list[Dict[str, Any]]] = {}
        remote_by_id: Dict[str, list[Dict[str, Any]]] = {}
        remote_with_guest_tokens: Dict[str, list[Dict[str, Any]]] = {}
        
        for remote_episode in remote_episodes:
            # Index by normalized title for exact matches
            title_key = self._episode_match_key(remote_episode.get("title"))
            if title_key:
                remote_by_title_key.setdefault(title_key, []).append(remote_episode)
            if remote_episode.get("id") is not None:
                remote_by_id.setdefault(str(remote_episode["id"]), []).append(remote_episode)
            
            # Index by person tokens in title and description for guest name matching
            remote_title_tokens = set(self._word_tokens(remote_episode.get("title")))
            remote_description_tokens = set(self._word_tokens(remote_episode.get("description")))
            all_tokens = remote_title_tokens | remote_description_tokens
            
            for token in all_tokens:
                if token not in remote_with_guest_tokens:
                    remote_with_guest_tokens[token] = []
                remote_with_guest_tokens[token].append(remote_episode)

        local_episodes = self.database.list_episodes()
        updated = 0
        matched = 0
        matched_by_title = 0
        matched_by_guest = 0
        skipped_ambiguous = 0
        skipped_existing = 0
        skipped_without_remote_transcript = 0
        skipped_without_title = 0
        updated_transcript = 0
        updated_title_only = 0
        skipped_unapproved = 0
        updated_titles: list[str] = []
        proposed_matches: list[Dict[str, Any]] = []
        ambiguous_matches: list[Dict[str, Any]] = []
        used_remote_ids: set[Any] = set()
        approved_keys = {
            (int(item.get("local_episode_id")), str(item.get("remote_episode_ref")))
            for item in (approved_matches or [])
            if str(item.get("local_episode_id") or "").isdigit()
            and str(item.get("remote_episode_ref") or "").strip()
        }

        for episode in local_episodes:
            local_title_key = self._episode_match_key(episode.get("episode_title"))
            guest_tokens = self._person_tokens(episode.get("guest_name"))
            
            if not local_title_key and not guest_tokens:
                skipped_without_title += 1
                continue

            candidates: list[tuple[int, str, Dict[str, Any]]] = []

            if approved_sources_only:
                approved_source_id = _normalize_text(episode.get("transcript_source_id"))
                if (
                    _normalize_text(episode.get("release_status")).lower() != "released"
                    or not episode.get("transcript_source_approved_at")
                    or not approved_source_id
                    or _normalize_text(episode.get("transcript_text"))
                ):
                    continue
                approved_remote = remote_by_id.get(approved_source_id, [])
                if len(approved_remote) == 1:
                    candidates.append((1000, "approved_source_id", approved_remote[0]))
                else:
                    continue
            
            # Fast exact title match lookup O(1)
            if not candidates and local_title_key and local_title_key in remote_by_title_key:
                exact_matches = [
                    item for item in remote_by_title_key[local_title_key]
                    if item.get("id") not in used_remote_ids
                ]
                if len(exact_matches) == 1:
                    candidates.append((1000, "title", exact_matches[0]))
                elif len(exact_matches) > 1:
                    skipped_ambiguous += 1
                    ambiguous_matches.append(
                        {
                            "local_episode": {
                                "id": episode.get("id"),
                                "title": _normalize_text(episode.get("episode_title")),
                                "guest_name": _normalize_text(episode.get("guest_name")),
                                "release_date": _normalize_text(episode.get("release_date")),
                            },
                            "candidates": [
                                self._summarize_ask_match_candidate(episode, item, 1000, "title")
                                for item in exact_matches[:2]
                            ],
                        }
                    )
                    continue
            
            # Fast guest name token lookup - only check episodes with matching tokens
            if guest_tokens and not candidates:
                potential_matches: set[int] = set()
                for token in guest_tokens:
                    if token in remote_with_guest_tokens:
                        for remote_episode in remote_with_guest_tokens[token]:
                            remote_id = remote_episode.get("id")
                            if remote_id not in used_remote_ids and remote_id not in potential_matches:
                                potential_matches.add(remote_id)
                                score, method = self._score_ask_episode_match(episode, remote_episode)
                                if score > 0:
                                    candidates.append((score, method, remote_episode))

            if not candidates:
                continue

            candidates.sort(key=lambda item: item[0], reverse=True)
            best_score, best_method, remote_episode = candidates[0]
            if len(candidates) > 1 and best_score < 1000 and (best_score - candidates[1][0]) < 100:
                skipped_ambiguous += 1
                ambiguous_matches.append(
                    {
                        "local_episode": {
                            "id": episode.get("id"),
                            "title": _normalize_text(episode.get("episode_title")),
                            "guest_name": _normalize_text(episode.get("guest_name")),
                            "release_date": _normalize_text(episode.get("release_date")),
                            "interview_date": _normalize_text(episode.get("interview_date")),
                        },
                        "candidates": [
                            self._summarize_ask_match_candidate(episode, candidate_remote, score, method)
                            for score, method, candidate_remote in candidates[:2]
                        ],
                    }
                )
                continue

            matched += 1
            if best_method == "title":
                matched_by_title += 1
            else:
                matched_by_guest += 1
            used_remote_ids.add(remote_episode.get("id"))

            transcript_text = _normalize_text(remote_episode.get("transcript_text"))
            remote_title = _normalize_text(remote_episode.get("title"))
            remote_reference = str(
                remote_episode.get("id")
                if remote_episode.get("id") is not None
                else self._episode_match_key(remote_title)
            )
            transcript_exists = bool(_normalize_text(episode.get("transcript_text")))
            should_update_transcript = bool(transcript_text) and (overwrite_existing or not transcript_exists)
            should_update_title = bool(remote_title) and remote_title != _normalize_text(
                episode.get("published_title")
            )

            proposed_matches.append(
                {
                    "local_episode": {
                        "id": episode.get("id"),
                        "working_title": _normalize_text(
                            episode.get("working_title") or episode.get("episode_title")
                        ),
                        "published_title": _normalize_text(episode.get("published_title")),
                        "guest_name": _normalize_text(episode.get("guest_name")),
                        "release_date": _normalize_text(episode.get("release_date")),
                        "release_status": _normalize_text(episode.get("release_status")),
                    },
                    "remote_episode": {
                        "ref": remote_reference,
                        "id": remote_episode.get("id"),
                        "title": remote_title,
                        "published_at": _normalize_text(remote_episode.get("published_at")),
                        "has_transcript": bool(transcript_text),
                    },
                    "score": best_score,
                    "method": best_method,
                    "changes": {
                        "transcript": should_update_transcript,
                        "published_title": should_update_title,
                        "existing_transcript_preserved": transcript_exists and not overwrite_existing,
                    },
                }
            )

            if preview_only:
                continue
            if approved_matches is not None and (int(episode["id"]), remote_reference) not in approved_keys:
                skipped_unapproved += 1
                continue
            approved_key = (int(episode["id"]), remote_reference) in approved_keys

            if not should_update_transcript and not should_update_title and not approved_key:
                if transcript_exists and transcript_text:
                    skipped_existing += 1
                elif not transcript_text and not should_update_title:
                    skipped_without_remote_transcript += 1
                continue

            if should_update_transcript:
                updated_transcript += 1
            elif not transcript_text:
                skipped_without_remote_transcript += 1
            if should_update_title:
                if not should_update_transcript:
                    updated_title_only += 1
            try:
                self.database.synchronize_episode_transcript(
                    int(episode["id"]),
                    transcript_text=transcript_text if should_update_transcript else "",
                    source_id=remote_reference,
                    source_version=_normalize_text(
                        remote_episode.get("transcript_updated_at") or remote_episode.get("updated_at")
                    ),
                    match_method=best_method,
                    match_score=best_score,
                    published_title=remote_title if should_update_title and not approved_sources_only else "",
                    approve_source=approved_key and remote_episode.get("id") is not None,
                    overwrite_existing=overwrite_existing,
                    actor=actor,
                    correlation_id=f"ask-transcript:{remote_reference}:{episode['id']}",
                )
            except (ValueError, RuntimeError) as exc:
                raise WebInterfaceError(str(exc)) from exc
            updated += 1
            updated_titles.append(remote_title or _normalize_text(episode.get("episode_title")))

        unmatched_local = max(len(local_episodes) - matched - skipped_without_title, 0)
        if updated:
            self._invalidate_payload_cache("planning", "planning_ai_copilot", "operations")
        return {
            "remote_episodes": len(remote_episodes),
            "matched": matched,
            "matched_by_title": matched_by_title,
            "matched_by_guest": matched_by_guest,
            "updated": updated,
            "updated_transcript": updated_transcript,
            "updated_title_only": updated_title_only,
            "preview_only": preview_only,
            "proposed_matches": proposed_matches[:100],
            "skipped_unapproved": skipped_unapproved,
            "skipped_ambiguous": skipped_ambiguous,
            "skipped_existing": skipped_existing,
            "skipped_without_remote_transcript": skipped_without_remote_transcript,
            "skipped_without_title": skipped_without_title,
            "unmatched_local": unmatched_local,
            "updated_titles": updated_titles[:10],
            "ambiguous_matches": ambiguous_matches[:12],
        }

    def update_episode(self, episode_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Update an episode record."""
        current = self.database.get_episode_by_id(episode_id)
        if not current:
            raise WebInterfaceError("Episode not found.")

        # Planning presents a normalized view of legacy/inconsistent lifecycle
        # combinations (for example, scheduled + production released is shown as
        # production ready).  A full-form save sends that displayed value back even
        # when the operator only edited metadata.  Do not mistake an unchanged,
        # derived display value for an explicit backward lifecycle transition.
        normalized_current = self._normalize_episode_record(current)
        reconciled_payload = dict(payload)
        for status_field in ("release_status", "production_status", "promotion_status"):
            if status_field not in reconciled_payload:
                continue
            submitted = _normalize_text(reconciled_payload.get(status_field)).lower()
            displayed = _normalize_text(normalized_current.get(status_field)).lower()
            persisted = _normalize_text(current.get(status_field)).lower()
            if submitted == displayed and displayed != persisted:
                reconciled_payload[status_field] = current.get(status_field)

        episode_data = dict(current)
        episode_data.update(reconciled_payload)
        saved = self.create_episode(episode_data)
        return saved

    def update_scheduling_recommendation_feedback(
        self,
        episode_id: int,
        payload: Dict[str, Any],
        *,
        actor: str,
    ) -> Dict[str, Any]:
        """Reject or restore a scheduling recommendation without changing episode status."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")
        action = _normalize_text(payload.get("action")).lower()
        reason = _normalize_text(payload.get("reason"))
        if action not in {"rejected", "restored"}:
            raise WebInterfaceError("Recommendation feedback action must be rejected or restored.")
        if action == "rejected" and not reason:
            raise WebInterfaceError("Choose or enter a reason before rejecting this recommendation.")
        snapshot_input = payload.get("recommendation") if isinstance(payload.get("recommendation"), dict) else {}
        snapshot = {
            "episode_id": episode_id,
            "episode_title": _normalize_text(episode.get("episode_title")),
            "guest_name": _normalize_text(episode.get("guest_name")),
            "category": _normalize_text(episode.get("category")),
            "recommended_release_date": _normalize_text(snapshot_input.get("recommended_release_date")),
            "priority_score": snapshot_input.get("priority_score"),
            "recommendation_reason": _normalize_text(snapshot_input.get("recommendation_reason")),
        }
        try:
            feedback = self.database.record_recommendation_feedback(
                episode_id,
                action=action,
                reason=reason,
                actor=actor or "dashboard",
                source="scheduling_intelligence",
                recommendation_version=SCHEDULING_RECOMMENDATION_VERSION,
                recommendation_snapshot=snapshot,
                correlation_id=_normalize_text(payload.get("correlation_id")),
                idempotency_key=_normalize_text(payload.get("idempotency_key")),
                learning_features=extract_features({**snapshot_input, **snapshot}) if action == "rejected" else None,
                feature_schema_version=FEATURE_SCHEMA_VERSION,
            )
        except ValueError as exc:
            raise WebInterfaceError(str(exc)) from exc
        self._invalidate_payload_cache("planning", "planning_ai_copilot")
        return {
            "episode_id": episode_id,
            "state": feedback["action"],
            "reason": feedback.get("reason") or "",
            "actor": feedback["actor"],
            "created_at": feedback["created_at"],
        }

    def delete_episode(self, episode_id: int, confirm_label: str = "") -> Dict[str, Any]:
        """Delete an episode and return a small confirmation payload."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")
        expected_label = _normalize_text(episode.get("episode_title")) or _normalize_text(episode.get("guest_name"))
        if expected_label and _normalize_text(confirm_label) != expected_label:
            raise WebInterfaceError(
                f'Type "{episode.get("episode_title") or episode.get("guest_name")}" to delete this episode.'
            )
        self.database.delete_episode(episode_id)
        self._invalidate_payload_cache("planning", "planning_ai_copilot", "operations")
        return {"deleted": True, "id": episode_id}

    def get_due_weekly_reminders(self, *, reference: Optional[datetime] = None) -> list[Dict[str, Any]]:
        """Return interviews due for a weekly confirmation reminder."""
        reference = reference or datetime.now()

        candidates: list[Dict[str, Any]] = []
        interviews = self._sort_interviews_by_upcoming_priority(
            self.database.list_interviews(),
            reference=reference,
        )

        for interview in interviews:
            scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
            if not scheduled_for:
                continue
            comparison_reference = reference
            if scheduled_for.tzinfo is not None and comparison_reference.tzinfo is None:
                comparison_reference = comparison_reference.replace(tzinfo=scheduled_for.tzinfo)
            elif scheduled_for.tzinfo is None and comparison_reference.tzinfo is not None:
                comparison_reference = comparison_reference.astimezone(timezone.utc).replace(tzinfo=None)

            week_start = comparison_reference - timedelta(days=comparison_reference.weekday())
            week_start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)
            week_end = week_start + timedelta(days=7)
            if not (week_start <= scheduled_for < week_end):
                continue
            if _normalize_text(interview.get("status")).lower() == "cancelled":
                continue
            if _normalize_text(interview.get("confirmation_status")).lower() in {"declined", "reschedule_requested"}:
                continue
            if (interview.get("reminder_status") or "").strip().lower() == "sent":
                continue
            if not (interview.get("guest_email") or "").strip():
                continue
            candidates.append(interview)

        return candidates

    def _sort_interviews_by_upcoming_priority(
        self,
        interviews: list[Dict[str, Any]],
        *,
        reference: Optional[datetime] = None,
    ) -> list[Dict[str, Any]]:
        """Show the nearest upcoming interview first, then keep past interviews below."""
        reference = reference or datetime.now()

        def sort_key(interview: Dict[str, Any]) -> tuple[Any, ...]:
            scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
            normalized_scheduled = self._interview_datetime_utc(interview, scheduled_for)
            if not scheduled_for or not normalized_scheduled:
                return (2, float("inf"), -int(interview.get("id") or 0))

            normalized_reference = (
                reference.replace(tzinfo=timezone.utc)
                if reference.tzinfo is None
                else reference
            ).astimezone(timezone.utc)
            sort_value = normalized_scheduled.timestamp()
            if normalized_scheduled >= normalized_reference:
                return (0, sort_value, int(interview.get("id") or 0))

            return (1, -sort_value, -int(interview.get("id") or 0))

        return sorted(interviews, key=sort_key)

    def preview_interview_reminder(self, interview_id: int, variant: str = "", *, tailor: bool = False) -> Dict[str, Any]:
        """Return the reminder email template for an interview."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        if not scheduled_for:
            raise WebInterfaceError("Interview date is invalid or missing.")

        guest_name = _normalize_text(interview.get("guest_name")) or "Guest"
        timezone_label = self._guest_facing_timezone(interview)
        join_url = _normalize_text(interview.get("join_url"))

        email_manager = self._build_email_manager()
        reminder_kwargs = {
            "guest_name": guest_name, "scheduled_for": scheduled_for,
            "timezone_label": timezone_label, "join_url": join_url,
        }
        personalization = self._email_personalization(email_manager, interview)
        if personalization:
            reminder_kwargs["personalization"] = personalization
        if variant:
            reminder_kwargs["variant"] = variant
        try:
            template = email_manager.get_interview_reminder_template(**reminder_kwargs)
        except ValueError as exc:
            raise WebInterfaceError(str(exc)) from exc
        draft = self._smart_email_draft(
            email_type="reminder", record=interview, template=template,
            operational_context={"scheduled_for": scheduled_for.isoformat(), "timezone": timezone_label, "join_url": join_url},
            tailor=tailor,
        )
        return {
            "interview": self._serialize_interview_reminder(interview),
            **draft,
            "variant": variant or "gentle",
            "variants": email_manager.template_variants("reminder") if hasattr(email_manager, "template_variants") else [],
        }

    def preview_interview_cancellation(self, interview_id: int, *, tailor: bool = False) -> Dict[str, Any]:
        """Return the cancellation email template for an interview."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        if not scheduled_for:
            raise WebInterfaceError("Interview date is invalid or missing.")

        guest_name = _normalize_text(interview.get("guest_name")) or "Guest"
        timezone_label = self._guest_facing_timezone(interview)

        email_manager = self._build_email_manager()
        template = email_manager.get_interview_cancellation_template(
            guest_name=guest_name,
            scheduled_for=scheduled_for,
            timezone_label=timezone_label,
        )
        draft = self._smart_email_draft(
            email_type="cancellation", record=interview, template=template,
            operational_context={"scheduled_for": scheduled_for.isoformat(), "timezone": timezone_label},
            tailor=tailor,
        )
        return {
            "interview": self._serialize_interview_reminder(interview),
            **draft,
        }

    def preview_interview_appreciation(self, interview_id: int, variant: str = "", *, tailor: bool = False) -> Dict[str, Any]:
        """Return the post-interview appreciation email template."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        guest_name = self._extract_guest_name_from_interview_title(
            interview.get("guest_name"),
            interview.get("title"),
        ) or "Guest"
        email_manager = self._build_email_manager()
        appreciation_kwargs: Dict[str, Any] = {"guest_name": guest_name}
        personalization = self._email_personalization(email_manager, interview)
        if personalization:
            appreciation_kwargs["personalization"] = personalization
        if variant:
            appreciation_kwargs["variant"] = variant
        template = email_manager.get_post_interview_appreciation_template(**appreciation_kwargs)
        draft = self._smart_email_draft(
            email_type="appreciation", record=interview, template=template, tailor=tailor,
        )
        return {
            "interview": self._serialize_interview_reminder(interview),
            **draft,
            "variant": variant or "reflective",
            "variants": email_manager.template_variants("appreciation") if hasattr(email_manager, "template_variants") else [],
        }

    def preview_interview_booking_confirmation(
        self, interview_id: int, variant: str = "", *, tailor: bool = False,
    ) -> Dict[str, Any]:
        """Return the booking confirmation email template for an interview."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        if not scheduled_for:
            raise WebInterfaceError("Interview date is invalid or missing.")

        guest_name = self._extract_guest_name_from_interview_title(
            interview.get("guest_name"),
            interview.get("title"),
        ) or "Guest"
        timezone_label = self._guest_facing_timezone(interview)
        join_url = _normalize_text(interview.get("join_url")) or self._booking_join_url()

        email_manager = self._build_email_manager()
        confirmation_kwargs = {
            "guest_name": guest_name, "scheduled_for": scheduled_for,
            "timezone_label": timezone_label, "join_url": join_url,
        }
        personalization = self._email_personalization(email_manager, interview)
        if personalization:
            confirmation_kwargs["personalization"] = personalization
        if variant:
            confirmation_kwargs["variant"] = variant
        try:
            template = email_manager.get_booking_confirmation_template(**confirmation_kwargs)
        except ValueError as exc:
            raise WebInterfaceError(str(exc)) from exc
        draft = self._smart_email_draft(
            email_type="booking_confirmation", record=interview, template=template,
            operational_context={"scheduled_for": scheduled_for.isoformat(), "timezone": timezone_label, "join_url": join_url},
            tailor=tailor,
        )
        return {
            "interview": self._serialize_interview_reminder(interview),
            **draft,
            "variant": variant or "warm",
            "variants": email_manager.template_variants("booking_confirmation") if hasattr(email_manager, "template_variants") else [],
        }

    def _normalize_reschedule_proposal(
        self,
        *,
        mode: Any = "open_calendar",
        proposed_times: Any = None,
        timezone_name: Any = "",
    ) -> Dict[str, Any]:
        """Validate proposed local times without reserving or changing a calendar slot."""
        normalized_mode = _normalize_text(mode).lower() or "open_calendar"
        if normalized_mode not in {"open_calendar", "specific", "alternatives"}:
            raise WebInterfaceError("Reschedule mode must be open calendar, specific, or alternatives.")
        normalized_timezone = _normalize_text(timezone_name) or self._booking_timezone_name()
        try:
            timezone_obj = ZoneInfo(normalized_timezone)
        except ZoneInfoNotFoundError as exc:
            raise WebInterfaceError("Please choose a valid guest timezone.") from exc
        raw_times = proposed_times if isinstance(proposed_times, list) else []
        if normalized_mode == "open_calendar":
            raw_times = []
        required_count = 1 if normalized_mode == "specific" else 2 if normalized_mode == "alternatives" else 0
        if len(raw_times) < required_count:
            message = "Choose a proposed date and time." if required_count == 1 else "Choose at least two alternative dates and times."
            raise WebInterfaceError(message)
        if normalized_mode == "specific" and len(raw_times) != 1:
            raise WebInterfaceError("A specific proposal must contain exactly one date and time.")
        if len(raw_times) > 8:
            raise WebInterfaceError("You can offer up to eight alternative times in one email.")
        parsed_times: list[datetime] = []
        for raw_value in raw_times:
            parsed = self._parse_datetime(raw_value)
            if not parsed:
                raise WebInterfaceError("Each proposed date and time must be valid.")
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone_obj)
            else:
                parsed = parsed.astimezone(timezone_obj)
            if parsed.astimezone(timezone.utc) <= datetime.now(timezone.utc):
                raise WebInterfaceError("Proposed dates and times must be in the future.")
            parsed_times.append(parsed)
        unique_times = {value.astimezone(timezone.utc).isoformat() for value in parsed_times}
        if len(unique_times) != len(parsed_times):
            raise WebInterfaceError("Proposed dates and times must be unique.")
        parsed_times.sort()
        return {
            "mode": normalized_mode,
            "timezone": normalized_timezone,
            "parsed_times": parsed_times,
            "proposed_times": [value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") for value in parsed_times],
        }

    def preview_interview_reschedule_link(
        self,
        interview_id: int,
        proposal_mode: str = "open_calendar",
        proposed_times: Any = None,
        proposal_timezone: str = "",
        *,
        tailor: bool = False,
    ) -> Dict[str, Any]:
        """Return the reschedule-link email template for an interview."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        if not scheduled_for:
            raise WebInterfaceError("Interview date is invalid or missing.")

        guest_name = self._extract_guest_name_from_interview_title(
            interview.get("guest_name"), interview.get("title")
        ) or "Guest"
        proposal = self._normalize_reschedule_proposal(
            mode=proposal_mode,
            proposed_times=proposed_times,
            timezone_name=proposal_timezone or interview.get("guest_timezone") or interview.get("timezone"),
        )
        timezone_label = proposal["timezone"]
        reschedule_url = self._reschedule_link_for_interview(interview_id)
        email_manager = self._build_email_manager()
        template_kwargs = dict(guest_name=guest_name, scheduled_for=scheduled_for, timezone_label=timezone_label, reschedule_url=reschedule_url)
        if proposal["mode"] == "open_calendar":
            template = email_manager.get_reschedule_link_template(**template_kwargs)
        else:
            template = email_manager.get_reschedule_link_template(
                **template_kwargs,
                proposed_times=proposal["parsed_times"],
                proposal_mode=proposal["mode"],
            )
        draft = self._smart_email_draft(
            email_type="reschedule", record=interview, template=template,
            operational_context={
                "scheduled_for": scheduled_for.isoformat(), "timezone": timezone_label,
                "reschedule_url": reschedule_url, "proposal": proposal["proposed_times"],
            },
            tailor=tailor,
        )
        return {
            "interview": self._serialize_interview_reminder(interview),
            **draft,
            "reschedule_url": reschedule_url,
            "proposal": {key: proposal[key] for key in ("mode", "timezone", "proposed_times")},
        }

    def send_interview_reminder(self, interview_id: int, subject: str = "", body: str = "", additional_recipients: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Send a weekly confirmation reminder for an interview and log it."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        guest_email = _normalize_text(interview.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This interview does not have a guest email.")

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        preview = self.preview_interview_reminder(interview_id)
        resolved_subject = subject.strip() or preview["subject"]
        resolved_body = body.strip() or preview["body"]
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(interview, email_type="reminder"), *(additional_recipients or [])],
        )[1:]

        outbox_id = self._queue_approved_email(
            email_type="weekly_confirmation", sent_to=guest_email,
            subject=resolved_subject, body=resolved_body,
            idempotency_key=f"weekly_reminder:{interview_id}:{_normalize_text(interview.get('scheduled_for'))}",
            correlation_id=f"interview:{interview_id}", interview_id=interview_id,
            cc_recipients=cc_recipients,
        )

        provider = "resend" if email_manager.resend_api_key else "smtp"
        self.database.log_reminder(
            interview_id=interview_id,
            reminder_type="weekly_confirmation",
            sent_to=guest_email,
            status=(self.database.get_email_outbox_by_id(outbox_id) or {}).get("status", "queued"),
            provider=provider,
            notes=resolved_subject,
        )
        updated = self.database.get_interview_by_id(interview_id)
        if not updated:
            raise WebInterfaceError("Interview not found after reminder send.")
        return self._serialize_interview_reminder(updated)

    def send_due_weekly_reminders(self, *, reference: Optional[datetime] = None, dry_run: bool = False) -> Dict[str, Any]:
        """Send reminders for all due interviews in the current week."""
        due_interviews = self.get_due_weekly_reminders(reference=reference)
        if dry_run:
            return {
                "dry_run": True,
                "count": len(due_interviews),
                "interviews": [self._serialize_interview_reminder(interview) for interview in due_interviews],
            }

        sent = []
        errors = []

        for interview in due_interviews:
            try:
                sent_interview = self.send_interview_reminder(interview["id"])
                sent.append(sent_interview)
            except WebInterfaceError as exc:
                errors.append({"interview_id": interview["id"], "guest_name": interview.get("guest_name"), "error": str(exc)})

        return {
            "dry_run": False,
            "sent": sent,
            "errors": errors,
            "count": len(sent),
        }

    def send_interview_appreciation(self, interview_id: int, subject: str = "", body: str = "", additional_recipients: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Send a thank-you email after an interview."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        guest_email = _normalize_text(interview.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This interview does not have a guest email.")

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        preview = self.preview_interview_appreciation(interview_id)
        resolved_subject = subject.strip() or preview["subject"]
        resolved_body = body.strip() or preview["body"]
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(interview, email_type="appreciation"), *(additional_recipients or [])],
        )[1:]

        self._queue_approved_email(
            email_type="post_interview_appreciation", sent_to=guest_email,
            subject=resolved_subject, body=resolved_body,
            idempotency_key=f"interview_appreciation:{interview_id}",
            correlation_id=f"interview:{interview_id}", interview_id=interview_id,
            cc_recipients=cc_recipients,
        )

        provider = "resend" if email_manager.resend_api_key else "smtp"
        self.database.log_interview_email(
            interview_id=interview_id,
            email_type="post_interview_appreciation",
            sent_to=guest_email,
            status="queued",
            provider=provider,
            notes=resolved_subject,
        )
        refreshed = self.database.get_interview_by_id(interview_id)
        if not refreshed:
            raise WebInterfaceError("Interview not found after appreciation email send.")
        return self._serialize_interview_reminder(refreshed)

    def send_interview_booking_confirmation(self, interview_id: int, subject: str = "", body: str = "", additional_recipients: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Send the booking confirmation email and calendar invite for an interview."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        guest_email = _normalize_text(interview.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This interview does not have a guest email.")

        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        if not scheduled_for:
            raise WebInterfaceError("Interview date is invalid or missing.")

        guest_name = self._extract_guest_name_from_interview_title(
            interview.get("guest_name"),
            interview.get("title"),
        ) or "Guest"
        timezone_label = self._guest_facing_timezone(interview)
        join_url = _normalize_text(interview.get("join_url")) or self._booking_join_url()

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        preview = self.preview_interview_booking_confirmation(interview_id)
        resolved_subject = subject.strip() or preview["subject"]
        resolved_body = body.strip() or preview["body"]
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(interview, email_type="booking_confirmation"), *(additional_recipients or [])],
        )[1:]

        invite_builder = self._template_capable_manager(email_manager, "build_calendar_invite")
        invite_attachment = {
            "filename": "mirror-talk-booking.ics",
            "content": invite_builder.build_calendar_invite(
                guest_name=guest_name, scheduled_for=scheduled_for,
                timezone_label=timezone_label, join_url=join_url,
            ),
        }
        self._queue_approved_email(
            email_type="booking_confirmation", sent_to=guest_email,
            subject=resolved_subject, body=resolved_body, attachments=[invite_attachment],
            idempotency_key=f"booking_confirmation:{interview_id}:{_normalize_text(interview.get('scheduled_for'))}",
            correlation_id=f"interview:{interview_id}", interview_id=interview_id,
            cc_recipients=cc_recipients,
        )

        provider = "resend" if email_manager.resend_api_key else "smtp"
        self.database.log_interview_email(
            interview_id=interview_id,
            email_type="booking_confirmation",
            sent_to=guest_email,
            status="queued",
            provider=provider,
            notes=resolved_subject,
        )
        refreshed = self.database.get_interview_by_id(interview_id)
        if not refreshed:
            raise WebInterfaceError("Interview not found after booking confirmation send.")
        return self._serialize_interview_reminder(refreshed)

    def send_interview_reschedule_link(
        self,
        interview_id: int,
        subject: str = "",
        body: str = "",
        proposal_mode: str = "open_calendar",
        proposed_times: Any = None,
        proposal_timezone: str = "",
        actor: str = "operator",
        additional_recipients: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Send a personal reschedule link for an interview."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        guest_email = _normalize_text(interview.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This interview does not have a guest email.")

        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        if not scheduled_for:
            raise WebInterfaceError("Interview date is invalid or missing.")

        proposal = self._normalize_reschedule_proposal(
            mode=proposal_mode,
            proposed_times=proposed_times,
            timezone_name=proposal_timezone or interview.get("guest_timezone") or interview.get("timezone"),
        )
        timezone_label = proposal["timezone"]
        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        preview = self.preview_interview_reschedule_link(
            interview_id, proposal["mode"], proposal["proposed_times"], timezone_label
        )
        resolved_subject = subject.strip() or preview["subject"]
        resolved_body = body.strip() or preview["body"]
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(interview, email_type="reschedule"), *(additional_recipients or [])],
        )[1:]

        proposal_fingerprint = hashlib.sha256(json.dumps(
            {"mode": proposal["mode"], "times": proposal["proposed_times"], "subject": resolved_subject, "body": resolved_body},
            sort_keys=True,
        ).encode("utf-8")).hexdigest()[:20]
        idempotency_key = f"reschedule_link:{interview_id}:{proposal_fingerprint}"
        self._queue_approved_email(
            email_type="reschedule_link", sent_to=guest_email,
            subject=resolved_subject, body=resolved_body, idempotency_key=idempotency_key,
            correlation_id=f"interview:{interview_id}", interview_id=interview_id,
            cc_recipients=cc_recipients,
        )

        provider = "resend" if email_manager.resend_api_key else "smtp"
        self.database.log_interview_email(
            interview_id=interview_id,
            email_type="reschedule_link",
            sent_to=guest_email,
            status="queued",
            provider=provider,
            notes=resolved_subject,
        )
        saved_proposal = self.database.create_interview_reschedule_proposal(
            interview_id=interview_id,
            mode=proposal["mode"],
            timezone_name=timezone_label,
            options=proposal["proposed_times"],
            subject=resolved_subject,
            body=resolved_body,
            created_by=actor,
        )
        updated = self.update_interview(
            interview_id,
            {
                "confirmation_status": "reschedule_requested",
                "status": "scheduled",
            },
        )
        serialized = self._serialize_interview_reminder(updated)
        serialized["reschedule_proposal"] = saved_proposal
        return serialized

    def send_interview_cancellation(self, interview_id: int, subject: str = "", body: str = "", additional_recipients: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Send a cancellation email for an interview and mark it cancelled."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")

        guest_email = _normalize_text(interview.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This interview does not have a guest email.")

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        preview = self.preview_interview_cancellation(interview_id)
        resolved_subject = subject.strip() or preview["subject"]
        resolved_body = body.strip() or preview["body"]
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(interview, email_type="cancellation"), *(additional_recipients or [])],
        )[1:]

        self._queue_approved_email(
            email_type="interview_cancellation", sent_to=guest_email,
            subject=resolved_subject, body=resolved_body,
            idempotency_key=f"interview_cancellation:{interview_id}:{_normalize_text(interview.get('scheduled_for'))}",
            correlation_id=f"interview:{interview_id}", interview_id=interview_id,
            cc_recipients=cc_recipients,
        )

        provider = "resend" if email_manager.resend_api_key else "smtp"
        self.database.log_interview_email(
            interview_id=interview_id,
            email_type="interview_cancellation",
            sent_to=guest_email,
            status="queued",
            provider=provider,
            notes=resolved_subject,
        )
        updated = self.update_interview(
            interview_id,
            {
                "status": "cancelled",
                "confirmation_status": (
                    interview.get("confirmation_status")
                    if _normalize_text(interview.get("confirmation_status")).lower() == "confirmed"
                    else "declined"
                ),
            },
        )
        return self._serialize_interview_reminder(updated)

    def preview_episode_appreciation(self, episode_id: int, variant: str = "", *, tailor: bool = False) -> Dict[str, Any]:
        """Return the post-recording appreciation email template from an episode record."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")

        guest_name = self._extract_guest_name_from_interview_title(
            episode.get("guest_name"),
            episode.get("episode_title"),
        ) or "Guest"
        email_manager = self._build_email_manager()
        appreciation_kwargs: Dict[str, Any] = {"guest_name": guest_name}
        personalization = self._email_personalization(email_manager, episode)
        if personalization:
            appreciation_kwargs["personalization"] = personalization
        if variant:
            appreciation_kwargs["variant"] = variant
        template = email_manager.get_post_interview_appreciation_template(**appreciation_kwargs)
        draft = self._smart_email_draft(
            email_type="appreciation", record=episode, template=template, tailor=tailor,
        )
        return {
            "episode": self._normalize_episode_record(episode),
            **draft,
            "variant": variant or "reflective",
            "variants": email_manager.template_variants("appreciation") if hasattr(email_manager, "template_variants") else [],
        }

    def send_episode_appreciation(self, episode_id: int, subject: str = "", body: str = "", additional_recipients: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Send a thank-you email from an episode record after recording."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")

        guest_email = _normalize_text(episode.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This episode does not have a guest email.")

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        preview = self.preview_episode_appreciation(episode_id)
        resolved_subject = subject.strip() or preview["subject"]
        resolved_body = body.strip() or preview["body"]
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(episode, email_type="appreciation"), *(additional_recipients or [])],
        )[1:]

        self._queue_approved_email(
            email_type="episode_appreciation", sent_to=guest_email,
            subject=resolved_subject, body=resolved_body,
            idempotency_key=f"episode_appreciation:{episode_id}",
            correlation_id=f"episode:{episode_id}",
            interview_id=int(episode["interview_id"]) if episode.get("interview_id") else None,
            cc_recipients=cc_recipients,
        )

        provider = "resend" if email_manager.resend_api_key else "smtp"
        linked_interview_id = episode.get("interview_id")
        if linked_interview_id:
            self.database.log_interview_email(
                interview_id=int(linked_interview_id),
                email_type="post_interview_appreciation",
                sent_to=guest_email,
                status="queued",
                provider=provider,
                notes=resolved_subject,
            )
        refreshed = self.database.get_episode_by_id(episode_id)
        if not refreshed:
            raise WebInterfaceError("Episode not found after appreciation email send.")
        return self._normalize_episode_record(refreshed)

    def preview_episode_release_email(self, episode_id: int, variant: str = "", *, tailor: bool = False) -> Dict[str, Any]:
        """Return the released-episode follow-up email template from an episode record."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")

        guest_name = self._extract_guest_name_from_interview_title(
            episode.get("guest_name"),
            episode.get("episode_title"),
        ) or "Guest"
        show_notes_url = _normalize_text(episode.get("show_notes_url")) or "[Add show notes link]"
        files_url = _normalize_text(episode.get("release_files_url")) or "[Add files link]"
        email_manager = self._build_email_manager()
        release_kwargs: Dict[str, Any] = {
            "guest_name": guest_name, "show_notes_url": show_notes_url, "files_url": files_url,
        }
        personalization = self._email_personalization(email_manager, episode)
        if personalization:
            release_kwargs["personalization"] = personalization
        if variant:
            release_kwargs["variant"] = variant
        template = email_manager.get_released_episode_template(**release_kwargs)
        draft = self._smart_email_draft(
            email_type="released_episode", record=episode, template=template,
            operational_context={"show_notes_url": show_notes_url, "files_url": files_url}, tailor=tailor,
        )
        return {
            "episode": self._normalize_episode_record(episode),
            **draft,
            "variant": variant or "celebratory",
            "variants": email_manager.template_variants("released_episode") if hasattr(email_manager, "template_variants") else [],
        }

    def preview_episode_release_heads_up(self, episode_id: int, variant: str = "", *, tailor: bool = False) -> Dict[str, Any]:
        """Return the approval-ready email scheduled fourteen days before release."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")
        release_dt = self._parse_datetime_static(episode.get("release_date"))
        if not release_dt:
            raise WebInterfaceError("Add a valid release date before preparing the guest heads-up.")
        if release_dt <= datetime.now():
            raise WebInterfaceError("The guest heads-up can only be scheduled for a future release.")
        guest_name = self._extract_guest_name_from_interview_title(
            episode.get("guest_name"), episode.get("episode_title")
        ) or "Guest"
        manager = self._build_email_manager()
        kwargs: Dict[str, Any] = {
            "guest_name": guest_name,
            "release_date": release_dt.strftime("%A, %d %B %Y"),
            "show_notes_url": _normalize_text(episode.get("show_notes_url")),
            "files_url": _normalize_text(episode.get("release_files_url")),
        }
        personalization = self._email_personalization(manager, episode)
        if personalization:
            kwargs["personalization"] = personalization
        if variant:
            kwargs["variant"] = variant
        template = manager.get_release_heads_up_template(**kwargs)
        scheduled_send_at = self._release_heads_up_send_at(release_dt)
        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        effective_send_at = max(scheduled_send_at, now_utc)
        timing_status = "immediate" if scheduled_send_at <= now_utc else "scheduled"
        draft = self._smart_email_draft(
            email_type="release_heads_up", record=episode, template=template,
            operational_context={
                "release_date": release_dt.isoformat(),
                "send_at": effective_send_at.isoformat(),
                "ideal_send_at": scheduled_send_at.isoformat(),
                "timing_status": timing_status,
                "show_notes_url": kwargs["show_notes_url"],
                "files_url": kwargs["files_url"],
            },
            tailor=tailor,
        )
        return {
            "episode": self._normalize_episode_record(episode),
            **draft,
            "send_at": effective_send_at.isoformat(),
            "ideal_send_at": scheduled_send_at.isoformat(),
            "timing_status": timing_status,
            "variant": variant or "warm",
            "variants": manager.template_variants("release_heads_up") if hasattr(manager, "template_variants") else [],
        }

    @staticmethod
    def _release_heads_up_send_at(release_dt: datetime) -> datetime:
        """Return 09:00 Europe/Berlin fourteen days before release, converted to UTC."""
        local_release = release_dt.replace(tzinfo=ZoneInfo("Europe/Berlin"))
        local_send = (local_release - timedelta(days=14)).replace(hour=9, minute=0, second=0, microsecond=0)
        return local_send.astimezone(timezone.utc)

    def schedule_episode_release_heads_up(
        self, episode_id: int, subject: str = "", body: str = "", actor: str = "dashboard",
        additional_recipients: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Queue an explicitly approved, idempotent pre-release guest email."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")
        guest_email = _normalize_text(episode.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This episode does not have a guest email.")
        preview = self.preview_episode_release_heads_up(episode_id)
        send_at = datetime.fromisoformat(preview["send_at"])
        release_key = _normalize_text(episode.get("release_date"))
        manager = self._build_email_manager()
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(episode, email_type="release_heads_up"), *(additional_recipients or [])],
        )[1:]
        outbox_id = self.database.enqueue_email_outbox(
            interview_id=int(episode["interview_id"]) if episode.get("interview_id") else None,
            email_type="episode_release_heads_up",
            sent_to=guest_email,
            subject=subject.strip() or preview["subject"],
            body=body.strip() or preview["body"],
            provider="resend" if manager.resend_api_key else "smtp",
            next_attempt_at=send_at.strftime("%Y-%m-%d %H:%M:%S"),
            idempotency_key=f"episode_release_heads_up:{episode_id}:{release_key}",
            correlation_id=f"episode:{episode_id}",
            cc_recipients=cc_recipients,
        )
        queued = self.database.reactivate_terminal_email_outbox(
            outbox_id,
            sent_to=guest_email,
            subject=subject.strip() or preview["subject"],
            body=body.strip() or preview["body"],
            provider="resend" if manager.resend_api_key else "smtp",
            next_attempt_at=send_at.strftime("%Y-%m-%d %H:%M:%S"),
            actor=actor,
            cc_recipients=cc_recipients,
        )
        self.database.append_audit_event(
            entity_type="episode", entity_id=episode_id, event_type="release_heads_up_approved",
            actor=actor, source="planning", reason="Operator approved the 14-day guest release notice.",
            after={"outbox_id": outbox_id, "send_at": preview["send_at"], "release_date": release_key},
        )
        delivery_attempt = None
        if preview["timing_status"] == "immediate":
            delivery_attempt = self.process_pending_email_outbox(
                limit=1, worker_id=f"request-{secrets.token_hex(6)}", outbox_id=outbox_id
            )
        delivery = self.database.get_email_outbox_by_id(outbox_id) or queued
        self._invalidate_payload_cache("planning")
        return {
            **preview,
            "outbox_id": outbox_id,
            "status": delivery["status"],
            "delivery_attempt": delivery_attempt,
        }

    def send_episode_release_email(self, episode_id: int, subject: str = "", body: str = "", additional_recipients: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Send the released-episode follow-up email from an episode record."""
        episode = self.database.get_episode_by_id(episode_id)
        if not episode:
            raise WebInterfaceError("Episode not found.")
        if _normalize_text(episode.get("release_status")).lower() != "released":
            raise WebInterfaceError("Mark the episode as released before sending the release follow-up.")

        guest_email = _normalize_text(episode.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This episode does not have a guest email.")
        if not _normalize_text(episode.get("show_notes_url")):
            raise WebInterfaceError("Add the show notes link before sending the release email.")
        if not _normalize_text(episode.get("release_files_url")):
            raise WebInterfaceError("Add the files link before sending the release email.")

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        preview = self.preview_episode_release_email(episode_id)
        resolved_subject = subject.strip() or preview["subject"]
        resolved_body = body.strip() or preview["body"]
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(episode, email_type="released_episode"), *(additional_recipients or [])],
        )[1:]

        self._queue_approved_email(
            email_type="released_episode_follow_up", sent_to=guest_email,
            subject=resolved_subject, body=resolved_body,
            idempotency_key=f"episode_release:{episode_id}:{_normalize_text(episode.get('release_date'))}",
            correlation_id=f"episode:{episode_id}",
            interview_id=int(episode["interview_id"]) if episode.get("interview_id") else None,
            cc_recipients=cc_recipients,
        )

        provider = "resend" if email_manager.resend_api_key else "smtp"
        linked_interview_id = episode.get("interview_id")
        if linked_interview_id:
            self.database.log_interview_email(
                interview_id=int(linked_interview_id),
                email_type="released_episode_follow_up",
                sent_to=guest_email,
                status="queued",
                provider=provider,
                notes=resolved_subject,
            )
        refreshed = self.database.get_episode_by_id(episode_id)
        if not refreshed:
            raise WebInterfaceError("Episode not found after release email send.")
        return self._normalize_episode_record(refreshed)

    def create_guest_share_kits(
        self, episode_ids: Sequence[int], *, actor: str = "operator"
    ) -> Dict[str, Any]:
        ids: list[int] = []
        for value in episode_ids or []:
            try:
                episode_id = int(value)
            except (TypeError, ValueError):
                continue
            if episode_id > 0:
                ids.append(episode_id)
        if not ids:
            raise WebInterfaceError("Choose at least one episode.")
        return self.content_amplification.create_guest_share_kit_drafts(
            ids, actor=actor, public_base_url=self._public_base_url()
        )

    def send_guest_share_kit(
        self, episode_id: int, *, actor: str = "operator",
        subject: str = "", body: str = "",
        additional_recipients: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Send a human-approved guest share kit through the approved email outbox."""
        episode = self.database.get_episode_by_id(int(episode_id))
        if not episode:
            raise WebInterfaceError("Episode not found.")
        guest_email = _normalize_text(episode.get("guest_email"))
        if not guest_email:
            raise WebInterfaceError("This episode does not have a guest email.")
        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")
        kit = self.content_amplification.guest_share_kit(
            int(episode_id), public_base_url=self._public_base_url()
        )
        self.content_amplification.create_guest_share_kit_drafts(
            [int(episode_id)], actor=actor, public_base_url=self._public_base_url()
        )
        resolved_subject = subject.strip() or kit["email_subject"]
        resolved_body = body.strip() or kit["email_body"]
        cc_recipients = self._resolve_email_recipients(
            guest_email,
            [*self._representative_cc_for_record(episode, email_type="guest_share_kit"),
             *(additional_recipients or [])],
        )[1:]
        outbox_id = self._queue_approved_email(
            email_type="guest_share_kit", sent_to=guest_email,
            subject=resolved_subject, body=resolved_body,
            idempotency_key=f"guest_share_kit:{int(episode_id)}:{_normalize_text(episode.get('release_date'))}",
            correlation_id=f"episode:{int(episode_id)}",
            interview_id=int(episode["interview_id"]) if episode.get("interview_id") else None,
            cc_recipients=cc_recipients,
        )
        delivery = self.database.get_email_outbox_by_id(outbox_id) or {}
        sent = str(delivery.get("status") or "") == "sent"
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE guest_share_kits
                   SET status=?, approved_by=?, approved_at=CURRENT_TIMESTAMP,
                       sent_at=CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE sent_at END,
                       outbox_id=?, updated_at=CURRENT_TIMESTAMP
                   WHERE episode_id=?""",
                ("sent" if sent else "approved", actor[:80], 1 if sent else 0,
                 outbox_id, int(episode_id)),
            )
            conn.commit()
        return {
            "episode_id": int(episode_id),
            "guest_share_kit": {
                "episode_id": int(episode_id), "guest_name": kit["guest_name"],
                "listen_url": kit["listen_url"], "email_subject": resolved_subject,
            },
            "outbox_id": outbox_id,
            "status": str(delivery.get("status") or "queued"),
        }

    def sync_google_calendar_interviews(
        self,
        *,
        days_ahead: int = DEFAULT_GOOGLE_CALENDAR_SYNC_DAYS_AHEAD,
        reference: Optional[datetime] = None,
        query: str = "",
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Build calendar reconciliation proposals; never write from a read/sync."""
        client = self._build_google_calendar_client()
        if client is None:
            raise WebInterfaceError("Google Calendar sync is not configured on the server.")

        effective_query = query.strip() or os.environ.get(GOOGLE_CALENDAR_QUERY_ENV_VAR, "").strip()

        try:
            events = client.list_upcoming_events(days_ahead=days_ahead, reference=reference, query=effective_query)
        except GOOGLE_CALENDAR_CLIENT_ERRORS as exc:
            raise WebInterfaceError(str(exc)) from exc

        normalized = [client.normalize_event(event) for event in events]
        proposals = []
        comparison_fields = (
            "guest_name", "guest_email", "title", "scheduled_for", "timezone", "join_url",
            "status", "confirmation_status", "calendar_event_id", "calendar_source", "event_updated_at",
        )
        for event_data in normalized:
            existing_interview = None
            event_id = _normalize_text(event_data.get("calendar_event_id"))
            if event_id:
                existing_interview = self.database.get_interview_by_calendar_event_id(event_id)
            action = "create"
            reason = "Calendar event is not yet represented in Operations."
            if existing_interview:
                changed = [
                    field for field in comparison_fields
                    if _normalize_text(existing_interview.get(field)) != _normalize_text(event_data.get(field))
                ]
                if not changed:
                    continue
                action = "update"
                reason = f"Calendar differs in: {', '.join(changed)}."
                event_data = {**event_data, "id": existing_interview["id"], "row_version": existing_interview["row_version"]}
            proposals.append(
                {
                    "calendar_event_id": event_id,
                    "interview_id": existing_interview.get("id") if existing_interview else None,
                    "action": action,
                    "before": existing_interview,
                    "after": event_data,
                    "reason": reason,
                }
            )

        correlation_id = f"calendar-sync-{secrets.token_hex(8)}"
        stored = [] if dry_run else self.database.create_calendar_reconciliation_proposals(
            proposals, correlation_id=correlation_id
        )
        public_proposals = []
        for index, proposal in enumerate(proposals):
            item = {
                "action": proposal["action"],
                "calendar_event_id": proposal["calendar_event_id"],
                "interview_id": proposal["interview_id"],
                "reason": proposal["reason"],
                "after": self._serialize_interview_reminder(proposal["after"]),
            }
            if stored:
                item.update({"id": stored[index]["id"], "row_version": stored[index]["row_version"]})
            public_proposals.append(item)

        return {
            "dry_run": dry_run,
            "count": len(public_proposals),
            "correlation_id": correlation_id,
            "proposals": public_proposals,
        }

    def apply_calendar_reconciliation_proposals(self, proposal_ids: Iterable[int]) -> Dict[str, Any]:
        """Apply only proposals explicitly approved by an operator."""
        applied = []
        for proposal_id in proposal_ids:
            proposal = self.database.get_calendar_reconciliation_proposal(int(proposal_id))
            if not proposal or proposal.get("status") != "pending":
                raise WebInterfaceError(f"Calendar proposal {proposal_id} is no longer pending.")
            after = json.loads(proposal.get("after_json") or "{}")
            self.database.mark_calendar_reconciliation_proposal(
                int(proposal_id), status="approved", expected_version=int(proposal["row_version"])
            )
            try:
                interview = self.create_interview(after)
            except Exception as exc:
                current = self.database.get_calendar_reconciliation_proposal(int(proposal_id))
                if current:
                    self.database.mark_calendar_reconciliation_proposal(
                        int(proposal_id), status="failed", expected_version=int(current["row_version"])
                    )
                raise WebInterfaceError(f"Calendar proposal {proposal_id} failed: {exc}") from exc
            current = self.database.get_calendar_reconciliation_proposal(int(proposal_id))
            assert current is not None
            self.database.mark_calendar_reconciliation_proposal(
                int(proposal_id), status="applied", expected_version=int(current["row_version"])
            )
            applied.append(self._serialize_interview_reminder(interview))
        self._invalidate_payload_cache("operations")
        return {"count": len(applied), "interviews": applied}

    def push_interview_to_google_calendar(self, interview_id: int) -> Dict[str, Any]:
        """Push a linked interview record back to its Google Calendar event."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")
        if not _normalize_text(interview.get("calendar_event_id")):
            raise WebInterfaceError("This interview is not linked to a Google Calendar event.")

        client = self._build_google_calendar_client()
        if client is None:
            raise WebInterfaceError("Google Calendar sync is not configured on the server.")

        try:
            updated_event = client.update_event_from_interview(interview)
        except GOOGLE_CALENDAR_CLIENT_ERRORS as exc:
            raise WebInterfaceError(str(exc)) from exc

        updates = {
            "event_updated_at": updated_event.get("updated", interview.get("event_updated_at")),
            "last_synced_at": datetime.now().astimezone().isoformat(),
            "calendar_source": interview.get("calendar_source") or "google_calendar",
        }
        self.database.update_interview(interview_id, updates)
        refreshed = self.database.get_interview_by_id(interview_id)
        if not refreshed:
            raise WebInterfaceError("Interview not found after Google Calendar update.")
        return self._serialize_interview_reminder(refreshed)

    def create_interview_google_calendar_event(self, interview_id: int) -> Dict[str, Any]:
        """Create a missing Google Calendar event after explicit operator approval."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")
        if _normalize_text(interview.get("calendar_event_id")):
            raise WebInterfaceError("This interview is already linked to a Google Calendar event.")
        if _normalize_text(interview.get("status")).lower() == "cancelled":
            raise WebInterfaceError("A cancelled interview cannot be added to Google Calendar.")

        client = self._build_google_calendar_client()
        if client is None:
            raise WebInterfaceError("Google Calendar sync is not configured on the server.")

        try:
            created_event = client.create_event_from_interview(interview)
        except GOOGLE_CALENDAR_CLIENT_ERRORS as exc:
            raise WebInterfaceError(str(exc)) from exc

        event_id = _normalize_text(created_event.get("id"))
        if not event_id:
            raise WebInterfaceError("Google Calendar did not return an event id; the interview was not linked.")
        self.database.update_interview(
            interview_id,
            {
                "calendar_event_id": event_id,
                "calendar_source": "google_calendar",
                "event_updated_at": created_event.get("updated"),
                "last_synced_at": datetime.now().astimezone().isoformat(),
            },
        )
        self._invalidate_payload_cache("operations")
        refreshed = self.database.get_interview_by_id(interview_id)
        if not refreshed:
            raise WebInterfaceError("Interview not found after Google Calendar creation.")
        return self._serialize_interview_reminder(refreshed)

    def remove_interview_from_google_calendar(self, interview_id: int) -> Dict[str, Any]:
        """Delete a linked Google Calendar event and mark the local interview as cancelled."""
        interview = self.database.get_interview_by_id(interview_id)
        if not interview:
            raise WebInterfaceError("Interview not found.")
        event_id = _normalize_text(interview.get("calendar_event_id"))
        if not event_id:
            raise WebInterfaceError("This interview is not linked to a Google Calendar event.")

        client = self._build_google_calendar_client()
        if client is None:
            raise WebInterfaceError("Google Calendar sync is not configured on the server.")

        removal_result = {"deleted": True, "already_deleted": False}
        try:
            client_result = client.delete_event(event_id)
            if isinstance(client_result, dict):
                removal_result = client_result
        except GOOGLE_CALENDAR_CLIENT_ERRORS as exc:
            raise WebInterfaceError(str(exc)) from exc

        removal_note = (
            "Google Calendar event was already gone, so the local interview was unlinked."
            if removal_result.get("already_deleted")
            else "Removed from Google Calendar."
        )
        updates = {
            "status": "cancelled",
            "confirmation_status": "declined" if _normalize_text(interview.get("confirmation_status")).lower() == "pending" else interview.get("confirmation_status"),
            "last_synced_at": datetime.now().astimezone().isoformat(),
            "calendar_event_id": None,
            "calendar_source": "",
            "event_updated_at": "",
            "notes": "\n".join(
                part
                for part in [
                    _normalize_text(interview.get("notes")),
                    removal_note,
                ]
                if part
            ),
        }
        self.database.update_interview(interview_id, updates)
        refreshed = self.database.get_interview_by_id(interview_id)
        if not refreshed:
            raise WebInterfaceError("Interview not found after Google Calendar removal.")
        return self._serialize_interview_reminder(refreshed)

    @staticmethod
    def _parse_datetime(value: Any) -> Optional[datetime]:
        """Parse a stored interview datetime."""
        normalized = _normalize_text(value)
        if not normalized:
            return None

        try:
            return datetime.fromisoformat(normalized.replace("Z", "+00:00"))
        except ValueError:
            try:
                return datetime.strptime(normalized, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None

    def _serialize_interview_reminder(self, interview: Dict[str, Any]) -> Dict[str, Any]:
        """Return reminder-friendly interview data with formatted schedule info."""
        serialized = dict(interview)
        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        serialized["scheduled_for_display"] = (
            scheduled_for.strftime("%A %d %B %Y at %H:%M") if scheduled_for else _normalize_text(interview.get("scheduled_for"))
        )
        linked_episode = None
        interview_id = interview.get("id")
        if interview_id:
            linked_episode = self.database.get_episode_by_interview_id(int(interview_id))
        serialized["planning_episode_id"] = linked_episode.get("id") if linked_episode else None
        serialized["planning_episode_title"] = linked_episode.get("episode_title") if linked_episode else ""
        return serialized

    @staticmethod
    def _align_reference_datetime(reference: datetime, scheduled_for: datetime) -> datetime:
        """Align the comparison reference to the interview datetime awareness."""
        if scheduled_for.tzinfo is not None and reference.tzinfo is None:
            return reference.replace(tzinfo=scheduled_for.tzinfo)
        if scheduled_for.tzinfo is None and reference.tzinfo is not None:
            return reference.astimezone().replace(tzinfo=None)
        return reference

    @classmethod
    def _interview_datetime_utc(
        cls, interview: Mapping[str, Any], parsed: Optional[datetime] = None
    ) -> Optional[datetime]:
        """Interpret naive interview times in their stored timezone and return UTC."""
        scheduled_for = parsed or cls._parse_datetime(interview.get("scheduled_for"))
        if not scheduled_for:
            return None
        if scheduled_for.tzinfo is None:
            timezone_name = _normalize_text(interview.get("timezone")) or "UTC"
            try:
                scheduled_for = scheduled_for.replace(tzinfo=ZoneInfo(timezone_name))
            except ZoneInfoNotFoundError:
                scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
        return scheduled_for.astimezone(timezone.utc)

    def _build_google_calendar_client(self) -> Optional[GoogleServiceAccountCalendarClient]:
        """Build a service-account client, optionally impersonating a Workspace user."""
        service_account_file = os.environ.get(GOOGLE_SERVICE_ACCOUNT_FILE_ENV_VAR, "").strip()
        service_account_base64 = os.environ.get(GOOGLE_SERVICE_ACCOUNT_BASE64_ENV_VAR, "").strip()
        calendar_id = os.environ.get(GOOGLE_CALENDAR_ID_ENV_VAR, "").strip()
        delegated_user = os.environ.get(GOOGLE_DELEGATED_USER_ENV_VAR, "").strip()

        if not calendar_id or (not service_account_file and not service_account_base64):
            return None

        try:
            if service_account_base64:
                return GoogleServiceAccountCalendarClient.from_base64(
                    service_account_base64,
                    calendar_id=calendar_id,
                    default_timezone=os.environ.get(GOOGLE_CALENDAR_TIMEZONE_ENV_VAR, "Europe/Berlin").strip() or "Europe/Berlin",
                    delegated_user=delegated_user,
                )
            return GoogleServiceAccountCalendarClient(
                service_account_file=service_account_file,
                calendar_id=calendar_id,
                default_timezone=os.environ.get(GOOGLE_CALENDAR_TIMEZONE_ENV_VAR, "Europe/Berlin").strip() or "Europe/Berlin",
                delegated_user=delegated_user,
            )
        except GoogleCalendarServiceAccountError as exc:
            raise WebInterfaceError(f"Google Calendar service account configuration is invalid: {exc}") from exc

    @staticmethod
    def _build_ask_mirror_talk_client() -> Optional[AskMirrorTalkClient]:
        """Build the Ask Mirror Talk client from environment configuration."""
        base_url = os.environ.get(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "").strip()
        username = os.environ.get(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "").strip()
        password = os.environ.get(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "").strip()
        if not all([base_url, username, password]):
            return None
        return AskMirrorTalkClient(base_url=base_url, username=username, password=password)

    @staticmethod
    def _build_openai_scheduling_copilot() -> Optional[OpenAISchedulingCopilot]:
        """Build the optional OpenAI scheduling copilot from environment configuration."""
        api_key = os.environ.get(OPENAI_API_KEY_ENV_VAR, "").strip()
        model = os.environ.get(OPENAI_MODEL_ENV_VAR, "").strip() or DEFAULT_OPENAI_MODEL
        if not api_key:
            return None
        timeout_raw = os.environ.get(OPENAI_TIMEOUT_ENV_VAR, "12").strip() or "12"
        try:
            timeout_seconds = max(3, min(30, int(timeout_raw)))
        except ValueError:
            timeout_seconds = 12
        live_enabled_raw = os.environ.get(OPENAI_LIVE_MONTH_SIGNALS_ENABLED_ENV_VAR, "true").strip().lower()
        live_month_signals_enabled = live_enabled_raw not in {"0", "false", "no", "off"}
        live_timeout_raw = os.environ.get(OPENAI_LIVE_MONTH_SIGNALS_TIMEOUT_ENV_VAR, "4").strip() or "4"
        ttl_raw = os.environ.get(OPENAI_LIVE_MONTH_SIGNALS_TTL_ENV_VAR, "21600").strip() or "21600"
        try:
            live_timeout_seconds = max(2, min(12, int(live_timeout_raw)))
        except ValueError:
            live_timeout_seconds = 4
        try:
            live_ttl_seconds = max(300, min(86400, int(ttl_raw)))
        except ValueError:
            live_ttl_seconds = 21600
        return OpenAISchedulingCopilot(
            api_key=api_key,
            model=model,
            timeout_seconds=timeout_seconds,
            live_month_signals_enabled=live_month_signals_enabled,
            live_month_signals_timeout_seconds=live_timeout_seconds,
            live_month_signals_ttl_seconds=live_ttl_seconds,
        )

    def _build_email_manager(self) -> EmailManager:
        """Build an email manager from environment configuration for the hosted dashboard."""
        email_manager = EmailManager()
        email_manager.smtp_server = None
        email_manager.smtp_port = None
        email_manager.username = None
        email_manager.password = None
        email_manager.from_email = None
        email_manager.from_name = None
        email_manager.resend_api_key = None
        resend_api_key = os.environ.get(EMAIL_RESEND_API_KEY_ENV_VAR, "").strip()
        smtp_server = os.environ.get(EMAIL_SMTP_SERVER_ENV_VAR, "").strip()
        smtp_username = os.environ.get(EMAIL_USERNAME_ENV_VAR, "").strip()
        smtp_password = os.environ.get(EMAIL_PASSWORD_ENV_VAR, "").strip()
        from_email = os.environ.get(EMAIL_FROM_ENV_VAR, "").strip()
        from_name = os.environ.get(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast").strip()
        cc_email = os.environ.get(EMAIL_CC_ENV_VAR, "podcast.mirrortalk@gmail.com").strip()
        archive_bcc_email = os.environ.get(EMAIL_ARCHIVE_BCC_ENV_VAR, "").strip()

        if resend_api_key and from_email:
            email_manager.configure_resend(
                api_key=resend_api_key,
                from_email=from_email,
                from_name=from_name,
                cc_email=cc_email,
                bcc_email=archive_bcc_email,
            )
            return email_manager

        if smtp_server and smtp_username and smtp_password and from_email:
            smtp_port_raw = os.environ.get(EMAIL_SMTP_PORT_ENV_VAR, "587").strip() or "587"
            try:
                smtp_port = int(smtp_port_raw)
            except ValueError as exc:
                raise WebInterfaceError("Server email port is invalid.") from exc

            email_manager.configure_smtp(
                smtp_server=smtp_server,
                smtp_port=smtp_port,
                username=smtp_username,
                password=smtp_password,
                from_email=from_email,
                from_name=from_name,
                cc_email=cc_email,
                bcc_email=archive_bcc_email,
            )

        return email_manager

    @staticmethod
    def _template_capable_manager(manager: Any, method_name: str) -> Any:
        """Keep template rendering independent from provider test doubles and adapters."""
        return manager if hasattr(manager, method_name) else EMAIL_TEMPLATE_MANAGER_CLASS()

    @staticmethod
    def _booking_base_url() -> str:
        """Return the configured public booking base URL."""
        configured = os.environ.get(BOOKING_BASE_URL_ENV_VAR, "").strip()
        return configured or "https://go.mirrortalkpodcast.com/book"

    @staticmethod
    def _booking_timezone_name() -> str:
        """Return the configured booking timezone."""
        return os.environ.get(BOOKING_TIMEZONE_ENV_VAR, "Europe/Berlin").strip() or "Europe/Berlin"

    @staticmethod
    def _booking_slot_weekdays() -> tuple[int, ...]:
        """Return weekday numbers for guest booking availability."""
        raw = os.environ.get(BOOKING_SLOT_WEEKDAYS_ENV_VAR, ",".join(BOOKING_DEFAULT_WEEKDAYS)).strip()
        mapping = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
        values = []
        for item in raw.split(","):
            normalized = item.strip().upper()
            if normalized in mapping:
                values.append(mapping[normalized])
        return tuple(values or [mapping[item] for item in BOOKING_DEFAULT_WEEKDAYS])

    @staticmethod
    def _booking_slot_times() -> tuple[str, ...]:
        """Return local times for guest booking availability."""
        raw = os.environ.get(BOOKING_SLOT_TIMES_ENV_VAR, ",".join(BOOKING_DEFAULT_TIMES)).strip()
        values = tuple(item.strip() for item in raw.split(",") if item.strip())
        return values or BOOKING_DEFAULT_TIMES

    @staticmethod
    def _booking_days_ahead() -> int:
        months_raw = os.environ.get(BOOKING_MONTHS_AHEAD_ENV_VAR, "").strip()
        if months_raw:
            try:
                months = max(1, min(12, int(months_raw)))
                return max(14, min(366, months * 31))
            except ValueError:
                return BOOKING_DEFAULT_MONTHS_AHEAD * 31

        raw = os.environ.get(BOOKING_DAYS_AHEAD_ENV_VAR, str(BOOKING_DEFAULT_DAYS_AHEAD)).strip() or str(BOOKING_DEFAULT_DAYS_AHEAD)
        try:
            return max(7, min(120, int(raw)))
        except ValueError:
            return BOOKING_DEFAULT_DAYS_AHEAD

    @staticmethod
    def _booking_months_ahead() -> int:
        raw = os.environ.get(BOOKING_MONTHS_AHEAD_ENV_VAR, "").strip()
        if raw:
            try:
                return max(1, min(12, int(raw)))
            except ValueError:
                return BOOKING_DEFAULT_MONTHS_AHEAD
        days = GuestWebService._booking_days_ahead()
        return max(1, min(12, (days + 30) // 31))

    @staticmethod
    def _booking_min_notice_hours() -> int:
        raw = os.environ.get(BOOKING_MIN_NOTICE_HOURS_ENV_VAR, str(BOOKING_DEFAULT_MIN_NOTICE_HOURS)).strip() or str(BOOKING_DEFAULT_MIN_NOTICE_HOURS)
        try:
            return max(2, min(168, int(raw)))
        except ValueError:
            return BOOKING_DEFAULT_MIN_NOTICE_HOURS

    @staticmethod
    def _booking_buffer_minutes() -> int:
        raw = os.environ.get(BOOKING_BUFFER_MINUTES_ENV_VAR, str(BOOKING_DEFAULT_BUFFER_MINUTES)).strip() or str(BOOKING_DEFAULT_BUFFER_MINUTES)
        try:
            return max(0, min(120, int(raw)))
        except ValueError:
            return BOOKING_DEFAULT_BUFFER_MINUTES

    @staticmethod
    def _booking_duration_minutes() -> int:
        raw = os.environ.get(BOOKING_DURATION_MINUTES_ENV_VAR, str(BOOKING_DEFAULT_DURATION_MINUTES)).strip() or str(BOOKING_DEFAULT_DURATION_MINUTES)
        try:
            return max(30, min(180, int(raw)))
        except ValueError:
            return BOOKING_DEFAULT_DURATION_MINUTES

    @staticmethod
    def _booking_join_url() -> str:
        return os.environ.get(
            BOOKING_JOIN_URL_ENV_VAR,
            "https://riverside.fm/studio/soulful-conversations?t=db1988c6212f0c5f39db",
        ).strip()

    def _ensure_guest_booking_token(self, guest_id: int) -> str:
        """Ensure a guest has a stable booking token."""
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")
        existing_token = _normalize_text(guest.get("booking_token"))
        if existing_token:
            return existing_token

        booking_token = secrets.token_urlsafe(24)
        updated_guest = dict(guest)
        updated_guest["booking_token"] = booking_token
        updated_guest["booking_token_created_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        self.database.update_guest_by_id(guest_id, updated_guest)
        return booking_token

    def _booking_link_for_guest(self, guest_id: int) -> str:
        """Build the public booking link for a guest."""
        booking_token = self._ensure_guest_booking_token(guest_id)
        separator = "&" if "?" in self._booking_base_url() else "?"
        return f"{self._booking_base_url()}{separator}token={booking_token}"

    def _send_intake_confirmation_email(self, guest: Dict[str, Any]) -> None:
        """Best-effort confirmation email for public intake submissions."""
        guest_email = _normalize_text(guest.get("email"))
        if not guest_email:
            return

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            return

        guest_name = _normalize_text(guest.get("full_name")) or "there"
        applications = self.database.list_guest_applications(int(guest["id"])) if guest.get("id") else []
        effect_id = applications[0]["id"] if applications else guest.get("id") or guest_email
        template_manager = self._template_capable_manager(email_manager, "get_intake_confirmation_template")
        template = template_manager.get_intake_confirmation_template(guest_name)
        self._queue_approved_email(
            email_type="intake_confirmation", sent_to=guest_email,
            subject=template["subject"], body=template["body"],
            idempotency_key=f"intake_confirmation:{effect_id}",
            correlation_id=f"guest:{guest.get('id') or effect_id}",
            attachments=[{"filename": "mirror-talk-application.pdf",
                          "content": build_intake_receipt_pdf(guest)}],
            cc_recipients=self._representative_cc_recipients(guest, email_type="intake_confirmation"),
        )

    def _send_guest_self_application_request_email(
        self,
        guest_name: str,
        guest_email: str,
        intake_url: str,
        agency_name: str = "",
        agency_email: str = "",
    ) -> None:
        """Best-effort email asking a referred guest to complete their own intake."""
        if not guest_email:
            return
        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            return
        template_manager = self._template_capable_manager(email_manager, "get_personal_application_request_template")
        template = template_manager.get_personal_application_request_template(
            guest_name, intake_url, agency_name
        )
        self._queue_approved_email(
            email_type="personal_application_request", sent_to=guest_email,
            subject=template["subject"], body=template["body"],
            idempotency_key=f"personal_application_request:{guest_email}:{intake_url}",
            cc_recipients=[agency_email] if _is_valid_email_address(agency_email) else [],
        )

    def resend_guest_personal_application_email(self, guest_id: int) -> Dict[str, Any]:
        """Resend the guest-owned intake invitation for an agency referral."""
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")
        if _normalize_text(guest.get("original_file_name")) != AGENCY_REFERRAL_SOURCE_NAME:
            raise WebInterfaceError("This guest was not created through an agency referral.")

        original_data = _parse_original_data(guest.get("original_data"))
        guest_name = _normalize_text(original_data.get("represented_guest_name")) or _normalize_text(guest.get("full_name"))
        guest_email = _normalize_text(original_data.get("represented_guest_email")) or _normalize_text(guest.get("email"))
        agency_name = _normalize_text(original_data.get("agency_name"))
        agency_email = _normalize_text(original_data.get("agency_email"))

        if not guest_email:
            raise WebInterfaceError("This referral does not have a guest email yet.")

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        intake_url = self._public_intake_link(guest_name, guest_email)
        template_manager = self._template_capable_manager(email_manager, "get_personal_application_request_template")
        template = template_manager.get_personal_application_request_template(
            guest_name, intake_url, agency_name
        )
        self._queue_approved_email(
            email_type="personal_application_request", sent_to=guest_email,
            subject=template["subject"], body=template["body"],
            idempotency_key=f"personal_application_resend:{guest_id}:{secrets.token_hex(8)}",
            correlation_id=f"guest:{guest_id}",
            cc_recipients=[agency_email] if _is_valid_email_address(agency_email) else [],
        )

        refreshed = self.database.get_guest_by_id(guest_id)
        if not refreshed:
            raise WebInterfaceError("Guest not found after sending the email.")
        return serialize_guest(refreshed)

    def resend_guest_booking_link(self, guest_id: int) -> Dict[str, Any]:
        """Resend a guest's personal booking link from the dashboard."""
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")

        guest_email = _normalize_text(guest.get("email"))
        if not guest_email:
            raise WebInterfaceError("Add the guest's email first so Mirror Talk can resend their booking link.")

        email_status = _normalize_text(guest.get("email_status")).lower()
        if email_status != "accepted":
            raise WebInterfaceError("Only accepted guests can receive a booking link.")

        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            raise WebInterfaceError("Dashboard email is not configured on the server.")

        guest_name = _normalize_text(guest.get("full_name")) or "there"
        booking_url = self._booking_link_for_guest(guest_id)
        template_manager = self._template_capable_manager(email_manager, "get_booking_link_template")
        template = template_manager.get_booking_link_template(guest_name, booking_url)
        self._queue_approved_email(
            email_type="booking_link", sent_to=guest_email,
            subject=template["subject"], body=template["body"],
            idempotency_key=f"booking_link_resend:{guest_id}:{secrets.token_hex(8)}",
            correlation_id=f"guest:{guest_id}",
            cc_recipients=self._representative_cc_recipients(guest, email_type="booking_link"),
        )

        refreshed = self.database.get_guest_by_id(guest_id)
        if not refreshed:
            raise WebInterfaceError("Guest not found after sending the email.")
        return serialize_guest(refreshed)

    def _send_booking_confirmation_email(
        self, guest: Dict[str, Any], interview: Dict[str, Any], *, queue_only: bool = False
    ) -> Dict[str, str]:
        """Send or durably queue a booking confirmation, returning guest-safe delivery state."""
        guest_email = _normalize_text(guest.get("email")) or _normalize_text(interview.get("guest_email"))
        scheduled_for = self._parse_datetime(interview.get("scheduled_for"))
        if not guest_email or not scheduled_for:
            missing = "guest email address" if not guest_email else "scheduled interview time"
            self.database.log_interview_email(
                interview_id=int(interview["id"]),
                email_type="booking_confirmation",
                sent_to=guest_email or "(missing guest email)",
                status="unavailable",
                notes=f"Booking confirmation could not enter the delivery pipeline: missing {missing}.",
            )
            return {
                "status": "unavailable",
                "message": "We could not prepare the confirmation email. Mirror Talk has been notified and will follow up directly.",
            }

        email_manager = self._build_email_manager()
        guest_name = _normalize_text(guest.get("full_name") or guest.get("name")) or "there"
        timezone_label = self._guest_facing_timezone(interview)
        join_url = _normalize_text(interview.get("join_url")) or self._booking_join_url()
        personalization = self._email_personalization(email_manager, guest)
        cc_recipients = self._representative_cc_recipients(
            guest, email_type="booking_confirmation"
        )
        confirmation_kwargs = {"personalization": personalization} if personalization else {}
        template = email_manager.get_booking_confirmation_template(
            guest_name, scheduled_for, timezone_label, join_url, **confirmation_kwargs
        )
        invite_attachment = {
            "filename": "mirror-talk-booking.ics",
            "content": email_manager.build_calendar_invite(
                guest_name=guest_name,
                scheduled_for=scheduled_for,
                timezone_label=timezone_label,
                join_url=join_url,
            ),
        }

        idempotency_key = f"booking_confirmation:{interview.get('id')}:{scheduled_for.isoformat()}"
        attachments_json = json.dumps(
            [
                {
                    "filename": invite_attachment["filename"],
                    "content_b64": b64encode(bytes(invite_attachment["content"])).decode("ascii"),
                }
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        next_attempt_at = datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
        provider = "resend" if email_manager.resend_api_key else "smtp"
        outbox_id = self.database.enqueue_email_outbox(
            interview_id=int(interview["id"]),
            email_type="booking_confirmation",
            sent_to=guest_email,
            subject=template["subject"],
            body=template["body"],
            attachments_json=attachments_json,
            provider=provider,
            max_attempts=BOOKING_CONFIRMATION_OUTBOX_MAX_ATTEMPTS,
            next_attempt_at=next_attempt_at,
            status="pending",
            idempotency_key=idempotency_key,
            correlation_id=f"interview:{interview['id']}",
            cc_recipients=cc_recipients,
        )
        self.database.log_interview_email(
            interview_id=int(interview["id"]),
            email_type="booking_confirmation",
            sent_to=guest_email,
            status="queued",
            provider=provider,
            notes=f"{template['subject']} | outbox:{outbox_id}",
        )
        if email_manager.is_configured() and not queue_only:
            self.process_pending_email_outbox(
                limit=1, worker_id=f"booking-{secrets.token_hex(6)}", outbox_id=outbox_id
            )
        queued = self.database.get_email_outbox_by_id(outbox_id) or {}
        accepted = queued.get("status") == "sent"
        return {
            "status": "sent" if accepted else "queued",
            "message": (
                "Your confirmation email and calendar invite have been accepted for delivery."
                if accepted else
                "Your booking is confirmed. We are preparing your confirmation email and calendar invite now."
            ),
        }

    def process_pending_email_outbox(
        self,
        *,
        limit: int = 10,
        worker_id: str = "",
        outbox_id: Optional[int] = None,
        record_idle: bool = True,
    ) -> Dict[str, int]:
        """Retry queued emails and deliver any whose next attempt is due.

        Background polling passes ``record_idle=False`` so an empty 30-second
        cycle does not create an automation-run row every time.
        """
        worker_id = worker_id or f"manual-{secrets.token_hex(6)}"
        email_manager = self._build_email_manager()
        if not email_manager.is_configured():
            result = {"checked": 0, "sent": 0, "retrying": 0, "failed": 0}
            if record_idle:
                run_id = self.database.start_automation_run("email_outbox", worker_id=worker_id)
                self.database.finish_automation_run(run_id, status="skipped", details={"reason": "email_not_configured"})
            return result

        recovered = {"sent": 0, "queued": 0, "unavailable": 0}
        for interview in ([] if outbox_id is not None else self.database.list_public_bookings_missing_confirmation(limit=limit)):
            guest = self.database.get_guest_by_id(int(interview["guest_id"])) if interview.get("guest_id") else {}
            delivery = self._send_booking_confirmation_email(guest or {}, interview, queue_only=True)
            status = _normalize_text(delivery.get("status")) or "unavailable"
            recovered[status] = recovered.get(status, 0) + 1

        due_entries = (
            self.database.claim_email_outbox_by_id(outbox_id, worker_id=worker_id)
            if outbox_id is not None else
            self.database.claim_due_email_outbox(worker_id=worker_id, limit=limit)
        )
        results = {
            "checked": len(due_entries), "sent": 0, "retrying": 0, "failed": 0, "cancelled": 0,
            "recovered_sent": recovered["sent"], "recovered_queued": recovered["queued"],
            "recovered_unavailable": recovered["unavailable"],
        }
        if not record_idle and not due_entries and not any(recovered.values()):
            return results
        run_id = self.database.start_automation_run("email_outbox", worker_id=worker_id)

        for entry in due_entries:
            if _normalize_text(entry.get("email_type")) == "episode_release_heads_up":
                correlation_id = _normalize_text(entry.get("correlation_id"))
                episode_id_text = correlation_id.removeprefix("episode:") if correlation_id.startswith("episode:") else ""
                episode = self.database.get_episode_by_id(int(episode_id_text)) if episode_id_text.isdigit() else None
                idempotency_key = _normalize_text(entry.get("idempotency_key"))
                release_key_prefix = f"episode_release_heads_up:{episode_id_text}:"
                approved_release_date = (
                    idempotency_key.removeprefix(release_key_prefix)
                    if idempotency_key.startswith(release_key_prefix)
                    else ""
                )
                stale_reason = ""
                if not episode:
                    stale_reason = "Episode no longer exists."
                elif _normalize_text(episode.get("release_status")).lower() != "scheduled":
                    stale_reason = "Episode is no longer scheduled."
                elif _normalize_text(episode.get("release_date")) != approved_release_date:
                    stale_reason = "Release date changed after approval."
                elif _normalize_text(episode.get("guest_email")).casefold() != _normalize_text(entry.get("sent_to")).casefold():
                    stale_reason = "Guest email changed after approval."
                if stale_reason:
                    self.database.cancel_claimed_email_outbox(
                        int(entry["id"]), worker_id=worker_id, reason=stale_reason
                    )
                    results["cancelled"] += 1
                    continue
            if _normalize_text(entry.get("email_type")) == "partner_outreach":
                block_reason = self.partner_intelligence.outreach_send_block_reason(int(entry["id"]))
                if block_reason:
                    self.database.cancel_claimed_email_outbox(
                        int(entry["id"]), worker_id=worker_id, reason=block_reason
                    )
                    results["cancelled"] += 1
                    continue
            attachments_payload = []
            raw_attachments = entry.get("attachments_json") or ""
            if raw_attachments:
                try:
                    decoded_attachments = json.loads(raw_attachments)
                except (TypeError, ValueError):
                    decoded_attachments = []
                for attachment in decoded_attachments if isinstance(decoded_attachments, list) else []:
                    content_b64 = _normalize_text(attachment.get("content_b64"))
                    filename = _normalize_text(attachment.get("filename"))
                    if not content_b64 or not filename:
                        continue
                    attachments_payload.append(
                        {
                            "filename": filename,
                            "content": b64decode(content_b64),
                        }
                    )

            try:
                cc_recipients = []
                if entry.get("cc_json"):
                    try:
                        decoded_cc = json.loads(entry["cc_json"])
                        if isinstance(decoded_cc, list):
                            cc_recipients = [_normalize_text(item) for item in decoded_cc if _normalize_text(item)]
                    except (TypeError, ValueError):
                        cc_recipients = []
                send_options: Dict[str, Any] = {
                    "idempotency_key": _normalize_text(entry.get("idempotency_key"))
                }
                if attachments_payload:
                    send_options["attachments"] = attachments_payload
                if cc_recipients:
                    send_options["cc_emails"] = cc_recipients
                if _normalize_text(entry.get("email_type")) == "partner_outreach":
                    partner_html = self.partner_intelligence.outreach_html(
                        int(entry["id"]), _normalize_text(entry.get("body"))
                    )
                    if partner_html:
                        send_options["html_body"] = partner_html
                    partner_headers = dict(
                        self.partner_intelligence.outreach_headers(int(entry["id"])) or {}
                    )
                    partner_reply_to = _normalize_text(partner_headers.pop("Reply-To", ""))
                    if partner_reply_to:
                        send_options["reply_to"] = [partner_reply_to]
                    if partner_headers:
                        send_options["extra_headers"] = partner_headers
                sent = email_manager.send_email(
                    _normalize_text(entry.get("sent_to")),
                    _normalize_text(entry.get("subject")),
                    _normalize_text(entry.get("body")),
                    **send_options,
                )
            except Exception as exc:
                sent = False
                error_detail = str(exc).strip() or exc.__class__.__name__
            else:
                error_detail = _normalize_text(getattr(email_manager, "last_error", ""))

            attempts = int(entry.get("attempts") or 0) + 1
            max_attempts = int(entry.get("max_attempts") or BOOKING_CONFIRMATION_OUTBOX_MAX_ATTEMPTS)

            if sent:
                self.database.mark_email_outbox_sent(
                    int(entry["id"]), worker_id=worker_id,
                    provider_message_id=_normalize_text(getattr(email_manager, "last_provider_message_id", "")),
                )
                provider = "resend" if email_manager.resend_api_key else "smtp"
                if entry.get("interview_id"):
                    self.database.log_interview_email(
                        interview_id=int(entry["interview_id"]),
                        email_type=_normalize_text(entry.get("email_type")) or "booking_confirmation",
                        sent_to=_normalize_text(entry.get("sent_to")),
                        status="sent",
                        provider=provider,
                        notes=_normalize_text(entry.get("subject")),
                    )
                results["sent"] += 1
                continue

            if attempts >= max_attempts:
                self.database.mark_email_outbox_retry(
                    int(entry["id"]),
                    attempts=attempts,
                    next_attempt_at=(
                        datetime.now(timezone.utc) + timedelta(minutes=BOOKING_CONFIRMATION_OUTBOX_RETRY_DELAY_MINUTES)
                    ).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S"),
                    last_error=error_detail,
                    status="dead_letter",
                    worker_id=worker_id,
                )
                results["failed"] += 1
            else:
                delay_minutes = min(
                    360,
                    BOOKING_CONFIRMATION_OUTBOX_RETRY_DELAY_MINUTES * (2 ** max(0, attempts - 1)),
                )
                self.database.mark_email_outbox_retry(
                    int(entry["id"]),
                    attempts=attempts,
                    next_attempt_at=(
                        datetime.now(timezone.utc) + timedelta(minutes=delay_minutes)
                    ).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S"),
                    last_error=error_detail,
                    status="retrying",
                    worker_id=worker_id,
                )
                results["retrying"] += 1

        self.database.finish_automation_run(
            run_id,
            status="completed" if not results["failed"] else "completed_with_failures",
            checked=results["checked"],
            succeeded=results["sent"],
            failed=results["failed"],
            details=results,
        )
        return results

    # ==================== AI Assistant Features ====================

    def _get_ai_assistant(self) -> Optional[AIAssistant]:
        """Get AI assistant instance if available and configured."""
        if not AI_ASSISTANT_AVAILABLE or AIAssistant is None:
            return None
        
        api_key = os.getenv("OPENAI_API_KEY") or os.getenv(OPENAI_API_KEY_ENV_VAR)
        if not api_key:
            return None
        
        model = os.getenv(OPENAI_MODEL_ENV_VAR, "").strip() or DEFAULT_OPENAI_MODEL
        return AIAssistant(api_key=api_key, model=model)

    def _get_apollo_client(self) -> Optional[ApolloClient]:
        """Return a server-side Apollo client without exposing its credential."""
        if os.environ.get("APOLLO_LIVE_ENRICHMENT_ENABLED", "false").strip().lower() != "true":
            return None
        api_key = os.environ.get("APOLLO_API_KEY", "").strip()
        if not api_key:
            return None
        base_url = os.environ.get("APOLLO_API_BASE_URL", "https://api.apollo.io/api/v1").strip()
        try:
            timeout = float(os.environ.get("APOLLO_API_TIMEOUT_SECONDS", "12") or "12")
        except ValueError:
            timeout = 12.0
        return ApolloClient(api_key=api_key, base_url=base_url, timeout_seconds=max(1.0, min(timeout, 30.0)))

    def generate_ai_email_draft(
        self, guest_id: int, email_type: str, custom_note: str = "", actor: str = "operator"
    ) -> Dict[str, Any]:
        """Generate AI-powered email draft for acceptance/rejection."""
        ai_assistant = self._get_ai_assistant()
        if not ai_assistant:
            raise WebInterfaceError("AI features are not available. Please configure OPENAI_API_KEY.")
        
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")
        
        email_type_normalized = _normalize_text(email_type).lower()
        cache_settings = {"email_type": email_type_normalized, "custom_note": _normalize_text(custom_note)}
        fingerprint = hashlib.sha256(AIAssistant._guest_context(guest).encode("utf-8")).hexdigest()
        cached = self.database.get_guest_ai_artifact(
            guest_id, artifact_type="email_draft", input_fingerprint=fingerprint,
            settings=cache_settings, model=ai_assistant.model,
        )
        if cached and isinstance(cached.get("payload"), dict):
            return {**cached["payload"], "artifact_id": cached["id"], "cached": True, "saved_at": cached["updated_at"]}
        
        try:
            if email_type_normalized == "acceptance":
                draft = ai_assistant.generate_acceptance_email(guest, custom_message=custom_note if custom_note else None)
            elif email_type_normalized == "rejection":
                draft = ai_assistant.generate_rejection_email(guest, custom_message=custom_note if custom_note else None)
            else:
                raise WebInterfaceError("Email type must be 'acceptance' or 'rejection'.")
            
            if not draft:
                raise WebInterfaceError("AI email generation failed. Please try again.")
            
            # Generate subject line
            guest_name = _normalize_text(guest.get("full_name")) or "there"
            subject = ai_assistant.suggest_email_subject(email_type_normalized, guest_name)
            
            result = {
                "guest_id": guest_id,
                "email_type": email_type_normalized,
                "subject": subject,
                "body": draft,
                "guest_name": guest_name
            }
            saved = self.database.save_guest_ai_artifact(
                guest_id, artifact_type="email_draft", title=f"{email_type_normalized.title()} email draft",
                payload=result, input_fingerprint=fingerprint, settings=cache_settings,
                model=ai_assistant.model, actor=actor,
            )
            return {**result, "artifact_id": saved["id"], "cached": False, "saved_at": saved["updated_at"]}
        
        except Exception as exc:
            error_msg = str(exc).strip()
            raise WebInterfaceError(f"AI email generation error: {error_msg}") from exc

    def generate_interview_questions(
        self, guest_id: int, num_questions: int = 10, actor: str = "operator"
    ) -> Dict[str, Any]:
        """Generate AI-powered personalized interview questions."""
        ai_assistant = self._get_ai_assistant()
        if not ai_assistant:
            raise WebInterfaceError("AI features are not available. Please configure OPENAI_API_KEY.")
        
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")
        cache_settings = {"num_questions": int(num_questions)}
        fingerprint = hashlib.sha256(AIAssistant._guest_context(guest).encode("utf-8")).hexdigest()
        cached = self.database.get_guest_ai_artifact(
            guest_id, artifact_type="interview_questions", input_fingerprint=fingerprint,
            settings=cache_settings, model=ai_assistant.model,
        )
        if cached and isinstance(cached.get("payload"), dict):
            return {**cached["payload"], "artifact_id": cached["id"], "cached": True, "saved_at": cached["updated_at"]}
        
        try:
            questions = ai_assistant.generate_interview_questions(guest, num_questions=num_questions)
            
            if not questions:
                raise WebInterfaceError("AI question generation failed. Please try again.")
            
            result = {
                "guest_id": guest_id,
                "guest_name": _normalize_text(guest.get("full_name")) or "Unknown",
                "num_questions": len(questions),
                "questions": questions
            }
            saved = self.database.save_guest_ai_artifact(
                guest_id, artifact_type="interview_questions", title="Interview questions",
                payload=result, input_fingerprint=fingerprint, settings=cache_settings,
                model=ai_assistant.model, actor=actor,
            )
            return {**result, "artifact_id": saved["id"], "cached": False, "saved_at": saved["updated_at"]}
        
        except Exception as exc:
            error_msg = str(exc).strip()
            raise WebInterfaceError(f"AI question generation error: {error_msg}") from exc

    def generate_interview_manuscript(
        self,
        guest_id: int,
        settings: Optional[Dict[str, str]] = None,
        actor: str = "operator",
    ) -> Dict[str, Any]:
        """Generate a complete editorial manuscript from approved guest context."""
        ai_assistant = self._get_ai_assistant()
        if not ai_assistant:
            raise WebInterfaceError("AI features are not available. Please configure OPENAI_API_KEY.")
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")
        effective_settings = {
            "conversation_depth": (settings or {}).get("conversation_depth", "balanced"),
            "guest_type": (settings or {}).get("guest_type", "automatic"),
            "emotional_sensitivity": (settings or {}).get("emotional_sensitivity", "normal"),
            "technical_complexity": (settings or {}).get("technical_complexity", "general_audience"),
            "primary_emphasis": (settings or {}).get("primary_emphasis", "automatic"),
            "research_mode": (settings or {}).get("research_mode", "application_and_saved_research"),
        }
        fingerprint_payload = {
            "guest_context": AIAssistant._guest_context(guest),
            "research": None if effective_settings["research_mode"] == "application_only" else guest.get("guest_research"),
        }
        fingerprint = hashlib.sha256(
            json.dumps(fingerprint_payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        cached = self.database.get_guest_ai_artifact(
            guest_id,
            artifact_type="interview_manuscript",
            input_fingerprint=fingerprint,
            settings=effective_settings,
            model=ai_assistant.model,
        )
        if cached and isinstance(cached.get("payload"), dict):
            return {
                "guest_id": guest_id,
                "guest_name": _normalize_text(guest.get("full_name")) or "Unknown",
                "manuscript": cached["payload"],
                "artifact_id": cached["id"],
                "cached": True,
                "saved_at": cached["updated_at"],
            }
        try:
            manuscript = ai_assistant.generate_interview_manuscript(guest, settings=effective_settings)
            if not manuscript:
                detail = ai_assistant.last_error or "No manuscript was returned"
                raise WebInterfaceError(f"AI manuscript generation failed: {detail}. Please try again.")
            saved = self.database.save_guest_ai_artifact(
                guest_id,
                artifact_type="interview_manuscript",
                title=f"Interview manuscript for {_normalize_text(guest.get('full_name')) or 'Unknown'}",
                payload=manuscript,
                input_fingerprint=fingerprint,
                settings=effective_settings,
                model=ai_assistant.model,
                actor=actor,
            )
            return {
                "guest_id": guest_id,
                "guest_name": _normalize_text(guest.get("full_name")) or "Unknown",
                "manuscript": manuscript,
                "artifact_id": saved["id"],
                "cached": False,
                "saved_at": saved["updated_at"],
            }
        except WebInterfaceError:
            raise
        except Exception as exc:
            raise WebInterfaceError("AI manuscript generation failed. Please try again.") from exc

    def delete_guest_ai_artifact(self, guest_id: int, artifact_id: int, *, actor: str) -> Dict[str, Any]:
        if not self.database.get_guest_by_id(guest_id):
            raise WebInterfaceError("Guest not found.")
        if not self.database.delete_guest_ai_artifact(guest_id, artifact_id, actor=actor):
            raise WebInterfaceError("Saved AI artifact not found.")
        return {"deleted": True, "artifact_id": artifact_id, "guest_id": guest_id}

    def delete_guest_ai_category(self, guest_id: int, category: str, *, actor: str) -> Dict[str, Any]:
        if not self.database.get_guest_by_id(guest_id):
            raise WebInterfaceError("Guest not found.")
        allowed = {"research", "analysis", "manuscripts", "questions", "email_drafts", "all"}
        if category not in allowed:
            raise WebInterfaceError("Invalid AI data category.")
        deleted = self.database.delete_guest_ai_category(guest_id, category, actor=actor)
        return {"deleted": True, "category": category, "records_deleted": deleted, "guest_id": guest_id}

    def analyze_guest_with_ai(self, guest_id: int) -> Dict[str, Any]:
        """Get AI-powered deep analysis of a guest."""
        ai_assistant = self._get_ai_assistant()
        if not ai_assistant:
            raise WebInterfaceError("AI features are not available. Please configure OPENAI_API_KEY.")
        
        guest = self.database.get_guest_by_id(guest_id)
        if not guest:
            raise WebInterfaceError("Guest not found.")

        application_context = AIAssistant._guest_context(guest)
        fingerprint = hashlib.sha256(application_context.encode("utf-8")).hexdigest()
        cached = self.database.get_guest_ai_analysis(
            guest_id, input_fingerprint=fingerprint, model=ai_assistant.model
        )
        if cached:
            return {
                "guest_id": guest_id,
                "guest_name": _normalize_text(guest.get("full_name")) or "Unknown",
                "analysis": cached["analysis"],
                "cached": True,
                "analyzed_at": cached["created_at"],
            }
        
        try:
            analysis = ai_assistant.research_guest_from_text(guest)
            
            if not analysis:
                detail = ai_assistant.last_error or "No analysis was returned"
                raise WebInterfaceError(f"AI analysis failed: {detail}. Please try again.")

            self.database.save_guest_ai_analysis(
                guest_id,
                analysis=analysis,
                input_fingerprint=fingerprint,
                model=ai_assistant.model,
            )
            
            return {
                "guest_id": guest_id,
                "guest_name": _normalize_text(guest.get("full_name")) or "Unknown",
                "analysis": analysis,
                "cached": False,
                "analyzed_at": analysis.get("analyzed_at"),
            }
        
        except Exception as exc:
            error_msg = str(exc).strip()
            raise WebInterfaceError(f"AI analysis error: {error_msg}") from exc

    def list_guests_needing_followup(self, days_threshold: int = 7) -> Dict[str, Any]:
        """List guests who need follow-up emails."""
        if not AI_ASSISTANT_AVAILABLE or FollowUpManager is None:
            raise WebInterfaceError("AI features are not available.")
        
        try:
            followup_mgr = FollowUpManager(str(self.db_path))
            guests_list = followup_mgr.get_guests_needing_follow_up(days_threshold)
            
            return {
                "days_threshold": days_threshold,
                "count": len(guests_list),
                "guests": [serialize_guest(g) for g in guests_list]
            }
        
        except Exception as exc:
            error_msg = str(exc).strip()
            raise WebInterfaceError(f"Follow-up check error: {error_msg}") from exc

    def get_ai_status(self) -> Dict[str, Any]:
        """Check if AI features are available and configured."""
        ai_assistant = self._get_ai_assistant()
        
        return {
            "available": AI_ASSISTANT_AVAILABLE,
            "configured": ai_assistant is not None,
            "model": (os.getenv(OPENAI_MODEL_ENV_VAR, "").strip() or DEFAULT_OPENAI_MODEL) if ai_assistant else None
        }


class GuestWebRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler for the direct web interface."""

    service: GuestWebService
    _session_signer: SessionSigner
    _login_limiter: LoginRateLimiter
    _recovery_limiter: LoginRateLimiter
    _public_write_limiter: SlidingWindowLimiter

    def end_headers(self) -> None:
        """Apply browser protections consistently to every response."""
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        csp = getattr(self, "_custom_content_security_policy", "") or (
            "default-src 'self'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'; "
            "img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'"
        )
        self.send_header("Content-Security-Policy", csp)
        self._custom_content_security_policy = ""
        if self._request_is_secure():
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        super().end_headers()

    def do_OPTIONS(self) -> None:  # noqa: N802
        origin = self.headers.get("Origin")
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers(origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Api-Token, X-CSRF-Token")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def _legacy_public_redirect_target(self, request_path: str) -> str:
        """Return the canonical URL for legacy-host browser links, or empty."""
        public_url = os.environ.get(PUBLIC_URL_ENV_VAR, "").strip().rstrip("/")
        if not public_url:
            return ""
        try:
            public_parts = urlsplit(public_url)
        except ValueError:
            return ""
        if public_parts.scheme not in {"http", "https"} or not public_parts.netloc:
            return ""
        host_header = str(
            self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or ""
        ).split(",", 1)[0].strip().lower()
        host_name = host_header.split(":", 1)[0]
        if host_name != LEGACY_PUBLIC_HOST or public_parts.netloc.lower() == host_header:
            return ""
        if request_path in {"/healthz", "/readyz"}:
            return ""
        if request_path.startswith(("/api/", "/media/")):
            return ""
        target_path = self.path if self.path.startswith("/") else f"/{self.path}"
        return f"{public_url}{target_path}"

    def _redirect_legacy_public_request(self, request_path: str) -> bool:
        target = self._legacy_public_redirect_target(request_path)
        if not target:
            return False
        self.send_response(HTTPStatus.MOVED_PERMANENTLY)
        self.send_header("Location", target)
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return True

    def do_HEAD(self) -> None:  # noqa: N802
        request_path = urlsplit(self.path).path
        if self._redirect_legacy_public_request(request_path):
            return
        if request_path.startswith("/static/"):
            self._serve_static(
                request_path.removeprefix("/static/"), head_only=True,
            )
            return
        if request_path.startswith("/media/"):
            self._serve_social_media(request_path, head_only=True)
            return
        if request_path == "/healthz":
            body = b'{"status": "ok", "service": "guest-processing"}'
            self.send_response(HTTPStatus.OK)
            self._send_cors_headers(self.headers.get("Origin"))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return
        self.send_response(HTTPStatus.NOT_FOUND)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        request_path = urlsplit(self.path).path
        if self._redirect_legacy_public_request(request_path):
            return

        if request_path.startswith("/media/"):
            self._serve_social_media(request_path)
            return

        if request_path == "/healthz":
            self._send_json(HTTPStatus.OK, {"status": "ok", "service": "guest-processing"})
            return

        if request_path == "/readyz":
            try:
                report = build_integrity_report(self.service.db_path)
                ready = is_database_ready(report)
            except Exception as exc:
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"status": "not_ready", "error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK if ready else HTTPStatus.SERVICE_UNAVAILABLE,
                {"status": "ready" if ready else "not_ready", "integrity": report},
            )
            return

        if request_path == "/api/analytics-connectors/google/callback":
            query = self._query_params(self.path)
            if query.get("error"):
                self._redirect("/insights?connector=denied")
                return
            try:
                connected = self.service.complete_google_analytics_connection(
                    state=query.get("state", ""),
                    code=query.get("code", ""),
                    origin=self._current_service_origin(),
                )
            except AnalyticsConnectorError:
                logger.warning("Google analytics OAuth callback could not be completed")
                self._redirect("/insights?connector=failed")
                return
            try:
                self.service.sync_google_analytics(
                    actor="google-oauth-connect", force=True,
                    connection_id=int(connected["connection_id"]),
                )
            except AnalyticsConnectorError:
                logger.warning("Initial Google analytics synchronization needs attention")
            self._redirect("/insights?connector=connected")
            return

        if request_path.startswith("/l/"):
            parts = [part for part in request_path.split("/") if part]
            if len(parts) >= 3 and parts[0] == "l":
                try:
                    episode_id = int(parts[1])
                except (TypeError, ValueError):
                    episode_id = 0
                platform = _normalize_text(parts[2]).lower()
                if episode_id > 0 and platform:
                    params = {
                        "episode": episode_id,
                        "platform": platform,
                        "campaign": f"amplify_episode_{episode_id}",
                        "landing": "1",
                    }
                    cta_arm = _normalize_text(self._query_params(self.path).get("cta_arm")).lower()
                    if cta_arm in {"listen_only", "subscribe_alerts"}:
                        params["cta_arm"] = cta_arm
                    self._redirect("/r/amplify?" + urlencode(params))
                    return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Invalid amplification link"})
            return

        if request_path == "/newsletter/confirm":
            token = (self._query_params(self.path).get("token") or "").strip()
            html_body = (
                '<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Confirm subscription</title>'
                '<style>body{margin:0;background:#f4efe9;color:#241b18;font-family:Arial,sans-serif}'
                'main{max-width:560px;margin:48px auto;padding:32px;background:#fffaf3;border-radius:18px}'
                'button{background:#b53b0b;color:#fff;border:0;border-radius:999px;padding:12px 22px;font-weight:700}</style>'
                '</head><body><main><h1>Confirm your Mirror Talk newsletter subscription</h1>'
                '<p>Click below to confirm that you want to receive Mirror Talk updates by email.</p>'
                '<form method="post" action="/newsletter/confirm">'
                f'<input type="hidden" name="token" value="{html_escape(token)}">'
                '<button type="submit">Confirm subscription</button></form></main></body></html>'
            )
            self._send_html(HTTPStatus.OK, html_body)
            return

        if request_path == "/newsletter/unsubscribe":
            token = (self._query_params(self.path).get("token") or "").strip()
            try:
                preview = self.service.newsletter.unsubscribe_preview(token)
            except NewsletterError as exc:
                self._send_html(
                    HTTPStatus.BAD_REQUEST,
                    self._newsletter_unsubscribe_html(error=str(exc)),
                )
                return
            self._send_html(
                HTTPStatus.OK,
                self._newsletter_unsubscribe_html(token=token, preview=preview),
            )
            return

        if request_path.startswith("/listen/"):
            episode_text = request_path[len("/listen/"):].strip("/")
            if not episode_text.isdigit():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Episode not found"})
                return
            episode_id = int(episode_text)
            record = self.service.content_amplification.public_episode_record(episode_id)
            if not record:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Episode not found"})
                return
            query = self._query_params(self.path)
            visitor_hash, new_cookie, is_bot = self._visitor_context()
            try:
                self.service.funnel.record_landing_view(
                    episode_id=episode_id,
                    platform=_normalize_text(query.get("utm_source"))[:40] or "direct",
                    campaign=_normalize_text(query.get("utm_campaign"))[:120],
                    visitor_hash=visitor_hash,
                    is_bot=is_bot,
                )
            except Exception:
                logger.exception("Landing view could not be recorded")
            listen_cta_arm = _normalize_text(query.get("cta_arm")).lower()
            if listen_cta_arm not in {"listen_only", "subscribe_alerts"}:
                listen_cta_arm = ""
            try:
                episode_url = self.service.content_amplification.canonical_episode_destination(record)
            except Exception:
                episode_url = self.service.content_amplification.episode_destination(record)
            html_payload = render_listen_page(
                record,
                platform_links=self.service.funnel.platform_links(),
                subscribed=_normalize_text(query.get("subscribed")) == "1",
                cta_arm=listen_cta_arm,
                campaign=_normalize_text(query.get("utm_campaign"))[:120],
                episode_url=episode_url,
                share_url=f"{self.service._public_base_url()}/listen/{episode_id}",
                source_platform=_normalize_text(query.get("utm_source"))[:40],
            )
            self._send_html(
                HTTPStatus.OK, html_payload, visitor_cookie=new_cookie,
                content_security_policy=LISTEN_PAGE_CSP,
            )
            return

        if request_path == "/go":
            query = self._query_params(self.path)
            event = _normalize_text(query.get("event")).lower()
            try:
                episode_id = int(query.get("episode", "0"))
            except (TypeError, ValueError):
                episode_id = 0
            if event not in {
                "listen_click", "follow_click", "subscribe_click", "player_play", "share_click",
            } or episode_id <= 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid funnel link"})
                return
            record = self.service.content_amplification.episode_record(episode_id)
            if not record:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Episode not found"})
                return
            platform = _normalize_text(query.get("platform")).lower()[:40] or "landing"
            target = _normalize_text(query.get("target")).lower()[:80]
            campaign = _normalize_text(query.get("campaign"))[:120] or f"amplify_episode_{episode_id}"
            visitor_hash, new_cookie, is_bot = self._visitor_context()
            try:
                self.service.funnel.record_action(
                    event_type=event, episode_id=episode_id, platform=platform,
                    campaign=campaign, target=target, visitor_hash=visitor_hash,
                    is_bot=is_bot,
                )
            except Exception:
                logger.exception("Funnel action could not be recorded")
            if _normalize_text(query.get("respond")).lower() == "json":
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            destination = ""
            if event == "listen_click":
                destination = self.service.content_amplification.canonical_episode_destination(record)
            elif event == "follow_click":
                links = self.service.funnel.platform_links()
                key = target.removesuffix("_follow")
                if key in links:
                    destination = links[key]
            if not destination:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Funnel destination not found"})
                return
            try:
                parts = urlsplit(destination)
                destination_query = dict(parse_qsl(parts.query, keep_blank_values=True))
                destination_query.update({
                    "utm_source": platform,
                    "utm_medium": "social" if event == "listen_click" else "follow",
                    "utm_campaign": campaign,
                    "utm_content": "owned_funnel",
                })
                destination = parts._replace(query=urlencode(destination_query)).geturl()
            except Exception:
                pass
            self._redirect(destination, visitor_cookie=new_cookie)
            return

        if request_path == "/api/partner-outreach/opt-out":
            query = self._query_params(self.path)
            try:
                draft_id = int(query.get("d") or "0")
                outbox_id = int(query.get("o") or "0")
            except (TypeError, ValueError):
                draft_id = outbox_id = 0
            signature = _normalize_text(query.get("s"))
            if (
                draft_id <= 0
                or outbox_id <= 0
                or not self.service.partner_intelligence.verify_tracking_signature(
                    "optout", draft_id, outbox_id, signature
                )
            ):
                self._send_html(
                    HTTPStatus.BAD_REQUEST,
                    self._partner_opt_out_html(error="This opt-out link is invalid or has expired."),
                )
                return
            self._send_html(
                HTTPStatus.OK,
                self._partner_opt_out_html(
                    draft_id=draft_id, outbox_id=outbox_id, signature=signature
                ),
            )
            return

        if request_path in {"/api/partner-outreach/track/open", "/api/partner-outreach/track/click"}:
            query = self._query_params(self.path)
            kind = "open" if request_path.endswith("/open") else "click"
            try:
                draft_id = int(query.get("d") or "0")
                outbox_id = int(query.get("o") or "0")
            except (TypeError, ValueError):
                draft_id = outbox_id = 0
            target = _normalize_text(query.get("u")) if kind == "click" else ""
            signature = _normalize_text(query.get("s"))
            if (
                draft_id <= 0
                or outbox_id <= 0
                or not self.service.partner_intelligence.verify_tracking_signature(
                    kind, draft_id, outbox_id, signature, target
                )
            ):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid tracking link."})
                return
            user_agent = _normalize_text(self.headers.get("User-Agent"))
            if kind == "open":
                self.service.partner_intelligence.record_partner_tracking_event(
                    "open", draft_id, outbox_id, user_agent=user_agent
                )
                self._send_tracking_pixel()
                return
            result = self.service.partner_intelligence.record_partner_tracking_event(
                "click", draft_id, outbox_id, target=target, user_agent=user_agent
            )
            if not result:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Tracking link not found."})
                return
            self._redirect(target)
            return

        if request_path in {"/api/newsletter/track/open", "/api/newsletter/track/click"}:
            query = self._query_params(self.path)
            kind = "open" if request_path.endswith("/open") else "click"
            try:
                campaign_id = int(query.get("c") or "0")
                recipient_id = int(query.get("r") or "0")
            except (TypeError, ValueError):
                campaign_id = recipient_id = 0
            target = _normalize_text(query.get("u")) if kind == "click" else ""
            signature = _normalize_text(query.get("s"))
            if (
                campaign_id <= 0
                or recipient_id <= 0
                or not self.service.newsletter.verify_tracking_signature(
                    kind, campaign_id, recipient_id, signature, target
                )
            ):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid tracking link."})
                return
            if kind == "open":
                self.service.newsletter.record_tracking_event("open", campaign_id, recipient_id)
                self._send_tracking_pixel()
                return
            result = self.service.newsletter.record_tracking_event(
                "click",
                campaign_id,
                recipient_id,
                target=target,
                user_agent=_normalize_text(self.headers.get("User-Agent")),
            )
            if not result:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Tracking link not found."})
                return
            self._redirect(target)
            return

        if request_path == "/r/amplify":
            query = self._query_params(self.path)
            platform = _normalize_text(query.get("platform")).lower()
            campaign = _normalize_text(query.get("campaign"))[:120]
            cta_arm = _normalize_text(query.get("cta_arm")).lower()
            if cta_arm not in {"listen_only", "subscribe_alerts"}:
                cta_arm = ""
            try:
                episode_id = int(query.get("episode", "0"))
            except (TypeError, ValueError):
                episode_id = 0
            if platform not in {
                "linkedin", "instagram", "x", "newsletter", "youtube", "guest",
                "facebook", "threads", "bluesky", "tiktok", "wordpress",
                "pinterest", "tumblr", "mastodon", "reddit", "medium", "substack",
                "flipboard", "telegram", "discord",
            } or episode_id <= 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid amplification link"})
                return
            record = self.service.content_amplification.episode_record(episode_id)
            if not record:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Episode not found"})
                return
            visitor_hash, new_cookie, is_bot = self._visitor_context()
            destination = self.service.content_amplification.canonical_episode_destination(record)
            if not destination:
                self._redirect("/insights?amplification=missing-link")
                return
            resolved_campaign = campaign or f"amplify_episode_{episode_id}"
            tracked_medium = "email" if platform == "newsletter" else ("blog" if platform == "wordpress" else "social")
            try:
                parts = urlsplit(destination)
                destination_query = dict(parse_qsl(parts.query, keep_blank_values=True))
                destination_query.update({
                    "utm_source": platform,
                    "utm_medium": tracked_medium,
                    "utm_campaign": resolved_campaign,
                    "utm_content": "reach_engine",
                })
                destination = parts._replace(query=urlencode(destination_query)).geturl()
                self.service.content_amplification.record_click(
                    episode_id=episode_id,
                    platform=platform,
                    campaign=resolved_campaign,
                    destination=destination,
                    referrer=_normalize_text(self.headers.get("Referer")),
                    visitor_hash=visitor_hash,
                    is_bot=is_bot,
                )
            except Exception:
                logger.exception("Amplification click could not be recorded")
            if _normalize_text(query.get("landing")).lower() in {"1", "true", "yes"}:
                landing_params = {
                    "utm_source": platform,
                    "utm_medium": tracked_medium,
                    "utm_campaign": resolved_campaign,
                    "utm_content": "reach_engine",
                }
                if cta_arm:
                    landing_params["cta_arm"] = cta_arm
                self._redirect(
                    "/listen/" + str(episode_id) + "?" + urlencode(landing_params),
                    visitor_cookie=new_cookie,
                )
                return
            self._redirect(destination, visitor_cookie=new_cookie)
            return

        if request_path in {"/", "/intake", "/intake/", "/intake.html"}:
            self._serve_static("intake.html")
            return

        if request_path in {"/dashboard-login", "/login"}:
            if self._is_authorized_dashboard_request():
                query = self._query_params(self.path)
                next_path = _safe_dashboard_redirect(query.get("next"))
                self._redirect(next_path)
                return
            self._serve_static("dashboard-login.html")
            return

        if request_path in {"/account-recovery", "/account-recovery.html"}:
            self._serve_static("account-recovery.html")
            return

        if request_path in {"/account-settings", "/account-settings.html"}:
            if not self._session_claims():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("account-settings.html", set_session_cookie=True)
            return

        if request_path in {"/accounts", "/accounts.html"}:
            claims = self._session_claims()
            if not claims:
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            if not role_allows(str(claims.get("role")), "super_admin"):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Super administrator access is required"})
                return
            account = self.service.accounts.session_account(int(claims.get("aid") or 0))
            if _is_production() and not (account or {}).get("mfa_enabled"):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Enable MFA in Account settings before administering accounts"})
                return
            self._serve_static("accounts.html", set_session_cookie=True)
            return

        if request_path in {"/book", "/book/", "/booking", "/book.html"}:
            self._serve_static("booking.html")
            return

        if request_path in {"/dashboard", "/index.html"}:
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("index.html", set_session_cookie=True)
            return

        if request_path in {"/operations", "/operations.html"}:
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("operations.html", set_session_cookie=True)
            return

        if request_path in {"/partners", "/partners.html"}:
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("partners.html", set_session_cookie=True)
            return

        if request_path in {"/insights", "/insights.html"}:
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("insights.html", set_session_cookie=True)
            return

        if request_path in {"/social", "/social.html"}:
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("social.html", set_session_cookie=True)
            return

        if request_path in {"/newsletter", "/newsletter.html"}:
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("newsletter.html", set_session_cookie=True)
            return

        if request_path in {"/planning", "/planning.html"}:
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("planning.html", set_session_cookie=True)
            return

        if request_path in {"/availability", "/availability.html"}:
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            self._serve_static("availability.html", set_session_cookie=True)
            return

        if request_path.startswith("/static/"):
            relative_path = request_path.removeprefix("/static/")
            self._serve_static(relative_path)
            return

        if request_path.startswith("/api/client-beacon"):
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers(self.headers.get("Origin"))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        if request_path == "/api/dashboard/session":
            claims = self._session_claims()
            if not claims or not role_allows(str(claims.get("role")), "viewer"):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            account = self.service.accounts.session_account(int(claims.get("aid") or 0)) if claims.get("aid") else None
            self._send_json(HTTPStatus.OK, {
                "username": claims.get("sub", "dashboard"), "role": claims.get("role", "viewer"),
                "mfa_enabled": bool((account or {}).get("mfa_enabled")),
            })
            return

        if request_path == "/api/accounts":
            if not self._enforce_dashboard_security(required_role="super_admin", require_csrf=False):
                return
            self._send_json(HTTPStatus.OK, {"accounts": self.service.accounts.list_accounts()})
            return

        if request_path == "/api/audit-events":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            entity_type = _normalize_text(query.get("entity_type"))
            entity_id = _normalize_text(query.get("entity_id"))
            if entity_type not in {"guest", "application", "interview", "episode", "communication", "guest_identity"} or not entity_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Valid entity_type and entity_id are required"})
                return
            self._send_json(
                HTTPStatus.OK,
                {"events": self.service.database.list_audit_events(entity_type, entity_id)},
            )
            return

        if request_path == "/api/identity-merge-candidates":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            candidates = self.service.database.list_identity_merge_candidates()
            self._send_json(
                HTTPStatus.OK,
                {
                    "candidates": [
                        {
                            "match_type": item["match_type"],
                            "match_value": item["match_value"],
                            "guests": [serialize_guest(guest) for guest in item["guests"]],
                        }
                        for item in candidates
                    ]
                },
            )
            return

        if request_path == "/api/guests":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            # Support optional skip_enrichment query param for faster responses after saves
            query = self._query_params(self.path)
            skip_enrichment = query.get("skip_enrichment", "").lower() == "true"
            self._send_json(HTTPStatus.OK, self.service.list_guests(skip_expensive_enrichment=skip_enrichment))
            return

        if request_path == "/api/booking/context":
            query = self._query_params(self.path)
            try:
                payload = self.service.get_public_booking_context(query.get("token", ""))
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path == "/api/booking/availability":
            query = self._query_params(self.path)
            try:
                payload = self.service.list_public_booking_slots(query.get("token", ""))
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path == "/api/export":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_csv(
                HTTPStatus.OK,
                self.service.export_guests_csv(),
                filename="mirror-talk-guests.csv",
            )
            return

        if request_path == "/api/exports":
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Use POST for flexible exports"})
            return

        if request_path == "/api/system/backup":
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Use POST to generate a full backup archive"})
            return

        if request_path == "/api/operations":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.list_operations())
            return

        preview_pitch = re.fullmatch(r"/api/partner-pitches/(\d+)/preview", request_path)
        if preview_pitch:
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            try:
                payload = self.service.preview_partner_pitch(int(preview_pitch.group(1)))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path == "/api/partners":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            self._send_json(
                HTTPStatus.OK,
                self.service.list_partner_prospects(
                    query=query.get("q", query.get("query", "")),
                    stage=query.get("stage", ""),
                    partner_type=query.get("partner_type", ""),
                    recipient=query.get("recipient", ""),
                    region=query.get("region", ""),
                    sort=query.get("sort", "fit"),
                ),
            )
            return

        if request_path == "/api/partners/engine/status":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.partner_engine_status())
            return

        if request_path == "/api/partners/discovery/status":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.partner_discovery_status())
            return

        if request_path == "/api/partners/outreach/overview":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.partner_outreach_overview())
            return

        if request_path == "/api/partners/suggestions":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.list_partner_suggestions())
            return

        if request_path == "/api/availability":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.get_booking_availability())
            return

        if request_path == "/api/availability/calendar":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            try:
                payload = self.service.get_availability_calendar_snapshot(year=int(query.get("year", "0")), month=int(query.get("month", "0")))
            except (ValueError, WebInterfaceError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path == "/api/action-queue/duplicate-review":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.preview_action_queue_duplicates())
            return

        if request_path == "/api/planning":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            compact = query.get("compact", "").lower() == "true"
            force_refresh = query.get("refresh", "").lower() == "true"
            self._send_json(HTTPStatus.OK, self.service.list_planning(compact=compact, force_refresh=force_refresh))
            return

        if request_path == "/api/growth-intelligence":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.get_growth_intelligence())
            return

        if (
            request_path.startswith("/api/social/clips/")
            and request_path.endswith("/captions")
        ):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            clip_id = self._extract_record_id(
                request_path.removesuffix("/captions"), "/api/social/clips/"
            )
            clip = self.service.social_studio.get_clip(int(clip_id)) if clip_id else None
            if not clip:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Clip not found."})
                return
            self._send_json(
                HTTPStatus.OK,
                {"clip": clip, "drafts": self.service.social_studio.clip_drafts(clip)},
            )
            return

        if request_path == "/api/social/accounts":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            supported = ["bluesky", "wordpress"]
            if self.service.provider_apps.configured("youtube"):
                supported.append("youtube")
            if self.service.provider_apps.configured("meta"):
                supported.extend(("facebook", "instagram"))
            if self.service.provider_apps.configured("threads"):
                supported.append("threads")
            if self.service.provider_apps.configured("linkedin"):
                supported.append("linkedin")
            supported.extend((
                "pinterest", "tumblr", "mastodon", "reddit", "telegram", "discord",
                "medium", "substack", "flipboard",
            ))
            accounts = self.service.social_accounts.list()
            known = {str(account.get("platform") or "") for account in accounts}
            buffer_client = self.service._buffer_social_client()
            if buffer_client:
                try:
                    for platform, channel in (buffer_client.channel_platforms() or {}).items():
                        if platform in known:
                            continue
                        accounts.append({
                            "id": None,
                            "platform": platform,
                            "account_label": "Buffer",
                            "username": str(channel.get("name") or f"Mirror Talk {platform.upper()}"),
                            "status": "connected",
                            "provider": "buffer",
                        })
                except Exception:
                    pass
            self._send_json(
                HTTPStatus.OK,
                {
                    "accounts": accounts,
                    "supported": supported,
                },
            )
            return

        if request_path.startswith("/api/social/connect/"):
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': request_path})}")
                return
            platform = request_path.rsplit("/", 1)[-1].lower()
            if platform in {"facebook", "instagram"}:
                meta_app = self.service.provider_apps.get("meta")
                if not meta_app:
                    self._redirect("/social?connect=meta&state=not_configured")
                    return
                callback = f"{self._current_service_origin()}/api/social/oauth/meta/callback"
                self._redirect(MetaOAuth(meta_app).authorize_url(callback, signed_state("meta")))
                return
            if platform == "threads":
                threads_app = self.service.provider_apps.get("threads")
                if not threads_app:
                    self._redirect("/social?connect=threads&state=not_configured")
                    return
                callback = f"{self._current_service_origin()}/api/social/oauth/threads/callback"
                self._redirect(
                    ThreadsOAuth(threads_app).authorize_url(callback, signed_state("threads"))
                )
                return
            if platform == "linkedin":
                linkedin_app = self.service.provider_apps.get("linkedin")
                if not linkedin_app:
                    self._redirect("/social?connect=linkedin&state=not_configured")
                    return
                redirect_uri = f"{self._current_service_origin()}/api/social/oauth/linkedin/callback"
                self._redirect(
                    LinkedInOAuth(linkedin_app).authorize_url(redirect_uri, signed_state("linkedin"))
                )
                return
            if platform in {"pinterest", "tumblr", "mastodon", "reddit"}:
                app = self.service.provider_apps.get(platform)
                if not app:
                    self._redirect(f"/social?connect={platform}&state=not_configured")
                    return
                callback = f"{self._current_service_origin()}/api/social/oauth/{platform}/callback"
                if platform == "pinterest":
                    oauth = PinterestOAuth(app)
                elif platform == "tumblr":
                    oauth = TumblrOAuth(app)
                elif platform == "mastodon":
                    oauth = MastodonOAuth(app, instance=mastodon_instance())
                else:
                    oauth = RedditOAuth(app)
                self._redirect(oauth.authorize_url(callback, signed_state(platform)))
                return
            if platform != "youtube":
                self._redirect(f"/social?connect={platform}&state=not_implemented")
                return
            app = self.service.provider_apps.get("youtube")
            if not app:
                self._redirect(f"/social?connect={platform}&state=not_configured")
                return
            redirect_uri = f"{self._current_service_origin()}/api/social/oauth/{platform}/callback"
            url = GoogleOAuth(app).authorize_url(redirect_uri, signed_state(platform))
            self._redirect(url)
            return

        if request_path == "/api/social/oauth/meta/callback":
            query = self._query_params(self.path)
            if query.get("error"):
                self._redirect("/social?connect=meta&state=denied")
                return
            try:
                if not verify_state(query.get("state", ""), "meta"):
                    raise PublisherError("This connection link expired; start again from Social Studio.")
                app = self.service.provider_apps.get("meta")
                if not app:
                    raise PublisherError("Meta app credentials are not configured.")
                callback = f"{self._current_service_origin()}/api/social/oauth/meta/callback"
                user_token = MetaOAuth(app).long_lived_token(query.get("code", ""), callback)
                pages = MetaOAuth(app).pages(user_token)
                if not pages:
                    raise PublisherError("No Facebook Page is available for this account.")
                allowed_instagram = {
                    item.strip().casefold()
                    for item in os.environ.get(
                        "MIRROR_TALK_META_ALLOWED_INSTAGRAM",
                        "mirrortalk.podcast,thereelconvos",
                    ).split(",")
                    if item.strip()
                }
                brand_pages = []
                for page in pages:
                    page_name = str(page.get("name") or "")
                    page_id = str(page.get("id") or "")
                    ig = page.get("instagram_business_account") or {}
                    ig_username = str(ig.get("username") or "")
                    brand_key = f"{page_name} {ig_username}".casefold().replace(" ", "")
                    is_brand_page = (
                        "mirrortalk" in brand_key
                        or "mtsoulful" in brand_key
                        or page_id == "361357070638383"
                    )
                    eligible_ig = ig_username.casefold() in allowed_instagram
                    if not is_brand_page and not eligible_ig:
                        continue
                    brand_pages.append((page, is_brand_page, eligible_ig))
                if not brand_pages:
                    raise PublisherError("No Mirror Talk Facebook Page is available for this account.")
                for page, is_brand_page, eligible_ig in brand_pages:
                    page_id = str(page.get("id") or "")
                    page_token = str(page.get("access_token") or "")
                    if not page_id or not page_token:
                        continue
                    if is_brand_page:
                        self.service.social_accounts.save(
                            platform="facebook",
                            account_label=str(page.get("name") or "Facebook Page")[:120],
                            username=page_id,
                            credentials={"page_id": page_id, "page_token": page_token, "user_token": user_token},
                        )
                    ig = page.get("instagram_business_account") or {}
                    ig_username = str(ig.get("username") or "")
                    if ig.get("id") and (eligible_ig or is_brand_page):
                        self.service.social_accounts.save(
                            platform="instagram",
                            account_label="@" + str(ig.get("username") or ig.get("id")),
                            username=str(ig.get("id")),
                            credentials={
                                "ig_user_id": str(ig.get("id")),
                                "page_id": page_id,
                                "page_token": page_token,
                            },
                        )
            except PublisherError as exc:
                logger.warning("Meta connection failed: %s", exc)
                target = "/social?connect=meta&state=error"
            else:
                target = "/social?connect=meta&state=connected"
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': target})}")
            else:
                self._redirect(target)
            return

        if request_path == "/api/social/oauth/threads/callback":
            query = self._query_params(self.path)
            if query.get("error"):
                self._redirect("/social?connect=threads&state=denied")
                return
            try:
                if not verify_state(query.get("state", ""), "threads"):
                    raise PublisherError("This connection link expired; start again from Social Studio.")
                app = self.service.provider_apps.get("threads")
                if not app:
                    raise PublisherError("Threads app credentials are not configured.")
                callback = f"{self._current_service_origin()}/api/social/oauth/threads/callback"
                oauth = ThreadsOAuth(app)
                tokens = oauth.exchange(query.get("code", ""), callback)
                access_token = oauth.long_lived_token(str(tokens.get("access_token") or ""))
                profile = ThreadsPublisher({
                    "access_token": access_token,
                    "user_id": str(tokens.get("user_id") or ""),
                    "username": "",
                }).verify()
                self.service.social_accounts.save(
                    platform="threads",
                    account_label="@" + str(profile.get("username") or profile.get("id"))[:110],
                    username=str(profile.get("id") or "")[:200],
                    credentials={
                        "access_token": access_token,
                        "user_id": str(profile.get("id") or tokens.get("user_id") or ""),
                        "username": str(profile.get("username") or ""),
                    },
                )
            except PublisherError as exc:
                logger.warning("Threads connection failed: %s", exc)
                target = "/social?connect=threads&state=error"
            else:
                target = "/social?connect=threads&state=connected"
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': target})}")
            else:
                self._redirect(target)
            return

        if request_path == "/api/social/oauth/linkedin/callback":
            query = self._query_params(self.path)
            if query.get("error"):
                self._redirect("/social?connect=linkedin&state=denied")
                return
            try:
                if not verify_state(query.get("state", ""), "linkedin"):
                    raise PublisherError("This connection link expired; start again from Social Studio.")
                app = self.service.provider_apps.get("linkedin")
                if not app:
                    raise PublisherError("LinkedIn app credentials are not configured.")
                redirect_uri = f"{self._current_service_origin()}/api/social/oauth/linkedin/callback"
                tokens = LinkedInOAuth(app).exchange(query.get("code", ""), redirect_uri)
                access_token = str(tokens.get("access_token") or "")
                profile = LinkedInPublisher({"access_token": access_token}).verify()
                organization_urn = str(profile.get("organization_urn") or profile.get("author_urn") or "")
                if not organization_urn.startswith("urn:li:organization:"):
                    raise PublisherError("LinkedIn did not return an approved Company Page.")
                organization_label = (
                    str(profile.get("name") or "").strip()
                    or os.environ.get("MIRROR_TALK_LINKEDIN_ORGANIZATION_LABEL", "").strip()
                    or "Mirror Talk: Soulful Conversations"
                )
                self.service.social_accounts.save(
                    platform="linkedin",
                    account_label=organization_label[:120],
                    username=organization_urn.rsplit(":", 1)[-1][:200],
                    credentials={
                        "access_token": access_token,
                        "author_urn": organization_urn,
                        "organization_urn": organization_urn,
                        "member_urn": str(profile.get("member_urn") or ""),
                        "name": organization_label,
                    },
                )
                self.service.social_studio.release_holds("linkedin")
                self.service.content_amplification.release_holds("linkedin")
            except PublisherError as exc:
                logger.warning("LinkedIn connection failed: %s", exc)
                target = "/social?" + urlencode({
                    "connect": "linkedin",
                    "state": "error",
                    "reason": str(exc)[:240],
                })
            else:
                target = "/social?connect=linkedin&state=connected"
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': target})}")
            else:
                self._redirect(target)
            return

        if request_path == "/api/social/oauth/youtube/callback":
            query = self._query_params(self.path)
            if query.get("error"):
                self._redirect("/social?connect=youtube&state=denied")
                return
            try:
                if not verify_state(query.get("state", ""), "youtube"):
                    raise PublisherError("This connection link expired; start again from Social Studio.")
                app = self.service.provider_apps.get("youtube")
                if not app:
                    raise PublisherError("YouTube app credentials are not configured.")
                redirect_uri = f"{self._current_service_origin()}/api/social/oauth/youtube/callback"
                tokens = GoogleOAuth(app).exchange(query.get("code", ""), redirect_uri)
                refresh_token = str(tokens.get("refresh_token") or "")
                if not refresh_token:
                    raise PublisherError("Google did not return a refresh token; remove the app's access and retry.")
                channel = YouTubePublisher({"refresh_token": refresh_token}, app=app).channel()
                self.service.social_accounts.save(
                    platform="youtube",
                    account_label=str(channel.get("title") or "YouTube")[:120],
                    username=str(channel.get("id") or "")[:200],
                    credentials={"refresh_token": refresh_token},
                )
                self.service.social_studio.release_holds("youtube")
                self.service.content_amplification.release_holds("youtube")
                self.service.social_studio.requeue_failed_posts(
                    actor="youtube-reconnect", platforms=["youtube"],
                )
            except PublisherError as exc:
                logger.warning("YouTube connection failed: %s", exc)
                target = "/social?connect=youtube&state=error"
            else:
                target = "/social?connect=youtube&state=connected"
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': target})}")
            else:
                self._redirect(target)
            return

        if request_path in {
            "/api/social/oauth/mastodon/callback",
            "/api/social/oauth/reddit/callback",
        }:
            platform = "mastodon" if "mastodon" in request_path else "reddit"
            query = self._query_params(self.path)
            if query.get("error"):
                self._redirect(f"/social?connect={platform}&state=denied")
                return
            error_reason = ""
            try:
                if not verify_state(query.get("state", ""), platform):
                    raise PublisherError("This connection link expired; start again from Social Studio.")
                app = self.service.provider_apps.get(platform)
                if not app:
                    raise PublisherError(f"{platform.title()} app credentials are not configured.")
                redirect_uri = f"{self._current_service_origin()}/api/social/oauth/{platform}/callback"
                if platform == "mastodon":
                    instance = mastodon_instance()
                    tokens = MastodonOAuth(app, instance=instance).exchange(query.get("code", ""), redirect_uri)
                    credentials = {**dict(tokens), "instance": instance}
                    profile = MastodonPublisher(credentials).verify()
                    username = _normalize_text(profile.get("username"))[:200]
                    credentials.update({
                        "username": username,
                        "acct": _normalize_text(profile.get("acct")),
                    })
                    self.service.social_accounts.save(
                        platform="mastodon",
                        account_label=f"Mastodon @{username}@{instance}"[:120],
                        username=username,
                        credentials=credentials,
                        scopes=_normalize_text(credentials.get("scope")),
                    )
                else:
                    tokens = RedditOAuth(app).exchange(query.get("code", ""), redirect_uri)
                    credentials = dict(tokens)
                    profile = RedditPublisher(credentials, app=app).verify()
                    username = _normalize_text(profile.get("username"))[:200]
                    credentials["username"] = username
                    self.service.social_accounts.save(
                        platform="reddit",
                        account_label=f"Reddit u/{username}"[:120],
                        username=username,
                        credentials=credentials,
                        scopes=_normalize_text(credentials.get("scope")),
                    )
                self.service.content_amplification.release_holds(platform)
            except PublisherError as exc:
                error_reason = str(exc)
                logger.warning("%s connection failed: %s", platform.title(), exc)
                target = "/social?" + urlencode({
                    "connect": platform,
                    "state": "error",
                    "reason": error_reason[:240],
                })
            else:
                target = f"/social?connect={platform}&state=connected"
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': target})}")
            else:
                self._redirect(target)
            return

        if request_path in {
            "/api/social/oauth/pinterest/callback",
            "/api/social/oauth/tumblr/callback",
        }:
            platform = "pinterest" if "pinterest" in request_path else "tumblr"
            query = self._query_params(self.path)
            if query.get("error"):
                self._redirect(f"/social?connect={platform}&state=denied")
                return
            error_reason = ""
            try:
                if not verify_state(query.get("state", ""), platform):
                    raise PublisherError("This connection link expired; start again from Social Studio.")
                app = self.service.provider_apps.get(platform)
                if not app:
                    raise PublisherError(f"{platform.title()} app credentials are not configured.")
                redirect_uri = f"{self._current_service_origin()}/api/social/oauth/{platform}/callback"
                tokens = (
                    PinterestOAuth(app).exchange(query.get("code", ""), redirect_uri)
                    if platform == "pinterest"
                    else TumblrOAuth(app).exchange(query.get("code", ""), redirect_uri)
                )
                credentials = dict(tokens)
                if platform == "pinterest":
                    publisher = PinterestPublisher(credentials, app=app)
                    profile = publisher.verify()
                    username = _normalize_text(profile.get("username"))[:200]
                    credentials.update({
                        "username": username,
                        "board_id": _normalize_text(profile.get("board_id")),
                        "board_name": _normalize_text(profile.get("board_name")),
                    })
                    self.service.social_accounts.save(
                        platform="pinterest",
                        account_label=("Pinterest @" + (username or "Mirror Talk"))[:120],
                        username=username,
                        credentials=credentials,
                        scopes=_normalize_text(credentials.get("scope")),
                    )
                else:
                    publisher = TumblrPublisher(credentials, app=app)
                    profile = publisher.verify()
                    blog_identifier = _normalize_text(profile.get("blog_identifier"))[:200]
                    blog_url = _normalize_text(profile.get("blog_url"))
                    credentials.update({
                        "username": _normalize_text(profile.get("username"))[:200],
                        "blog_identifier": blog_identifier,
                        "blog_url": blog_url,
                    })
                    self.service.social_accounts.save(
                        platform="tumblr",
                        account_label=(
                            _normalize_text(profile.get("blog_title"))
                            or _normalize_text(profile.get("username"))
                            or "Mirror Talk Tumblr"
                        )[:120],
                        username=blog_identifier,
                        credentials=credentials,
                        scopes=_normalize_text(credentials.get("scope")),
                    )
                self.service.content_amplification.release_holds(platform)
            except PublisherError as exc:
                error_reason = str(exc)
                logger.warning("%s connection failed: %s", platform.title(), exc)
                target = "/social?" + urlencode({
                    "connect": platform,
                    "state": "error",
                    "reason": error_reason[:240],
                })
            else:
                target = f"/social?connect={platform}&state=connected"
            if not self._is_authorized_dashboard_request():
                self._redirect(f"/dashboard-login?{urlencode({'next': target})}")
            else:
                self._redirect(target)
            return

        if request_path == "/api/social/posts/staging":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            try:
                hours = int(self._query_params(self.path).get("within_hours") or 36)
            except ValueError:
                hours = 36
            media = self.service.social_media
            clips = []
            for row in self.service.social_studio.staging_needs(within_hours=hours):
                if row.get("trim_to_seconds"):
                    if not media.post_exists(int(row["post_id"])):
                        clips.append(row)
                elif not media.exists(int(row["clip_id"])):
                    clips.append(row)
            self._send_json(HTTPStatus.OK, {"clips": clips})
            return

        if request_path == "/api/social/clips/completed":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, {"clips": self.service.social_studio.completed_clips()})
            return

        if request_path == "/api/growth/overview":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.growth_loops.overview())
            return

        if request_path == "/api/social/ingest":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            limit = max(1, min(200, int(self._query_params(self.path).get("limit") or 50)))
            events, held = self.service.social_ingest.recent(limit=limit)
            self._send_json(HTTPStatus.OK, {"events": events, "held": held})
            return

        if request_path == "/api/social/library":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.social_studio.library())
            return

        if request_path == "/api/social/timing":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            raw_platforms = self._query_params(self.path).get("platforms", "")
            platforms = [item.strip().lower() for item in raw_platforms.split(",") if item.strip()]
            self._send_json(
                HTTPStatus.OK,
                self.service.social_ingest.timing_insights(platforms=platforms or None),
            )
            return

        if request_path == "/api/podcast-insights":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            include_amplification = query.get("amplification", "").strip().lower() in {"1", "true", "yes"}
            self._send_json(
                HTTPStatus.OK,
                self.service.get_podcast_insights(
                    include_amplification=include_amplification,
                    public_base_url=self._current_service_origin(),
                ),
            )
            return

        if request_path == "/api/newsletter/dashboard":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.newsletter.dashboard())
            return

        if request_path == "/api/newsletter/automation/preview":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            issue_type = _normalize_text(query.get("type")).lower() or "weekly"
            preview_now = None
            preview_date = _normalize_text(query.get("date"))
            if preview_date:
                try:
                    parsed_day = date.fromisoformat(preview_date)
                except ValueError:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Preview date must use YYYY-MM-DD."},
                    )
                    return
                preview_now = datetime(
                    parsed_day.year, parsed_day.month, parsed_day.day, 12, 0,
                    tzinfo=timezone.utc,
                )
            try:
                preview = self.service.newsletter.preview_issue(issue_type, now=preview_now)
            except (NewsletterError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if _normalize_text(query.get("format")).lower() == "html":
                rendered = (
                    str(preview["body_html"])
                    .replace("{{unsubscribe_url}}", "#preview-unsubscribe")
                    .replace("{{first_name}}", "there")
                    .replace("/newsletter/unsubscribe?token=preview-token", "#preview-unsubscribe")
                )
                self._send_html(HTTPStatus.OK, rendered)
                return
            preview.pop("body_html", None)
            self._send_json(HTTPStatus.OK, preview)
            return

        newsletter_preview_match = re.fullmatch(r"/api/newsletter/campaigns/(\d+)/preview", request_path)
        if newsletter_preview_match:
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            try:
                result = self.service.newsletter.preview_campaign(int(newsletter_preview_match.group(1)))
            except NewsletterError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if request_path == "/api/amplification/opportunities":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            try:
                limit = int(query.get("limit", "8"))
            except (TypeError, ValueError):
                limit = 8
            self._send_json(
                HTTPStatus.OK,
                self.service.list_amplification_opportunities(
                    limit=limit, public_base_url=self._current_service_origin()
                ),
            )
            return

        if request_path == "/api/amplification/publish/status":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.amplification_publish_status())
            return

        if request_path == "/api/amplification/failed":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            try:
                limit = int(query.get("limit", "100"))
            except (TypeError, ValueError):
                limit = 100
            self._send_json(HTTPStatus.OK, self.service.amplification_failed_posts(limit=limit))
            return

        if request_path == "/api/funnel/summary":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, {
                "funnel": self.service.funnel.summary(),
                "amplification": self.service.content_amplification.performance(),
            })
            return

        if request_path == "/api/outreach/share-kits":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, {
                "kits": self.service.content_amplification.list_guest_share_kits(),
            })
            return

        if request_path == "/api/outreach/readiness":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.outreach_readiness())
            return

        if request_path == "/api/system/catalog/reconciliation":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.catalog_manager.report())
            return

        if request_path == "/api/system/metadata-hygiene":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.metadata_hygiene.report())
            return

        if request_path == "/api/system/pipelines/health":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.pipeline_health())
            return

        if request_path.startswith("/api/amplification/") and request_path.endswith("/carousel"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            episode_text = request_path[len("/api/amplification/"):-len("/carousel")].strip("/")
            if not episode_text.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return
            platform = _normalize_text(self._query_params(self.path).get("platform")).lower() or "instagram"
            try:
                manifest = self.service.content_amplification.carousel_manifest(int(episode_text), platform)
            except ValueError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, manifest)
            return

        if request_path.startswith("/api/amplification/") and "/carousel/" in request_path and request_path.endswith(".png"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            rest = request_path[len("/api/amplification/"):]
            parts = rest.split("/")
            if len(parts) != 3 or not parts[0].isdigit() or parts[1] != "carousel" or not parts[2][:-4].isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid carousel slide request"})
                return
            episode_id = int(parts[0])
            slide_index = int(parts[2][:-4])
            platform = _normalize_text(self._query_params(self.path).get("platform")).lower() or "instagram"
            try:
                slides = self.service.content_amplification.carousel_pngs(episode_id, platform)
            except ValueError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            if slide_index < 0 or slide_index >= len(slides):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Carousel slide not found"})
                return
            slide = slides[slide_index]
            self._send_inline_png(
                slide["png"],
                filename=f"mirror-talk-{platform}-carousel-{episode_id}-{slide_index + 1}.png",
            )
            return

        if request_path.startswith("/api/amplification/") and request_path.endswith("/quote-card.png"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            episode_id = self._extract_record_id(
                request_path.removesuffix("/quote-card.png"), "/api/amplification/"
            )
            if episode_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return
            platform = _normalize_text(self._query_params(self.path).get("platform")).lower() or "instagram"
            try:
                png = self.service.content_amplification.quote_card_png(episode_id, platform)
            except ValueError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_file(
                HTTPStatus.OK,
                png,
                filename=f"mirror-talk-{platform}-card-{episode_id}.png",
                content_type="image/png",
            )
            return

        if request_path.startswith("/api/amplification/") and request_path.endswith("/quote-card.svg"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            episode_id = self._extract_record_id(
                request_path.removesuffix("/quote-card.svg"), "/api/amplification/"
            )
            if episode_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return
            try:
                svg = self.service.content_amplification.quote_card_svg(episode_id)
            except ValueError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_file(
                HTTPStatus.OK,
                svg.encode("utf-8"),
                filename=f"mirror-talk-quote-card-{episode_id}.svg",
                content_type="image/svg+xml",
            )
            return

        if request_path == "/api/podcast-insights/export":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_csv(
                HTTPStatus.OK,
                self.service.export_podcast_reach_csv(),
                filename=f"mirror-talk-podcast-reach-{date.today().isoformat()}.csv",
            )
            return

        if request_path == "/api/analytics-connectors":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.podcast_analytics_connectors.status())
            return

        if request_path == "/api/podcast-reach/release-readiness":
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=False):
                return
            self._send_json(HTTPStatus.OK, self.service.podcast_release_readiness.report())
            return

        if request_path == "/api/exceptions":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.get_exception_center())
            return

        if request_path == "/api/search":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            self._send_json(HTTPStatus.OK, self.service.search_workspace(query.get("q", "")))
            return

        if request_path == "/api/personal-briefing":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            query = self._query_params(self.path)
            claims = self._session_claims() or {}
            self._send_json(HTTPStatus.OK, self.service.get_personal_briefing(
                username=str(claims.get("sub") or "operator"),
                window=query.get("window", "daily"),
            ))
            return

        if request_path == "/api/planning/ai-copilot":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.list_planning_ai_copilot())
            return

        if request_path == "/api/recommendation-learning":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            self._send_json(HTTPStatus.OK, self.service.get_recommendation_learning_status())
            return

        if request_path == "/api/google-calendar/sync":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            try:
                result = self.service.sync_google_calendar_interviews(dry_run=True)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, result)
            return

        if request_path.startswith("/api/interviews/") and request_path.endswith("/reminder-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            interview_id = self._extract_record_id(request_path[: -len("/reminder-template")], "/api/interviews/")
            if interview_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                return

            try:
                query = self._query_params(self.path)
                payload = self.service.preview_interview_reminder(
                    interview_id, query.get("variant", ""), tailor=query.get("tailor", "").lower() == "true"
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/interviews/") and request_path.endswith("/booking-confirmation-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            interview_id = self._extract_record_id(request_path[: -len("/booking-confirmation-template")], "/api/interviews/")
            if interview_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                return

            try:
                query = self._query_params(self.path)
                payload = self.service.preview_interview_booking_confirmation(
                    interview_id, query.get("variant", ""), tailor=query.get("tailor", "").lower() == "true"
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/interviews/") and request_path.endswith("/reschedule-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            interview_id = self._extract_record_id(request_path[: -len("/reschedule-template")], "/api/interviews/")
            if interview_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                return

            try:
                query = self._query_params(self.path)
                proposed_times = [value for value in query.get("times", "").split("|") if value]
                payload = self.service.preview_interview_reschedule_link(
                    interview_id,
                    query.get("mode", "open_calendar"),
                    proposed_times,
                    query.get("timezone", ""),
                    tailor=query.get("tailor", "").lower() == "true",
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/interviews/") and request_path.endswith("/cancellation-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            interview_id = self._extract_record_id(request_path[: -len("/cancellation-template")], "/api/interviews/")
            if interview_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                return

            try:
                query = self._query_params(self.path)
                payload = self.service.preview_interview_cancellation(
                    interview_id, tailor=query.get("tailor", "").lower() == "true"
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/interviews/") and request_path.endswith("/appreciation-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            interview_id = self._extract_record_id(request_path[: -len("/appreciation-template")], "/api/interviews/")
            if interview_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                return

            try:
                query = self._query_params(self.path)
                payload = self.service.preview_interview_appreciation(
                    interview_id, query.get("variant", ""), tailor=query.get("tailor", "").lower() == "true"
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/episodes/") and request_path.endswith("/appreciation-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            episode_id = self._extract_record_id(request_path[: -len("/appreciation-template")], "/api/episodes/")
            if episode_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return

            try:
                query = self._query_params(self.path)
                payload = self.service.preview_episode_appreciation(
                    episode_id, query.get("variant", ""), tailor=query.get("tailor", "").lower() == "true"
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/episodes/") and request_path.endswith("/release-email-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            episode_id = self._extract_record_id(request_path[: -len("/release-email-template")], "/api/episodes/")
            if episode_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return

            try:
                query = self._query_params(self.path)
                payload = self.service.preview_episode_release_email(
                    episode_id, query.get("variant", ""), tailor=query.get("tailor", "").lower() == "true"
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/episodes/") and request_path.endswith("/release-heads-up-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            episode_id = self._extract_record_id(request_path[: -len("/release-heads-up-template")], "/api/episodes/")
            if episode_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return
            try:
                query = self._query_params(self.path)
                payload = self.service.preview_episode_release_heads_up(
                    episode_id, query.get("variant", ""), tailor=query.get("tailor", "").lower() == "true"
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/episodes/"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            episode_id = self._extract_record_id(request_path, "/api/episodes/")
            if episode_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return

            try:
                payload = self.service.get_episode(episode_id)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        # AI Assistant API endpoints
        if request_path == "/api/ai/status":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            
            self._send_json(HTTPStatus.OK, self.service.get_ai_status())
            return

        if request_path.startswith("/api/guests/") and request_path.endswith("/ai-email-draft"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            guest_id = self._extract_record_id(request_path[:-len("/ai-email-draft")], "/api/guests/")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            query = self._query_params(self.path)
            email_type = query.get("type", "acceptance")
            custom_note = query.get("note", "")

            try:
                actor = str((self._session_claims() or {}).get("sub") or "operator")
                payload = self.service.generate_ai_email_draft(guest_id, email_type, custom_note, actor=actor)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/guests/") and request_path.endswith("/ai-interview-questions"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            guest_id = self._extract_record_id(request_path[:-len("/ai-interview-questions")], "/api/guests/")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            query = self._query_params(self.path)
            num_questions = int(query.get("num", "10"))

            try:
                actor = str((self._session_claims() or {}).get("sub") or "operator")
                payload = self.service.generate_interview_questions(guest_id, num_questions, actor=actor)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/guests/") and request_path.endswith("/ai-interview-manuscript"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_record_id(request_path[:-len("/ai-interview-manuscript")], "/api/guests/")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return
            query = self._query_params(self.path)
            allowed_settings = {
                "conversation_depth": {"balanced", "deep", "very_deep"},
                "guest_type": {"automatic", "author", "entrepreneur", "researcher", "spiritual", "leadership", "health", "personal_story", "other"},
                "emotional_sensitivity": {"normal", "careful", "highly_sensitive"},
                "technical_complexity": {"general_audience", "intermediate", "expert"},
                "primary_emphasis": {"automatic", "personal_story", "transformation", "leadership", "purpose", "healing", "spirituality", "ideas", "entrepreneurship"},
                "research_mode": {"application_only", "application_and_saved_research"},
            }
            settings = {}
            for key, allowed in allowed_settings.items():
                value = query.get(key)
                if value:
                    if value not in allowed:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid {key.replace('_', ' ')}"})
                        return
                    settings[key] = value
            try:
                actor = str((self._session_claims() or {}).get("sub") or "operator")
                payload = self.service.generate_interview_manuscript(guest_id, settings=settings, actor=actor)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path.startswith("/api/guests/") and request_path.endswith("/ai-analysis"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            guest_id = self._extract_record_id(request_path[:-len("/ai-analysis")], "/api/guests/")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            try:
                payload = self.service.analyze_guest_with_ai(guest_id)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        if request_path == "/api/ai/followups":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            query = self._query_params(self.path)
            days_threshold = int(query.get("days", "7"))

            try:
                payload = self.service.list_guests_needing_followup(days_threshold)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, payload)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        public_paths = {
            "/api/intake": 20, "/api/booking/confirm": 30,
            "/api/newsletter/subscribe": 30, "/api/partner-outreach/opt-out": 30,
        }
        request_path = urlsplit(self.path).path
        if request_path in public_paths:
            key = f"{request_path}:{self._client_identity()}"
            if not self.__class__._public_write_limiter.allow(key):
                self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "Too many requests. Please wait a moment and try again."})
                return
        if request_path == "/api/webhooks/resend":
            secret = os.environ.get(EMAIL_RESEND_WEBHOOK_SECRET_ENV_VAR, "").strip()
            if not secret:
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Webhook is not configured"})
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                content_length = -1
            if content_length <= 0 or content_length > 1_000_000:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid webhook payload"})
                return
            raw_payload = self.rfile.read(content_length)
            if not verify_resend_webhook_signature(raw_payload, self.headers, secret):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid webhook signature"})
                return
            try:
                payload = json.loads(raw_payload.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError
                result = self.service.record_resend_webhook(
                    payload, provider_event_id=_normalize_text(self.headers.get("svix-id"))
                )
            except (UnicodeDecodeError, ValueError, WebInterfaceError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid webhook event"})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, **result})
            return

        if urlsplit(self.path).path == "/api/newsletter/automation/cron":
            secret = os.environ.get(NEWSLETTER_CRON_SECRET_ENV_VAR, "").strip()
            if not secret:
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "Newsletter cron trigger is not configured"},
                )
                return
            provided = str(self.headers.get("X-Newsletter-Cron-Secret") or "").strip()
            if not provided or not hmac.compare_digest(provided, secret):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Unauthorized newsletter cron request"},
                )
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0") or "0")
            except (TypeError, ValueError):
                content_length = 0
            if 0 < content_length <= 10_000:
                self.rfile.read(content_length)
            try:
                result = self.service.newsletter.run_automation(actor="newsletter-cron")
            except Exception:
                logger.exception("Newsletter cron trigger failed")
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Newsletter automation failed"},
                )
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if urlsplit(self.path).path == "/api/newsletter/subscribe":
            visitor_hash, new_cookie, is_bot = self._visitor_context()
            content_type = str(self.headers.get("Content-Type") or "").lower()
            is_form = "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type
            episode_id = 0
            try:
                if "multipart/form-data" in content_type:
                    fields, _files = self._read_multipart_form_data()
                    payload = fields
                elif "application/x-www-form-urlencoded" in content_type:
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                    except (TypeError, ValueError):
                        length = 0
                    if length <= 0 or length > 10_000:
                        raise WebInterfaceError("Invalid signup request.")
                    parsed = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
                    payload = {key: values[0] if values else "" for key, values in parsed.items()}
                else:
                    payload = self._read_json_payload(max_bytes=10_000)
                try:
                    episode_id = int(str(payload.get("episode_id") or "0"))
                except ValueError:
                    episode_id = 0
                cta_arm = _normalize_text(payload.get("cta_arm")).lower()
                if cta_arm not in {"listen_only", "subscribe_alerts"}:
                    cta_arm = ""
                campaign = _normalize_text(payload.get("campaign"))[:120] or "newsletter"
                source_platform = _normalize_text(payload.get("platform") or payload.get("utm_source")).lower()[:40] or "email"
                result = self.service.funnel.subscribe(
                    email=payload.get("email", ""),
                    name=payload.get("name", ""),
                    episode_id=episode_id,
                    source=_normalize_text(payload.get("source")) or "listen-page",
                    visitor_hash=visitor_hash,
                    is_bot=is_bot,
                    campaign=campaign,
                    cta_arm=cta_arm,
                    platform=source_platform,
                )
                confirmation_token = _normalize_text(result.pop("confirmation_token", ""))
                if result.get("status") == "pending_confirmation" and confirmation_token:
                    confirm_url = (
                        f"{self.service._public_base_url()}/newsletter/confirm?"
                        + urlencode({"token": confirmation_token})
                    )
                    try:
                        email_manager = self.service._build_email_manager()
                        if email_manager.is_configured():
                            email_manager.send_email(
                                _normalize_text(payload.get("email")),
                                "Confirm your Mirror Talk newsletter subscription",
                                "Please confirm that you want to receive Mirror Talk updates by email.\n\n"
                                f"Confirm your subscription: {confirm_url}\n\n"
                                "If you did not request this, you can ignore this email and you will not be subscribed.",
                                idempotency_key=f"newsletter-double-opt-in:{hashlib.sha256(confirmation_token.encode()).hexdigest()[:24]}",
                            )
                    except Exception:
                        logger.exception("Newsletter confirmation email could not be sent")
            except (ValueError, WebInterfaceError, UnicodeDecodeError):
                if is_form and episode_id > 0:
                    self._redirect(
                        f"/listen/{episode_id}?subscribed=error", visitor_cookie=new_cookie
                    )
                else:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Enter a valid email address."})
                return
            if is_form and episode_id > 0:
                self._redirect(
                    f"/listen/{episode_id}?subscribed=pending", visitor_cookie=new_cookie
                )
            else:
                self._send_json(HTTPStatus.CREATED, result)
            return

        if urlsplit(self.path).path == "/newsletter/confirm":
            content_type = str(self.headers.get("Content-Type") or "").lower()
            payload = {}
            try:
                if "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type:
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                    except (TypeError, ValueError):
                        length = 0
                    if length <= 0 or length > 10_000:
                        raise WebInterfaceError("Invalid confirmation request.")
                    if "multipart/form-data" in content_type:
                        payload, _files = self._read_multipart_form_data()
                    else:
                        parsed = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
                        payload = {key: values[0] if values else "" for key, values in parsed.items()}
                else:
                    payload = self._read_json_payload(max_bytes=10_000)
                token = str(payload.get("token") or self._query_params(self.path).get("token") or "").strip()
                result = self.service.funnel.confirm_subscription(token)
                if result.get("new") and result.get("cta_arm"):
                    try:
                        self.service.growth_loops.record_signal(
                            domain="social", entity_type="newsletter_signup",
                            entity_id=int(result.get("episode_id") or 0) or None,
                            metric="email_subscribers_gained", value=1, arm=str(result["cta_arm"]),
                            source="newsletter",
                            meta={
                                "measured": True, "cta_arm": result["cta_arm"],
                                "source_platform": result.get("source_platform") or "email",
                                "episode_id": result.get("episode_id") or 0,
                                "campaign": result.get("campaign") or "newsletter",
                                "double_opt_in": True,
                                "dedupe_key": f"newsletter-confirmed-signup:{result.get('email')}:{result.get('campaign')}:{result.get('cta_arm')}",
                            },
                        )
                    except Exception:
                        logger.exception("Confirmed newsletter signup signal could not be recorded")
            except (ValueError, WebInterfaceError, UnicodeDecodeError) as exc:
                self._send_html(HTTPStatus.BAD_REQUEST, self._newsletter_unsubscribe_html(error=str(exc) or "This confirmation link is invalid or has expired."))
                return
            episode_id = int(result.get("episode_id") or 0)
            if episode_id > 0:
                self._redirect(f"/listen/{episode_id}?subscribed=1")
            else:
                self._send_html(HTTPStatus.OK, self._newsletter_unsubscribe_html(message="Your subscription is confirmed."))
            return

        if urlsplit(self.path).path == "/newsletter/unsubscribe":
            content_type = str(self.headers.get("Content-Type") or "").lower()
            payload: Dict[str, Any] = {}
            try:
                if "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type:
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                    except (TypeError, ValueError):
                        length = 0
                    if length <= 0 or length > 10_000:
                        raise WebInterfaceError("Invalid unsubscribe request.")
                    if "multipart/form-data" in content_type:
                        payload, _files = self._read_multipart_form_data()
                    else:
                        parsed = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
                        payload = {key: values[0] if values else "" for key, values in parsed.items()}
                else:
                    try:
                        payload = self._read_json_payload(max_bytes=10_000)
                    except (ValueError, WebInterfaceError):
                        payload = {}
                token = str(payload.get("token") or self._query_params(self.path).get("token") or "").strip()
                result = self.service.newsletter.unsubscribe_token(
                    token,
                    source="one-click-unsubscribe" if str(payload.get("List-Unsubscribe") or "").strip() else "unsubscribe-link",
                )
            except (NewsletterError, WebInterfaceError, UnicodeDecodeError) as exc:
                self._send_html(
                    HTTPStatus.BAD_REQUEST,
                    self._newsletter_unsubscribe_html(error=str(exc) or "This unsubscribe link is invalid or has expired."),
                )
                return
            self._send_html(
                HTTPStatus.OK,
                self._newsletter_unsubscribe_html(preview=result, message="You have been unsubscribed and will not receive future newsletter emails."),
            )
            return

        if urlsplit(self.path).path == "/api/partner-outreach/opt-out":
            query = self._query_params(self.path)
            try:
                content_length = int(self.headers.get("Content-Length", "0") or "0")
            except (TypeError, ValueError):
                content_length = 0
            if 0 < content_length <= 10_000:
                self.rfile.read(content_length)
            try:
                draft_id = int(query.get("d") or "0")
                outbox_id = int(query.get("o") or "0")
                result = self.service.record_partner_opt_out(
                    draft_id, outbox_id, _normalize_text(query.get("s"))
                )
            except (PartnerIntelligenceError, ValueError):
                self._send_html(
                    HTTPStatus.BAD_REQUEST,
                    self._partner_opt_out_html(
                        error="This opt-out link is invalid or has expired."
                    ),
                )
                return
            message = (
                "You have been opted out and will not receive further outreach emails."
                if result.get("recorded")
                else "You are already opted out and will not receive further outreach emails."
            )
            self._send_html(HTTPStatus.OK, self._partner_opt_out_html(message=message))
            return

        if urlsplit(self.path).path == "/api/partner-outreach/inbound-reply":
            secret = os.environ.get("MIRROR_TALK_PARTNER_INBOUND_SECRET", "").strip()
            if not secret:
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "Inbound reply webhook is not configured"},
                )
                return
            provided = _normalize_text(self.headers.get("X-Partner-Inbound-Secret"))
            if not provided:
                authorization = _normalize_text(self.headers.get("Authorization"))
                if authorization.lower().startswith("bearer "):
                    provided = authorization[7:].strip()
            if not provided or not secrets.compare_digest(provided, secret):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized inbound reply"})
                return
            try:
                payload = self._read_json_payload(max_bytes=200_000)
                result = self.service.record_partner_inbound_reply(
                    payload, actor="inbound-webhook"
                )
            except (PartnerIntelligenceError, WebInterfaceError, ValueError, UnicodeDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid inbound reply payload"})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, **result})
            return

        if self.path == "/api/account-recovery":
            client = self._client_identity()
            if not self.__class__._recovery_limiter.is_allowed(client):
                self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "Too many recovery attempts. Try again later."})
                return
            try:
                payload = self._read_json_payload()
                self.service.accounts.recover(str(payload.get("token") or ""), str(payload.get("password") or ""))
            except AccountError as exc:
                self.__class__._recovery_limiter.record_failure(client)
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.__class__._recovery_limiter.record_success(client)
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if self.path == "/api/dashboard/login":
            client = self._client_identity()
            if not self.__class__._login_limiter.is_allowed(client):
                self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "Too many failed login attempts. Try again later."})
                return
            payload = self._read_json_payload()
            provided_username = _normalize_text(payload.get("username"))
            provided_password = _normalize_text(payload.get("password"))
            redirect_to = _safe_dashboard_redirect(payload.get("next"))

            matched_account = self.service.accounts.authenticate(
                provided_username, provided_password, otp=_normalize_text(payload.get("otp"))
            )
            auth_required = _dashboard_auth_configured() or self.service.accounts.has_accounts()
            credentials_match = matched_account is not None

            if auth_required and not credentials_match:
                self.__class__._login_limiter.record_failure(client)
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid dashboard credentials"})
                return

            if matched_account and matched_account.get("mfa_required"):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Authentication code required", "mfa_required": True})
                return

            self.__class__._login_limiter.record_success(client)

            response = json.dumps({"ok": True, "redirect_to": redirect_to}, ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self._send_cors_headers(self.headers.get("Origin"))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(response)))
            self._send_dashboard_session_cookies(
                role=(matched_account or {}).get("role", "admin"),
                subject=provided_username or "dashboard",
                account_id=(matched_account or {}).get("id"),
                auth_version=(matched_account or {}).get("auth_version"),
            )
            self.end_headers()
            self.wfile.write(response)
            return

        if self.path == "/api/accounts":
            if not self._enforce_dashboard_security(required_role="super_admin", require_csrf=True):
                return
            claims = self._session_claims() or {}
            try:
                account = self.service.accounts.create(self._read_json_payload(), actor=str(claims.get("sub") or "super_admin"))
                token = self.service.accounts.create_access_token(
                    int(account["id"]), actor=str(claims.get("sub") or "super_admin"), purpose="invitation", minutes=60
                )
            except AccountError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, {
                "account": account,
                "invitation_url": f"{self._current_service_origin()}/account-recovery?token={token}",
            })
            return

        if self.path == "/api/account/password":
            if not self._enforce_dashboard_security(required_role="viewer", require_csrf=True):
                return
            claims = self._session_claims() or {}
            try:
                payload = self._read_json_payload()
                self.service.accounts.change_password(
                    int(claims.get("aid") or 0), str(payload.get("current_password") or ""),
                    str(payload.get("new_password") or ""), actor=str(claims.get("sub") or "account"),
                )
            except AccountError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "reauthenticate": True})
            return

        if self.path == "/api/account/sessions/invalidate":
            if not self._enforce_dashboard_security(required_role="viewer", require_csrf=True):
                return
            claims = self._session_claims() or {}
            try:
                self.service.accounts.invalidate_sessions(
                    int(claims.get("aid") or 0), actor=str(claims.get("sub") or "account")
                )
            except AccountError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "reauthenticate": True})
            return

        if self.path in {"/api/account/mfa/start", "/api/account/mfa/confirm", "/api/account/mfa/disable"}:
            if not self._enforce_dashboard_security(required_role="viewer", require_csrf=True):
                return
            claims = self._session_claims() or {}
            account_id = int(claims.get("aid") or 0)
            actor = str(claims.get("sub") or "account")
            try:
                payload = self._read_json_payload()
                if self.path.endswith("/start"):
                    result = self.service.accounts.begin_mfa(account_id, actor=actor)
                    self._send_json(HTTPStatus.OK, result)
                elif self.path.endswith("/confirm"):
                    self.service.accounts.confirm_mfa(account_id, str(payload.get("code") or ""), actor=actor)
                    self._send_json(HTTPStatus.OK, {"ok": True, "reauthenticate": True})
                else:
                    self.service.accounts.disable_mfa(
                        account_id, str(payload.get("password") or ""), str(payload.get("code") or ""), actor=actor
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "reauthenticate": True})
            except AccountError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        account_match = re.fullmatch(r"/api/accounts/(\d+)(/recovery-token)?", urlsplit(self.path).path)
        if account_match:
            if not self._enforce_dashboard_security(required_role="super_admin", require_csrf=True):
                return
            claims = self._session_claims() or {}
            account_id = int(account_match.group(1))
            try:
                if account_match.group(2):
                    token = self.service.accounts.create_recovery_token(account_id, actor=str(claims.get("sub") or "super_admin"))
                    origin = self._current_service_origin()
                    self._send_json(HTTPStatus.CREATED, {"recovery_url": f"{origin}/account-recovery?token={token}"})
                else:
                    account = self.service.accounts.update(
                        account_id, self._read_json_payload(), actor=str(claims.get("sub") or "super_admin"),
                        actor_id=int(claims.get("aid") or 0),
                    )
                    self._send_json(HTTPStatus.OK, {"account": account})
            except AccountError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if self.path == "/api/dashboard/logout":
            if not self._enforce_dashboard_security(required_role="viewer", require_csrf=True):
                return
            response = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self._send_cors_headers(self.headers.get("Origin"))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(response)))
            self.send_header(
                "Set-Cookie",
                "dashboard_session=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
            )
            self.send_header(
                "Set-Cookie",
                "dashboard_csrf=; SameSite=Strict; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
            )
            self.end_headers()
            self.wfile.write(response)
            return

        if self.path in {
            "/api/analytics-connectors/local/ingest",
            "/api/analytics-connectors/local/register",
            "/api/analytics-connectors/local/status",
        }:
            authorization = self.headers.get("Authorization", "")
            token = authorization.removeprefix("Bearer ").strip() if authorization.startswith("Bearer ") else ""
            try:
                payload = self._read_json_payload(max_bytes=2_500_000)
                if self.path.endswith("/ingest"):
                    result = self.service.ingest_local_analytics_export(payload, token=token)
                elif self.path.endswith("/register"):
                    result = self.service.register_local_analytics_collector(payload, token=token)
                else:
                    result = self.service.report_local_analytics_collector_status(payload, token=token)
            except (AnalyticsConnectorError, GrowthIntelligenceError, WebInterfaceError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.CREATED if self.path.endswith(("/ingest", "/register")) else HTTPStatus.OK,
                result,
            )
            return

        if self.path not in {"/api/intake", "/api/booking/confirm"}:
            if not self._enforce_dashboard_security(
                required_role=self._required_role_for_request("POST", urlsplit(self.path).path),
                require_csrf=True,
            ):
                return

        if urlsplit(self.path).path.startswith("/api/newsletter/"):
            request_path = urlsplit(self.path).path
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                if request_path == "/api/newsletter/automation/settings":
                    payload = self._read_json_payload(max_bytes=20_000)
                    result = self.service.newsletter.update_automation_settings(payload, actor=actor)
                    self._send_json(HTTPStatus.OK, {
                        "automation": result,
                        "summary": self.service.newsletter.summary(),
                    })
                    return
                if request_path == "/api/newsletter/sync-guests":
                    result = self.service.newsletter.sync_guest_opt_ins(actor=actor)
                    self._send_json(HTTPStatus.OK, {"result": result, "summary": self.service.newsletter.summary()})
                    return
                if request_path == "/api/newsletter/sync-guest-profiles":
                    payload = self._read_json_payload(max_bytes=10_000)
                    result = self.service.newsletter.sync_guest_profiles(
                        actor=actor, confirm=bool(payload.get("confirm")),
                    )
                    self._send_json(HTTPStatus.OK, {
                        "result": result,
                        "summary": self.service.newsletter.summary(),
                        "analytics": self.service.newsletter.analytics(),
                    })
                    return
                if request_path == "/api/newsletter/automation/test":
                    payload = self._read_json_payload(max_bytes=10_000)
                    result = self.service.newsletter.send_test_issue(
                        str(payload.get("issue_type") or "weekly"),
                        to_email=str(payload.get("to_email") or ""),
                        actor=actor,
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return
                if request_path == "/api/newsletter/broadcasts/sync":
                    result = self.service.newsletter.sync_resend_audience(actor=actor)
                    self._send_json(HTTPStatus.OK, {
                        "result": result,
                        "analytics": self.service.newsletter.analytics(),
                    })
                    return
                if request_path == "/api/newsletter/import/wordpress":
                    try:
                        payload = self._read_json_payload(max_bytes=6_000_000)
                    except (ValueError, WebInterfaceError) as exc:
                        raise NewsletterError("The uploaded CSV could not be read.") from exc
                    result = self.service.newsletter.import_wordpress_csv(
                        str(payload.get("csv_text") or ""),
                        filename=str(payload.get("filename") or ""),
                        actor=actor,
                    )
                    self._send_json(HTTPStatus.OK, {"result": result, "summary": self.service.newsletter.summary()})
                    return
                if request_path == "/api/newsletter/suppressions":
                    payload = self._read_json_payload(max_bytes=10_000)
                    result = self.service.newsletter.suppress_email(
                        str(payload.get("email") or ""),
                        reason=str(payload.get("reason") or "manual_do_not_send"),
                        actor=actor,
                    )
                    self._send_json(HTTPStatus.OK, {"result": result, "summary": self.service.newsletter.summary()})
                    return
                if request_path == "/api/newsletter/campaigns":
                    payload = self._read_json_payload(max_bytes=MAX_NEWSLETTER_PAYLOAD_BYTES)
                    result = self.service.newsletter.create_campaign(
                        subject=str(payload.get("subject") or ""),
                        body_text=str(payload.get("body_text") or ""),
                        name=str(payload.get("name") or ""),
                        actor=actor,
                    )
                    self._send_json(HTTPStatus.CREATED, result)
                    return
                campaign_match = re.fullmatch(r"/api/newsletter/campaigns/(\d+)/(approve|send|cancel|update|retry-failed|schedule)", request_path)
                if campaign_match:
                    campaign_id = int(campaign_match.group(1))
                    action = campaign_match.group(2)
                    payload = self._read_json_payload(max_bytes=MAX_NEWSLETTER_PAYLOAD_BYTES)
                    if action == "approve":
                        result = self.service.newsletter.approve_campaign(campaign_id, actor=actor)
                    elif action == "send":
                        result = self.service.newsletter.send_campaign(
                            campaign_id,
                            actor=actor,
                            confirm=bool(payload.get("confirm")),
                            batch_limit=int(payload.get("batch_limit") or 25),
                        )
                    elif action == "retry-failed":
                        result = self.service.newsletter.retry_failed_campaign(
                            campaign_id,
                            actor=actor,
                            confirm=bool(payload.get("confirm")),
                        )
                    elif action == "schedule":
                        result = self.service.newsletter.schedule_campaign(
                            campaign_id,
                            scheduled_at=str(payload.get("scheduled_at") or ""),
                            actor=actor,
                        )
                    elif action == "cancel":
                        result = self.service.newsletter.cancel_campaign(campaign_id, actor=actor)
                    else:
                        result = self.service.newsletter.update_campaign(
                            campaign_id,
                            subject=str(payload.get("subject") or ""),
                            body_text=str(payload.get("body_text") or ""),
                            actor=actor,
                        )
                    self._send_json(HTTPStatus.OK, result)
                    return
            except (NewsletterError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc) or "Invalid newsletter request."})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Newsletter endpoint not found."})
            return

        if self.path == "/api/action-queue/duplicate-review":
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "admin")
            try:
                result = self.service.archive_action_queue_duplicate(payload, actor=actor)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/recommendation-learning/"):
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                if self.path == "/api/recommendation-learning/evaluate":
                    result = self.service.evaluate_recommendation_policy(actor=actor)
                elif self.path == "/api/recommendation-learning/outcomes":
                    result = self.service.record_recommendation_outcome(payload, actor=actor)
                elif self.path == "/api/recommendation-learning/settings":
                    result = self.service.update_recommendation_learning_settings(payload, actor=actor)
                elif self.path == "/api/recommendation-learning/promote":
                    result = self.service.promote_recommendation_policy(payload, actor=actor)
                elif self.path == "/api/recommendation-learning/rollback":
                    result = self.service.rollback_recommendation_policy(payload, actor=actor)
                elif self.path == "/api/recommendation-learning/cycle":
                    result = self.service.run_recommendation_learning_cycle(actor=actor)
                elif self.path == "/api/recommendation-learning/shadow-cycle":
                    result = self.service.run_shadow_learning_cycle(
                        actor=actor, cycle_key=_normalize_text(payload.get("cycle_key"))
                    )
                elif self.path == "/api/recommendation-learning/rss-reconcile":
                    result = self.service.reconcile_rss_releases(actor=actor, apply_lifecycle=True)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                    return
            except (LearningError, RSSReconciliationError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._invalidate_learning_cache()
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path in {
            "/api/podcast-reach/refresh",
            "/api/analytics-connectors/openpodcast/sync",
            "/api/analytics-connectors/google/connect",
            "/api/analytics-connectors/google/sync",
            "/api/analytics-connectors/local/configure",
        }:
            actor = str((self._session_claims() or {}).get("sub") or "admin")
            try:
                if self.path == "/api/podcast-reach/refresh":
                    result = self.service.refresh_podcast_reach(actor=actor)
                elif self.path.endswith("/openpodcast/sync"):
                    result = self.service.sync_openpodcast_analytics(actor=actor)
                elif self.path.endswith("/local/configure"):
                    payload = self._read_json_payload()
                    result = self.service.configure_local_analytics_collector(
                        _normalize_text(payload.get("provider")),
                        enabled=bool(payload.get("enabled")),
                        actor=actor,
                    )
                elif self.path.endswith("/connect"):
                    result = self.service.begin_google_analytics_connection(
                        actor=actor, origin=self._current_service_origin()
                    )
                else:
                    payload = self._read_json_payload()
                    connection_id = payload.get("connection_id")
                    result = self.service.sync_google_analytics(
                        actor=actor, force=True,
                        connection_id=int(connection_id) if connection_id not in (None, "") else None,
                    )
            except AnalyticsConnectorError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path in {"/api/growth-intelligence/preview", "/api/growth-intelligence/observations", "/api/growth-intelligence/experiments"}:
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                if self.path.endswith("/preview"):
                    result = self.service.preview_growth_observations(payload)
                elif self.path.endswith("/observations"):
                    result = self.service.record_growth_observations(payload, actor=actor)
                else:
                    result = self.service.create_growth_experiment(payload, actor=actor)
            except GrowthIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK if self.path.endswith("/preview") else HTTPStatus.CREATED, result)
            return

        if self.path == "/api/availability":
            payload = self._read_json_payload()
            try:
                result = self.service.save_booking_availability(payload, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/guests":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            payload = self._read_json_payload()
            try:
                guest = self.service.create_guest(payload)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.CREATED, guest)
            return

        if self.path == "/api/amplification/retry":
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            payload = self._read_json_payload()
            raw_ids = payload.get("post_ids")
            post_ids: list[int] = []
            if isinstance(raw_ids, list):
                for value in raw_ids:
                    try:
                        post_ids.append(int(value))
                    except (TypeError, ValueError):
                        continue
            raw_platforms = payload.get("platforms")
            platforms = [
                str(value).strip().lower() for value in raw_platforms
                if str(value).strip()
            ] if isinstance(raw_platforms, list) else []
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            if payload.get("include_blocked") and not post_ids and not platforms:
                result = self.service.requeue_missed_amplification_posts(actor=actor)
            else:
                result = self.service.retry_failed_amplification_posts(
                    post_ids=post_ids or None,
                    platforms=platforms or None,
                    actor=actor,
                )
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/amplification/publish":
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            payload = self._read_json_payload()
            try:
                episode_id = int(payload.get("episode_id") or 0)
            except (TypeError, ValueError):
                episode_id = 0
            platform = _normalize_text(payload.get("platform")).lower()
            text = _normalize_text(payload.get("text"))
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            variant = _normalize_text(payload.get("variant"))[:24]
            try:
                result = self.service.publish_amplification_draft(
                    episode_id, platform, text, actor=actor, variant=variant
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except Exception:
                logger.exception("Amplification publish failed for episode %s", episode_id)
                self._send_json(
                    HTTPStatus.BAD_GATEWAY,
                    {"error": "The publishing provider could not accept this draft. Nothing was published."},
                )
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/social/media/post/"):
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            post_text = urlsplit(self.path).path.rsplit("/", 1)[-1]
            if not post_text.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid post id"})
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid request size"})
                return
            if content_length <= 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "The uploaded clip was empty"})
                return
            try:
                written = self.service.social_media.store_post(
                    int(post_text), self.rfile, expected_bytes=content_length
                )
            except PublisherError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.CREATED,
                {
                    "post_id": int(post_text),
                    "bytes": written,
                    "path": self.service.social_media.signed_post_path(int(post_text)),
                },
            )
            return

        if self.path.startswith("/api/social/media/"):
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            clip_text = urlsplit(self.path).path.rsplit("/", 1)[-1]
            if not clip_text.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid clip id"})
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid request size"})
                return
            if content_length <= 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "The uploaded clip was empty"})
                return
            try:
                written = self.service.social_media.store(
                    int(clip_text), self.rfile, expected_bytes=content_length
                )
            except PublisherError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.CREATED,
                {"clip_id": int(clip_text), "bytes": written, "path": self.service.social_media.signed_path(int(clip_text))},
            )
            return

        if self.path.startswith("/api/social/clips/") and self.path.endswith("/assign"):
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            clip_text = self.path[len("/api/social/clips/"):-len("/assign")].strip("/")
            if not clip_text.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid clip id"})
                return
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "dashboard")
            try:
                result = self.service.social_ingest.assign_guest(
                    int(clip_text), str(payload.get("guest_name") or ""), actor=actor
                )
            except SocialIngestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/growth/cycle":
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            self._send_json(HTTPStatus.OK, self.service.growth_loops.run_cycle())
            return

        if self.path.startswith("/api/growth/loops/") and self.path.endswith("/status"):
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            name = self.path[len("/api/growth/loops/"):-len("/status")].strip("/")
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "dashboard")
            try:
                result = self.service.growth_loops.set_status(
                    name, str(payload.get("status") or ""), actor=actor
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/social/ingest":
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            payload = self._read_json_payload()
            items = payload.get("items")
            if not isinstance(items, list):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "items must be a list."})
                return
            if not items and not payload.get("active_hashes"):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Provide at least one clip to ingest."})
                return
            platform_names = payload.get("platforms")
            if platform_names is not None and not isinstance(platform_names, list):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "platforms must be a list."})
                return
            actor = str((self._session_claims() or {}).get("sub") or "agent")
            try:
                active_hashes = payload.get("active_hashes")
                if active_hashes is not None and not isinstance(active_hashes, list):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "active_hashes must be a list."})
                    return
                result = self.service.social_ingest.ingest(
                    items,
                    actor=actor,
                    auto_schedule=bool(payload.get("auto_schedule", True)),
                    platforms=platform_names,
                    active_hashes=active_hashes,
                )
            except SocialIngestError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, result)
            return

        if self.path.startswith("/api/social/providers/") and self.path.endswith("/credentials"):
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            platform = self.path[len("/api/social/providers/"):-len("/credentials")].strip("/").lower()
            payload = self._read_json_payload()
            try:
                stored = self.service.provider_apps.save(
                    platform,
                    client_id=str(payload.get("client_id") or ""),
                    client_secret=str(payload.get("client_secret") or ""),
                    scopes=str(payload.get("scopes") or ""),
                )
            except PublisherError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, {"platform": stored["platform"], "configured": True})
            return

        if self.path == "/api/social/substack/reauthenticate":
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            payload = self._read_json_payload()
            action = _normalize_text(payload.get("action") or "start").lower()
            accounts = sorted(
                [
                    item for item in self.service.social_accounts.list()
                    if item.get("platform") == "substack" and item.get("status") == "connected"
                ],
                key=lambda item: str(item.get("updated_at") or ""),
                reverse=True,
            )
            if not accounts:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Connect Substack first."})
                return
            account = accounts[0]
            try:
                credentials = self.service.social_accounts.credentials(int(account["id"]))
                publisher = SubstackPublisher(credentials)
                publisher.verify()
                if action == "start":
                    try:
                        publisher.verify_publish_access()
                        self.service.social_accounts.update_credentials(
                            int(account["id"]), publisher.credentials
                        )
                        self._send_json(HTTPStatus.OK, {
                            "required": False,
                            "publish_access": True,
                            "message": "Substack publishing access is already confirmed.",
                        })
                        return
                    except SubstackReauthenticationRequired:
                        started = publisher.start_reauthentication()
                        self.service.social_accounts.update_credentials(
                            int(account["id"]), publisher.credentials
                        )
                        method = _normalize_text(started.get("method")).lower()
                        message = _normalize_text(started.get("message")) or (
                            "Enter the code from your authenticator app."
                            if method == "totp" else
                            "Substack emailed a one-time confirmation code. Enter it below."
                        )
                        self._send_json(HTTPStatus.OK, {
                            "required": True,
                            "method": method,
                            "message": message,
                            "email": _normalize_text(started.get("email")),
                        })
                        return
                if action == "complete":
                    code = _normalize_text(payload.get("code"))
                    publisher.complete_reauthentication(code)
                    self.service.social_accounts.update_credentials(
                        int(account["id"]), publisher.credentials
                    )
                    try:
                        publisher.verify_publish_access()
                    except SubstackReauthenticationRequired as exc:
                        raise PublisherError(
                            "Substack still requires confirmation. Request a new code and try again."
                        ) from exc
                    released_blocked = self.service.content_amplification.release_holds("substack")
                    released_step_up = self.service.content_amplification.release_step_up_holds("substack")
                    self.service.social_studio.release_holds("substack")
                    self._send_json(HTTPStatus.OK, {
                        "status": "verified",
                        "publish_access": True,
                        "released_step_up": released_step_up,
                        "released_blocked": released_blocked,
                        "message": "Substack publishing access confirmed. Held issues were rescheduled.",
                    })
                    return
                raise PublisherError("Choose start or complete for Substack confirmation.")
            except PublisherError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

        if self.path == "/api/social/accounts":
            if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
                return
            payload = self._read_json_payload()
            platform = _normalize_text(payload.get("platform")).lower()
            credentials = payload.get("credentials") if isinstance(payload.get("credentials"), dict) else {}
            substack_step_up: Optional[Dict[str, Any]] = None
            try:
                if platform == "bluesky":
                    publisher = BlueskyPublisher(credentials)
                    identity = publisher.verify()
                elif platform == "wordpress":
                    publisher = WordPressPublisher(credentials)
                    identity = publisher.verify()
                elif platform == "telegram":
                    publisher = TelegramPublisher(credentials)
                    identity = publisher.verify()
                    credentials["chat_username"] = identity.get("chat_username") or ""
                elif platform == "discord":
                    publisher = DiscordPublisher(credentials)
                    identity = publisher.verify()
                    credentials["guild_id"] = identity.get("guild_id") or ""
                    credentials["channel_id"] = identity.get("channel_id") or ""
                elif platform == "medium":
                    publisher = MediumPublisher(credentials)
                    identity = publisher.verify()
                elif platform == "substack":
                    publisher = SubstackPublisher(credentials)
                    identity = publisher.verify()
                    if identity.get("publication"):
                        credentials["publication"] = identity["publication"]
                    try:
                        publisher.verify_publish_access()
                    except SubstackReauthenticationRequired:
                        substack_step_up = publisher.start_reauthentication()
                    credentials = dict(publisher.credentials)
                elif platform == "flipboard":
                    publisher = FlipboardPublisher(credentials)
                    identity = publisher.verify()
                    credentials["username"] = identity.get("username") or ""
                elif platform == "reddit":
                    publisher = RedditPublisher(credentials, app=self.service.provider_apps.get("reddit"))
                    identity = publisher.verify()
                    credentials["username"] = identity.get("username") or ""
                    if identity.get("modhash"):
                        credentials["uh"] = identity["modhash"]
                else:
                    raise PublisherError("Connect this platform with its Connect button.")
                account = self.service.social_accounts.save(
                    platform=platform,
                    account_label=_normalize_text(payload.get("account_label")) or identity.get("username") or platform,
                    username=identity.get("username") or _normalize_text(payload.get("username")),
                    credentials=credentials,
                )
                if substack_step_up is not None:
                    method = _normalize_text(substack_step_up.get("method")).lower()
                    step_message = _normalize_text(substack_step_up.get("message")) or (
                        "Enter the code from your authenticator app."
                        if method == "totp" else
                        "Substack emailed a one-time confirmation code. Enter it below."
                    )
                    self._send_json(HTTPStatus.CONFLICT, {
                        "error": step_message,
                        "substack_step_up": {
                            "required": True,
                            "method": method,
                            "message": step_message,
                            "email": _normalize_text(substack_step_up.get("email")),
                        },
                    })
                    return
                self.service.content_amplification.release_holds(platform)
                self.service.content_amplification.release_step_up_holds(platform)
                self.service.social_studio.release_holds(platform)
            except PublisherError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, {"account": account})
            return

        if self.path in {
            "/api/social/schedule",
            "/api/social/schedule-window",
            "/api/social/clips/import",
            "/api/social/posts/cancel",
            "/api/social/posts/requeue",
            "/api/social/deliveries/retry",
        }:
            if not self._enforce_dashboard_security(required_role="operator", require_csrf=True):
                return
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                if self.path == "/api/social/clips/import":
                    clips = payload.get("clips") or []
                    if not isinstance(clips, list) or not clips or len(clips) > 500:
                        raise SocialStudioError("Provide between 1 and 500 clip records.")
                    result = self.service.social_studio.import_clips(clips, actor=actor)
                elif self.path == "/api/social/posts/cancel":
                    post_id = int(payload.get("post_id") or 0)
                    if post_id <= 0:
                        raise SocialStudioError("A valid post id is required.")
                    self.service.social_studio.cancel_post(post_id, actor=actor)
                    result = {"cancelled": post_id}
                elif self.path == "/api/social/posts/requeue":
                    raw_ids = payload.get("post_ids") or payload.get("post_id") or []
                    if not isinstance(raw_ids, list):
                        raw_ids = [raw_ids]
                    post_ids = []
                    for value in raw_ids:
                        try:
                            post_ids.append(int(value))
                        except (TypeError, ValueError):
                            continue
                    raw_platforms = payload.get("platforms") or []
                    if not isinstance(raw_platforms, list):
                        raw_platforms = [raw_platforms]
                    platforms = [
                        str(value).strip().lower() for value in raw_platforms
                        if str(value).strip()
                    ]
                    result = self.service.social_studio.requeue_failed_posts(
                        actor=actor,
                        post_ids=post_ids or None,
                        platforms=platforms or None,
                    )
                elif self.path == "/api/social/deliveries/retry":
                    post_id = int(payload.get("post_id") or 0)
                    if post_id <= 0:
                        raise SocialStudioError("A valid post id is required.")
                    raw_account = payload.get("account_id")
                    account_id = int(raw_account) if raw_account not in (None, "") else None
                    result = self.service.social_studio.retry_delivery(
                        post_id, account_id=account_id
                    )
                elif self.path == "/api/social/schedule-window":
                    platforms = payload.get("platforms") or list(ACTIVE_SOCIAL_PLATFORMS)
                    start_raw = _normalize_text(payload.get("start_date"))
                    start_date = date.fromisoformat(start_raw) if start_raw else None
                    result = self.service.social_studio.schedule_release_window(
                        guest_name=_normalize_text(payload.get("guest_name")),
                        platforms=platforms,
                        start_date=start_date,
                        actor=actor,
                    )
                else:
                    clip_id = int(payload.get("clip_id") or 0)
                    if clip_id <= 0:
                        raise SocialStudioError("A valid clip id is required.")
                    scheduled_raw = _normalize_text(payload.get("scheduled_for"))
                    if scheduled_raw:
                        scheduled_for = datetime.fromisoformat(
                            scheduled_raw.replace("Z", "+00:00")
                        )
                    else:
                        scheduled_for = datetime.now(timezone.utc) + timedelta(hours=1)
                    captions = payload.get("captions") if isinstance(payload.get("captions"), dict) else {}
                    result = self.service.social_studio.schedule_clip(
                        clip_id,
                        platforms=payload.get("platforms") or list(ACTIVE_SOCIAL_PLATFORMS),
                        scheduled_for=scheduled_for,
                        captions=captions,
                        actor=actor,
                        allow_local_media=True,
                    )
            except (SocialStudioError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/outreach/share-kits":
            payload = self._read_json_payload()
            episode_ids = payload.get("episode_ids") or []
            if not isinstance(episode_ids, list) or len(episode_ids) > 100:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Provide up to 100 episode ids."})
                return
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                result = self.service.create_guest_share_kits(episode_ids, actor=actor)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, result)
            return

        share_kit_send = re.fullmatch(r"/api/outreach/share-kits/(\d+)/send", urlsplit(self.path).path)
        if share_kit_send:
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                result = self.service.send_guest_share_kit(
                    int(share_kit_send.group(1)),
                    actor=actor,
                    subject=str(payload.get("subject") or ""),
                    body=str(payload.get("body") or ""),
                    additional_recipients=payload.get("additional_recipients") or [],
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/growth/experiments/ensure":
            actor = str((self._session_claims() or {}).get("sub") or "admin")
            self._send_json(HTTPStatus.OK, self.service.ensure_growth_experiments(actor=actor))
            return

        if self.path == "/api/system/catalog/reconcile":
            actor = str((self._session_claims() or {}).get("sub") or "admin")
            try:
                result = self.service.catalog_manager.reconcile(actor=actor)
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.service._invalidate_payload_cache("operations", "planning")
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/system/metadata-hygiene/apply":
            actor = str((self._session_claims() or {}).get("sub") or "admin")
            try:
                result = self.service.metadata_hygiene.apply_safe_fixes(actor=actor)
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.service._invalidate_payload_cache("operations", "planning")
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/partners/drafts/polish":
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                result = self.service.polish_partner_drafts(
                    actor=actor, dry_run=bool(payload.get("dry_run"))
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/partners/rescore":
            payload = self._read_json_payload()
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            result = self.service.rescore_partner_prospects(
                actor=actor, dry_run=bool(payload.get("dry_run"))
            )
            try:
                self.service._invalidate_payload_cache("operations", "planning")
            except Exception:
                pass
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/partners/discovery/run":
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                result = self.service.run_partner_discovery_cycle(
                    actor=actor, payload=self._read_json_payload()
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/partners/discovery/remove":
            payload = self._read_json_payload()
            prospect_ids = payload.get("prospect_ids") or []
            if not isinstance(prospect_ids, list):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "prospect_ids must be a list."})
                return
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            try:
                result = self.service.remove_partner_discovery_prospects(
                    prospect_ids, actor=actor, reason=_normalize_text(payload.get("reason"))
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/partners/engine/run":
            actor = str((self._session_claims() or {}).get("sub") or "operator")
            result = self.service.start_partner_engine_cycle(actor=actor)
            self._send_json(
                HTTPStatus.ACCEPTED if result.get("status") == "started" else HTTPStatus.OK,
                result,
            )
            return

        if self.path == "/api/partners":
            payload = self._read_json_payload()
            try:
                result = self.service.create_partner_prospect(
                    payload, actor=str((self._session_claims() or {}).get("sub") or "operator")
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, result)
            return

        if self.path in {"/api/partners/apollo-import/preview", "/api/partners/apollo-import"}:
            payload = self._read_json_payload()
            csv_text = str(payload.get("csv_text") or "")
            try:
                if self.path.endswith("/preview"):
                    result = self.service.preview_apollo_contacts_csv(csv_text)
                else:
                    result = self.service.import_apollo_contacts_csv(
                        csv_text, actor=str((self._session_claims() or {}).get("sub") or "operator")
                    )
            except (ValueError, PartnerIntelligenceError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/suggestions/") and self.path.endswith("/import"):
            value = self.path.removesuffix("/import").removeprefix("/api/partners/suggestions/")
            try:
                result = self.service.import_partner_suggestion(
                    int(value), actor=str((self._session_claims() or {}).get("sub") or "operator")
                )
            except (ValueError, PartnerIntelligenceError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, result)
            return

        close_partner = re.fullmatch(r"/api/partners/(\d+)/close", urlsplit(self.path).path)
        if close_partner:
            payload = self._read_json_payload(max_bytes=8_000)
            try:
                result = self.service.partner_intelligence.close_prospect(
                    int(close_partner.group(1)), reason=_normalize_text(payload.get("reason")),
                    actor=str((self._session_claims() or {}).get("sub") or "operator"),
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        evidence_review = re.fullmatch(r"/api/partners/(\d+)/evidence/(\d+)/(verify|reject|review)", urlsplit(self.path).path)
        if evidence_review:
            prospect_id, evidence_id, action = evidence_review.groups()
            payload = self._read_json_payload(max_bytes=8_000)
            try:
                result = self.service.partner_intelligence.review_evidence(
                    int(prospect_id), int(evidence_id),
                    decision={"verify": "verified", "reject": "rejected", "review": "review_required"}[action],
                    actor=str((self._session_claims() or {}).get("sub") or "operator"),
                    note=_normalize_text(payload.get("note")),
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/evidence"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/evidence"), "/api/partners/")
            if prospect_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid prospect id"})
                return
            try:
                result = self.service.add_partner_evidence(
                    prospect_id, self._read_json_payload(), actor=str((self._session_claims() or {}).get("sub") or "operator")
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/contact"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/contact"), "/api/partners/")
            if prospect_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid prospect id"})
                return
            try:
                result = self.service.set_partner_contact(prospect_id, self._read_json_payload(), actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/contact-research"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/contact-research"), "/api/partners/")
            if prospect_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid prospect id"})
                return
            try:
                result = self.service.add_partner_contact_research(
                    prospect_id, self._read_json_payload(), actor=str((self._session_claims() or {}).get("sub") or "operator")
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/research-contact"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/research-contact"), "/api/partners/")
            if prospect_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid prospect id"})
                return
            try:
                result = self.service.research_partner_contact(prospect_id, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/automate"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/automate"), "/api/partners/")
            try:
                if prospect_id is None:
                    raise PartnerIntelligenceError("Invalid prospect id")
                result = self.service.automate_partner_research(prospect_id, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/deep-research"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/deep-research"), "/api/partners/")
            try:
                if prospect_id is None:
                    raise PartnerIntelligenceError("Invalid prospect id")
                result = self.service.deepen_partner_research(prospect_id, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/analyze"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/analyze"), "/api/partners/")
            try:
                if prospect_id is None:
                    raise PartnerIntelligenceError("Invalid prospect id")
                result = self.service.analyze_partner_fit(prospect_id, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/select-best-contact"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/select-best-contact"), "/api/partners/")
            try:
                if prospect_id is None:
                    raise PartnerIntelligenceError("Invalid prospect id")
                result = self.service.select_best_partner_contact(
                    prospect_id, actor=str((self._session_claims() or {}).get("sub") or "operator")
                )
            except (ValueError, PartnerIntelligenceError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/select-contact"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/select-contact"), "/api/partners/")
            try:
                if prospect_id is None:
                    raise PartnerIntelligenceError("Invalid prospect id")
                candidate_id = int(self._read_json_payload().get("candidate_id") or 0)
                result = self.service.select_partner_contact(prospect_id, candidate_id, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except (ValueError, PartnerIntelligenceError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/draft"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/draft"), "/api/partners/")
            if prospect_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid prospect id"})
                return
            try:
                result = self.service.draft_partner_pitch(
                    prospect_id, actor=str((self._session_claims() or {}).get("sub") or "operator"),
                    preferences=self._read_json_payload(),
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/draft-recipients"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/draft-recipients"), "/api/partners/")
            if prospect_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid prospect id"})
                return
            payload = self._read_json_payload()
            candidate_ids = payload.get("candidate_ids") if isinstance(payload.get("candidate_ids"), list) else []
            preferences = {
                "template_id": payload.get("template_id"),
                "tone": payload.get("tone"),
            }
            try:
                result = self.service.draft_partner_pitches_for_recipients(
                    prospect_id, actor=str((self._session_claims() or {}).get("sub") or "operator"),
                    candidate_ids=candidate_ids, preferences=preferences,
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partner-pitches/") and self.path.endswith("/quality-review"):
            draft_id = self._extract_record_id(self.path.removesuffix("/quality-review"), "/api/partner-pitches/")
            if draft_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid pitch draft id"})
                return
            try:
                result = self.service.record_partner_quality_review(
                    draft_id, self._read_json_payload(),
                    actor=str((self._session_claims() or {}).get("sub") or "operator"),
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partner-pitches/") and self.path.endswith("/review"):
            draft_id = self._extract_record_id(self.path.removesuffix("/review"), "/api/partner-pitches/")
            if draft_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid pitch draft id"})
                return
            try:
                result = self.service.review_partner_pitch(
                    draft_id, self._read_json_payload(), actor=str((self._session_claims() or {}).get("sub") or "operator")
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partner-pitches/") and self.path.endswith("/edit"):
            draft_id = self._extract_record_id(self.path.removesuffix("/edit"), "/api/partner-pitches/")
            try:
                if draft_id is None:
                    raise PartnerIntelligenceError("Invalid pitch draft id")
                result = self.service.update_partner_pitch(draft_id, self._read_json_payload(), actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partner-pitches/") and self.path.endswith("/select"):
            draft_id = self._extract_record_id(self.path.removesuffix("/select"), "/api/partner-pitches/")
            try:
                if draft_id is None:
                    raise PartnerIntelligenceError("Invalid pitch draft id")
                result = self.service.select_partner_pitch(draft_id, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partner-pitches/") and self.path.endswith("/approve-handoff"):
            draft_id = self._extract_record_id(self.path.removesuffix("/approve-handoff"), "/api/partner-pitches/")
            try:
                if draft_id is None:
                    raise PartnerIntelligenceError("Invalid pitch draft id")
                result = self.service.approve_and_handoff_partner_pitch(draft_id, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partner-pitches/") and self.path.endswith("/handoff"):
            draft_id = self._extract_record_id(self.path.removesuffix("/handoff"), "/api/partner-pitches/")
            try:
                if draft_id is None:
                    raise PartnerIntelligenceError("Invalid pitch draft id")
                result = self.service.handoff_partner_pitch(draft_id, actor=str((self._session_claims() or {}).get("sub") or "operator"))
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partner-pitches/") and self.path.endswith("/follow-up"):
            draft_id = self._extract_record_id(self.path.removesuffix("/follow-up"), "/api/partner-pitches/")
            try:
                if draft_id is None:
                    raise PartnerIntelligenceError("Invalid pitch draft id")
                payload = self._read_json_payload()
                result = self.service.draft_partner_follow_up(
                    draft_id,
                    actor=str((self._session_claims() or {}).get("sub") or "operator"),
                    force=bool(payload.get("force")),
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/partners/replies/sync":
            try:
                result = self.service.sync_partner_replies(
                    actor=str((self._session_claims() or {}).get("sub") or "operator")
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/partners/") and self.path.endswith("/outcomes"):
            prospect_id = self._extract_record_id(self.path.removesuffix("/outcomes"), "/api/partners/")
            if prospect_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid prospect id"})
                return
            try:
                result = self.service.record_partner_outcome(
                    prospect_id, self._read_json_payload(), actor=str((self._session_claims() or {}).get("sub") or "operator")
                )
            except PartnerIntelligenceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/identity-merge":
            payload = self._read_json_payload()
            try:
                result = self.service.database.merge_guest_identities(
                    int(payload.get("survivor_id")),
                    int(payload.get("duplicate_id")),
                    actor=str((self._session_claims() or {}).get("sub") or "operator"),
                    reason=_normalize_text(payload.get("reason")),
                    correlation_id=_normalize_text(payload.get("correlation_id")),
                )
            except (TypeError, ValueError, RuntimeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.service._invalidate_payload_cache("guests", "guests_lite", "operations", "planning")
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/identity-shared-inbox":
            payload = self._read_json_payload()
            try:
                result = self.service.database.confirm_shared_contact_email(
                    _normalize_text(payload.get("email")),
                    actor=str((self._session_claims() or {}).get("sub") or "operator"),
                    reason=_normalize_text(payload.get("reason")),
                    label=_normalize_text(payload.get("label")),
                )
            except (TypeError, ValueError, RuntimeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.service._invalidate_payload_cache("guests", "guests_lite", "operations", "planning")
            self._send_json(HTTPStatus.OK, {"shared_inbox": result})
            return

        if self.path == "/api/intake":
            if not self._is_authorized_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized intake request"})
                return

            try:
                payload = self._read_json_payload(max_bytes=MAX_INTAKE_REQUEST_BYTES)
                guest = self.service.create_intake_submission(payload)
            except (WebInterfaceError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                message = str(exc) if isinstance(exc, WebInterfaceError) else "Please submit a valid application request."
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": message})
                return

            self._send_json(
                HTTPStatus.CREATED,
                {
                    "message": "Thank you for applying. Your submission has been received.",
                    "application": {
                        "reference": f"MT-{int(guest.get('id') or 0):06d}",
                        "submission_mode": _normalize_text(guest.get("submission_mode")) or "self_application",
                    },
                },
            )
            return

        if self.path == "/api/booking/confirm":
            try:
                payload = self._read_json_payload(max_bytes=16_000)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            try:
                interview = self.service.create_public_booking(
                    _normalize_text(payload.get("token")),
                    payload,
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(
                HTTPStatus.CREATED,
                {
                    "message": "Your Soulful Conversation has been booked.",
                    "interview": interview,
                },
            )
            return

        if self.path == "/api/import":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            try:
                fields, files = self._read_multipart_form_data()
                uploaded_file = files.get("file")
                if not uploaded_file:
                    raise WebInterfaceError("Please choose a CSV or Excel file to import.")

                result = self.service.import_guest_file(
                    uploaded_file["filename"],
                    uploaded_file["content"],
                    encoding=fields.get("encoding", "utf-8"),
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/interviews":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            payload = self._read_json_payload()
            try:
                interview = self.service.create_interview(payload)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.CREATED, interview)
            return

        if self.path == "/api/exports":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            payload = self._read_json_payload()
            try:
                content, filename, content_type = self.service.export_records(
                    payload.get("list_name", ""),
                    payload.get("fields", []),
                    payload.get("format", "csv"),
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_file(HTTPStatus.OK, content, filename=filename, content_type=content_type)
            return

        if self.path == "/api/system/backup":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            try:
                content, filename, content_type = self.service.export_system_backup()
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except Exception:
                logger.exception("System backup generation failed")
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Backup generation failed. Please try again or contact an administrator."},
                )
                return

            self._send_file(HTTPStatus.OK, content, filename=filename, content_type=content_type)
            return

        if self.path == "/api/episodes":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            payload = self._read_json_payload()
            try:
                episode = self.service.create_episode(payload)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.CREATED, episode)
            return

        if self.path == "/api/episodes/import":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            try:
                _, files = self._read_multipart_form_data()
                uploaded_file = files.get("file")
                if not uploaded_file:
                    raise WebInterfaceError("Please choose an episode CSV file to import.")

                result = self.service.import_episode_file(
                    uploaded_file["filename"],
                    uploaded_file["content"],
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/guests/research-bulk":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            payload = self._read_json_payload()
            try:
                result = self.service.bulk_research_guests(int(payload.get("limit", BULK_GUEST_RESEARCH_BATCH_SIZE) or BULK_GUEST_RESEARCH_BATCH_SIZE))
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/ask-mirror-talk/sync":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            payload = self._read_json_payload()
            try:
                result = self.service.sync_ask_mirror_talk_transcripts(
                    overwrite_existing=bool(payload.get("overwrite_existing")),
                    limit=int(payload.get("limit", 1000) or 1000),
                    search=_normalize_text(payload.get("search")),
                    preview_only=bool(payload.get("preview_only")),
                    approved_matches=(
                        payload.get("approved_matches")
                        if isinstance(payload.get("approved_matches"), list)
                        else None
                    ),
                    require_explicit_approval=True,
                    actor=str((self._session_claims() or {}).get("sub") or "operator"),
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/reminders/send-weekly":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            payload = self._read_json_payload()
            reference_value = _normalize_text(payload.get("reference"))
            dry_run = bool(payload.get("dry_run"))
            reference = self.service._parse_datetime(reference_value) if reference_value else None

            try:
                result = self.service.send_due_weekly_reminders(reference=reference, dry_run=dry_run)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/outbox/") and self.path.endswith("/retry"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            outbox_id = self._extract_record_id(self.path.removesuffix("/retry"), "/api/outbox/")
            if outbox_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid outbox id"})
                return
            try:
                result = self.service.retry_dead_letter_email(outbox_id)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if self.path == "/api/google-calendar/sync":
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            payload = self._read_json_payload()
            proposal_ids = payload.get("proposal_ids") or []
            if proposal_ids:
                try:
                    result = self.service.apply_calendar_reconciliation_proposals(
                        int(item) for item in proposal_ids
                    )
                except (TypeError, ValueError, WebInterfaceError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, result)
                return
            reference_value = _normalize_text(payload.get("reference"))
            reference = self.service._parse_datetime(reference_value) if reference_value else None
            configured_days_ahead = os.environ.get(
                GOOGLE_CALENDAR_DAYS_AHEAD_ENV_VAR,
                str(DEFAULT_GOOGLE_CALENDAR_SYNC_DAYS_AHEAD),
            ).strip() or str(DEFAULT_GOOGLE_CALENDAR_SYNC_DAYS_AHEAD)
            days_ahead = int(payload.get("days_ahead", configured_days_ahead) or configured_days_ahead)
            query = _normalize_text(payload.get("query"))
            dry_run = bool(payload.get("dry_run"))

            try:
                result = self.service.sync_google_calendar_interviews(
                    days_ahead=days_ahead,
                    reference=reference,
                    query=query,
                    dry_run=dry_run,
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, result)
            return

        if (
            self.path.startswith("/api/guests/")
            and self.path.endswith("/status")
            and not self.path.endswith("/application-status")
        ):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_guest_id(self.path, suffix="/status")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            payload = self._read_json_payload()
            try:
                guest = self.service.update_guest_status(
                    guest_id,
                    payload.get("status", ""),
                    payload.get("skip_reason", ""),
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, guest)
            return

        if self.path.startswith("/api/guests/") and self.path.endswith("/application-status"):
            guest_id = self._extract_guest_id(self.path, suffix="/application-status")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return
            payload = self._read_json_payload()
            try:
                application = self.service.update_guest_application_status(
                    guest_id,
                    _normalize_text(payload.get("status")),
                    reason=_normalize_text(payload.get("reason")),
                    actor=str((self._session_claims() or {}).get("sub") or "operator"),
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, application)
            return

        if self.path.startswith("/api/guests/") and self.path.endswith("/research"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_guest_id(self.path, suffix="/research")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            try:
                guest = self.service.research_guest(guest_id)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, guest)
            return

        if self.path.startswith("/api/guests/") and self.path.endswith("/research-with-search"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_guest_id(self.path, suffix="/research-with-search")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            try:
                guest = self.service.retry_guest_research_with_search(guest_id)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, guest)
            return

        if self.path.startswith("/api/guests/") and self.path.endswith("/resend-personal-application"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_guest_id(self.path, suffix="/resend-personal-application")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            try:
                guest = self.service.resend_guest_personal_application_email(guest_id)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, guest)
            return

        if self.path.startswith("/api/guests/") and self.path.endswith("/resend-booking-link"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_guest_id(self.path, suffix="/resend-booking-link")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            try:
                guest = self.service.resend_guest_booking_link(guest_id)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, guest)
            return

        if self.path.startswith("/api/guests/") and self.path.endswith("/move-to-planning"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_guest_id(self.path, suffix="/move-to-planning")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            try:
                episode = self.service.create_episode_from_guest(guest_id)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except (sqlite3.Error, RuntimeError, ValueError):
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Planning handoff could not be confirmed. Refresh Planning before retrying."},
                )
                return

            self._send_json(HTTPStatus.OK, episode)
            return

        if self.path.startswith("/api/guests/") and not self.path.endswith("/email-decision") and not self.path.endswith("/email-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_guest_id(self.path)
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            payload = self._read_json_payload()
            try:
                guest = self.service.update_guest(guest_id, payload)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, guest)
            return

        if self.path.startswith("/api/guests/") and self.path.endswith("/email-decision"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            guest_id = self._extract_guest_id(self.path, suffix="/email-decision")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            payload = self._read_json_payload()
            try:
                guest = self.service.send_guest_decision_email_message(
                    guest_id,
                    payload.get("status", ""),
                    payload.get("subject", ""),
                    payload.get("body", ""),
                    payload.get("custom_message", ""),
                    payload.get("additional_recipients", []),
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, guest)
            return

        if self.path.startswith("/api/guests/") and self.path.endswith("/email-template"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            guest_id = self._extract_guest_id(self.path, suffix="/email-template")
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            payload = self._read_json_payload()
            try:
                template = self.service.get_guest_decision_email_template(
                    guest_id,
                    payload.get("status", ""),
                    payload.get("variant", ""),
                    tailor=bool(payload.get("tailor")),
                    representative_copied=bool(payload.get("representative_copied")),
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, template)
            return

        if self.path.startswith("/api/interviews/"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            if self.path.endswith("/move-to-planning"):
                interview_id = self._extract_record_id(self.path[: -len("/move-to-planning")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                payload = self._read_json_payload()
                try:
                    episode = self.service.create_episode_from_interview(
                        interview_id,
                        complete_interview=bool(payload.get("complete_interview")),
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                except (sqlite3.Error, RuntimeError, ValueError):
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": "Planning handoff could not be confirmed. Refresh Planning before retrying."},
                    )
                    return

                self._send_json(HTTPStatus.OK, episode)
                return

            if self.path.endswith("/push-to-calendar"):
                interview_id = self._extract_record_id(self.path[: -len("/push-to-calendar")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                try:
                    interview = self.service.push_interview_to_google_calendar(interview_id)
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, interview)
                return

            if self.path.endswith("/create-calendar-event"):
                interview_id = self._extract_record_id(self.path[: -len("/create-calendar-event")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                try:
                    interview = self.service.create_interview_google_calendar_event(interview_id)
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, interview)
                return

            if self.path.endswith("/remove-from-calendar"):
                interview_id = self._extract_record_id(self.path[: -len("/remove-from-calendar")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                try:
                    interview = self.service.remove_interview_from_google_calendar(interview_id)
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                except Exception:  # pragma: no cover - defensive API guard
                    logger.exception("Google Calendar removal failed for interview_id=%s", interview_id)
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": "Google Calendar removal failed. Please try again or contact an administrator."},
                    )
                    return

                self._send_json(HTTPStatus.OK, interview)
                return

            if self.path.endswith("/send-reminder"):
                interview_id = self._extract_record_id(self.path[: -len("/send-reminder")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                payload = self._read_json_payload()
                try:
                    interview = self.service.send_interview_reminder(
                        interview_id,
                        payload.get("subject", ""),
                        payload.get("body", ""),
                        payload.get("additional_recipients") or [],
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, interview)
                return

            if self.path.endswith("/send-booking-confirmation"):
                interview_id = self._extract_record_id(self.path[: -len("/send-booking-confirmation")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                payload = self._read_json_payload()
                try:
                    interview = self.service.send_interview_booking_confirmation(
                        interview_id,
                        payload.get("subject", ""),
                        payload.get("body", ""),
                        payload.get("additional_recipients") or [],
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, interview)
                return

            if self.path.endswith("/send-reschedule-link"):
                interview_id = self._extract_record_id(self.path[: -len("/send-reschedule-link")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                payload = self._read_json_payload()
                try:
                    interview = self.service.send_interview_reschedule_link(
                        interview_id,
                        payload.get("subject", ""),
                        payload.get("body", ""),
                        payload.get("proposal_mode", "open_calendar"),
                        payload.get("proposed_times", []),
                        payload.get("proposal_timezone", ""),
                        actor=str((self._session_claims() or {}).get("sub") or "operator"),
                        additional_recipients=payload.get("additional_recipients") or [],
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, interview)
                return

            if self.path.endswith("/send-cancellation"):
                interview_id = self._extract_record_id(self.path[: -len("/send-cancellation")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                payload = self._read_json_payload()
                try:
                    interview = self.service.send_interview_cancellation(
                        interview_id,
                        payload.get("subject", ""),
                        payload.get("body", ""),
                        payload.get("additional_recipients") or [],
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, interview)
                return

            if self.path.endswith("/send-appreciation"):
                interview_id = self._extract_record_id(self.path[: -len("/send-appreciation")], "/api/interviews/")
                if interview_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                    return

                payload = self._read_json_payload()
                try:
                    interview = self.service.send_interview_appreciation(
                        interview_id,
                        payload.get("subject", ""),
                        payload.get("body", ""),
                        payload.get("additional_recipients", []),
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, interview)
                return

            interview_id = self._extract_record_id(self.path, "/api/interviews/")
            if interview_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                return

            payload = self._read_json_payload()
            try:
                interview = self.service.update_interview(interview_id, payload)
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, interview)
            return

        if self.path.startswith("/api/episodes/"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return

            if self.path.endswith("/recommendation-feedback"):
                episode_id = self._extract_record_id(
                    self.path[: -len("/recommendation-feedback")],
                    "/api/episodes/",
                )
                if episode_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                    return
                payload = self._read_json_payload()
                claims = self._session_claims() or {}
                try:
                    result = self.service.update_scheduling_recommendation_feedback(
                        episode_id,
                        payload,
                        actor=_normalize_text(claims.get("sub")) or "dashboard",
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, result)
                return

            if self.path.endswith("/send-release-email"):
                episode_id = self._extract_record_id(self.path[: -len("/send-release-email")], "/api/episodes/")
                if episode_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                    return

                payload = self._read_json_payload()
                try:
                    episode = self.service.send_episode_release_email(
                        episode_id,
                        payload.get("subject", ""),
                        payload.get("body", ""),
                        payload.get("additional_recipients", []),
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, episode)
                return

            if self.path.endswith("/schedule-release-heads-up"):
                episode_id = self._extract_record_id(
                    self.path[: -len("/schedule-release-heads-up")], "/api/episodes/"
                )
                if episode_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                    return
                payload = self._read_json_payload()
                claims = self._session_claims() or {}
                try:
                    result = self.service.schedule_episode_release_heads_up(
                        episode_id, payload.get("subject", ""), payload.get("body", ""),
                        actor=_normalize_text(claims.get("sub")) or "dashboard",
                        additional_recipients=payload.get("additional_recipients") or [],
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, result)
                return

            if self.path.endswith("/send-appreciation"):
                episode_id = self._extract_record_id(self.path[: -len("/send-appreciation")], "/api/episodes/")
                if episode_id is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                    return

                payload = self._read_json_payload()
                try:
                    episode = self.service.send_episode_appreciation(
                        episode_id,
                        payload.get("subject", ""),
                        payload.get("body", ""),
                        payload.get("additional_recipients", []),
                    )
                except WebInterfaceError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, episode)
                return

            episode_id = self._extract_record_id(self.path, "/api/episodes/")
            if episode_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return

            payload = self._read_json_payload()
            try:
                episode = self.service.update_episode(episode_id, payload)
            except EpisodeConflictError as exc:
                current = self.service._summarize_episode_for_list(
                    self.service._normalize_episode_record(exc.current)
                )
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": str(exc),
                        "conflict": {
                            "entity": "episode",
                            "id": episode_id,
                            "current": current,
                            "current_row_version": current.get("row_version"),
                            "updated_at": current.get("updated_at"),
                        },
                    },
                )
                return
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, episode)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._enforce_dashboard_security(required_role="admin", require_csrf=True):
            return
        request_path = urlsplit(self.path).path
        if request_path.startswith("/api/social/accounts/"):
            try:
                account_id = int(request_path.rsplit("/", 1)[-1])
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid account id"})
                return
            self.service.social_accounts.delete(account_id)
            self._send_json(HTTPStatus.OK, {"deleted": account_id})
            return
        artifact_match = re.fullmatch(r"/api/guests/(\d+)/ai-artifacts/(\d+)", request_path)
        if artifact_match:
            actor = str((self._session_claims() or {}).get("sub") or "admin")
            try:
                result = self.service.delete_guest_ai_artifact(
                    int(artifact_match.group(1)), int(artifact_match.group(2)), actor=actor
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return
        category_match = re.fullmatch(r"/api/guests/(\d+)/ai-data/([a-z_]+)", request_path)
        if category_match:
            actor = str((self._session_claims() or {}).get("sub") or "admin")
            try:
                result = self.service.delete_guest_ai_category(
                    int(category_match.group(1)), category_match.group(2), actor=actor
                )
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return
        if request_path == "/api/analytics-connectors/google":
            actor = str((self._session_claims() or {}).get("sub") or "admin")
            query = self._query_params(self.path)
            connection_id = query.get("connection_id")
            try:
                result = self.service.disconnect_google_analytics(
                    actor=actor,
                    connection_id=int(connection_id) if connection_id else None,
                )
            except AnalyticsConnectorError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return
        if self.path.startswith("/api/guests/"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            guest_id = self._extract_guest_id(self.path)
            if guest_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid guest id"})
                return

            payload = self._read_json_payload()
            try:
                result = self.service.delete_guest(guest_id, payload.get("confirm_name", ""))
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, result)
            return

        if self.path.startswith("/api/interviews/"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            interview_id = self._extract_record_id(self.path, "/api/interviews/")
            if interview_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid interview id"})
                return
            payload = self._read_json_payload()
            try:
                self._send_json(HTTPStatus.OK, self.service.delete_interview(interview_id, payload.get("confirm_label", "")))
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if self.path.startswith("/api/episodes/"):
            if not self._is_authorized_dashboard_request():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
                return
            episode_id = self._extract_record_id(self.path, "/api/episodes/")
            if episode_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid episode id"})
                return
            payload = self._read_json_payload()
            try:
                self._send_json(HTTPStatus.OK, self.service.delete_episode(episode_id, payload.get("confirm_label", "")))
            except WebInterfaceError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        """Silence default request logging."""

    def _read_json_payload(self, *, max_bytes: Optional[int] = None) -> Dict[str, Any]:
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError) as exc:
            raise WebInterfaceError("Invalid request size.") from exc
        if content_length < 0:
            raise WebInterfaceError("Invalid request size.")
        if max_bytes is not None and content_length > max_bytes:
            raise WebInterfaceError("This application is too large to submit. Please shorten your answers and try again.")
        if content_length == 0:
            return {}

        raw_data = self.rfile.read(content_length)
        payload = json.loads(raw_data.decode("utf-8"))
        if not isinstance(payload, dict):
            raise WebInterfaceError("Please submit the application as a JSON object.")
        return payload

    @staticmethod
    def _query_params(path: str) -> Dict[str, str]:
        """Parse simple query parameters from a request path."""
        query = urlsplit(path).query
        return {key: value for key, value in parse_qsl(query, keep_blank_values=True)}

    def _read_multipart_form_data(self) -> tuple[Dict[str, str], Dict[str, Dict[str, Any]]]:
        content_length = int(self.headers.get("Content-Length", "0"))
        if content_length == 0:
            raise WebInterfaceError("Upload request was empty.")

        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            raise WebInterfaceError("Upload request must use multipart form data.")

        raw_data = self.rfile.read(content_length)
        message = BytesParser(policy=default).parsebytes(
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + raw_data
        )

        fields: Dict[str, str] = {}
        files: Dict[str, Dict[str, Any]] = {}

        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue

            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b""

            if filename:
                files[name] = {
                    "filename": filename,
                    "content": payload,
                    "content_type": part.get_content_type(),
                }
                continue

            charset = part.get_content_charset() or "utf-8"
            fields[name] = payload.decode(charset, errors="replace").strip()

        return fields, files

    def _serve_social_media(self, request_path: str, *, head_only: bool = False) -> None:
        """Serve a staged clip to a platform through a signed, expiring link."""
        parts = request_path.strip("/").split("/")
        if len(parts) == 8 and parts[1] == "carousel":
            _, _, episode_id, platform, index, expires, token, filename = parts
            store = self.service.social_media
            if not store.verify_carousel(episode_id, platform, index, expires, token, filename):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "This media link is invalid or expired"})
                return
            wants_jpeg = filename.lower().endswith((".jpg", ".jpeg"))
            try:
                payload = self.service.content_amplification.carousel_slide_bytes(
                    int(episode_id), platform, int(index), jpeg=wants_jpeg,
                )
            except (ValueError, IndexError):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Media not found"})
                return
            except Exception:
                logger.exception("Carousel slide media rendering failed")
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Media could not be encoded"})
                return
            self._send_inline_png(
                payload, filename=filename,
                content_type="image/jpeg" if wants_jpeg else "image/png",
                head_only=head_only,
            )
            return
        if len(parts) == 6 and parts[1] == "post":
            _, _, post_id, expires, token, filename = parts
            store = self.service.social_media
            if not post_id.isdigit() or not store.verify_post(post_id, expires, token, filename):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "This media link is invalid or expired"})
                return
            self._stream_media(store.post_path_for(int(post_id)))
            return
        if len(parts) != 5:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Media not found"})
            return
        _, clip, expires, token, filename = parts
        store = self.service.social_media
        if not clip.isdigit() or not store.verify(clip, expires, token, filename):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "This media link is invalid or expired"})
            return
        self._stream_media(store.path_for(int(clip)))

    def _stream_media(self, path: Path) -> None:
        if not path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Media not found"})
            return
        size = path.stat().st_size
        range_header = self.headers.get("Range", "")
        requested = parse_range(range_header, size) if range_header else None
        if range_header and requested is None:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start, end = requested if requested else (0, size - 1)
        length = end - start + 1
        self.send_response(HTTPStatus.PARTIAL_CONTENT if requested else HTTPStatus.OK)
        self._send_cors_headers(self.headers.get("Origin"))
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "private, max-age=0, no-store")
        if requested:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if getattr(self, "command", "GET") == "HEAD":
            return
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _serve_static(
        self, relative_path: str, set_session_cookie: bool = False, head_only: bool = False,
    ) -> None:
        safe_path = (STATIC_DIR / relative_path).resolve()
        if not safe_path.is_file() or STATIC_DIR.resolve() not in safe_path.parents and safe_path != STATIC_DIR.resolve():
            if head_only:
                self.send_response(HTTPStatus.NOT_FOUND)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Static file not found"})
            return

        data = safe_path.read_bytes()
        content_type, _ = mimetypes.guess_type(safe_path.name)
        self.send_response(HTTPStatus.OK)
        self._send_cors_headers(self.headers.get("Origin"))
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        versioned = bool(self._query_params(self.path).get("v")) and safe_path.suffix.lower() not in {".html"}
        if versioned:
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        else:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        if set_session_cookie and self._session_should_rotate():
            self._send_dashboard_session_cookies()
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _redirect(self, location: str, *, visitor_cookie: str = "") -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        if visitor_cookie:
            self.send_header(
                "Set-Cookie",
                f"mt_vid={visitor_cookie}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"
                + ("; Secure" if _is_production() or self._request_is_secure() else ""),
            )
        self.end_headers()

    def _send_dashboard_session_cookies(
        self, *, role: Optional[str] = None, subject: Optional[str] = None,
        account_id: Optional[int] = None, auth_version: Optional[int] = None,
    ) -> None:
        current_claims = self._session_claims() or {}
        effective_role = role or str(current_claims.get("role") or os.environ.get(DASHBOARD_ROLE_ENV_VAR, "admin"))
        effective_subject = subject or str(current_claims.get("sub") or "dashboard")
        token, claims = self.__class__._session_signer.issue(
            role=effective_role.strip().lower() or "admin", subject=effective_subject,
            account_id=account_id if account_id is not None else current_claims.get("aid"),
            auth_version=auth_version if auth_version is not None else current_claims.get("av"),
        )
        secure = "; Secure" if _is_production() or self._request_is_secure() else ""
        max_age = self.__class__._session_signer.ttl_seconds
        self.send_header(
            "Set-Cookie",
            f"dashboard_session={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={max_age}{secure}",
        )
        self.send_header(
            "Set-Cookie",
            f"dashboard_csrf={claims['csrf']}; SameSite=Strict; Path=/; Max-Age={max_age}{secure}",
        )

    def _request_is_secure(self) -> bool:
        forwarded_proto = (self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
        if forwarded_proto:
            return forwarded_proto == "https"
        host = (self.headers.get("Host") or "").split(":", 1)[0].lower()
        return host not in {"", "localhost", "127.0.0.1", "::1"}

    def _client_identity(self) -> str:
        forwarded = (self.headers.get("X-Forwarded-For") or "").split(",", 1)[0].strip()
        if forwarded:
            return forwarded
        return str(self.client_address[0]) if self.client_address else "unknown"

    def _visitor_context(self) -> tuple[str, str, bool]:
        """Return (visitor_hash, new_cookie_to_set, is_bot) without storing raw identity."""
        cookie = self._cookies().get("mt_vid")
        existing = cookie.value.strip() if cookie else ""
        if not re.fullmatch(r"[0-9a-f]{24,64}", existing):
            existing = ""
        new_cookie = ""
        if existing:
            visitor_hash = existing
        else:
            visitor_hash = normalized_visitor_hash(
                cookie_value="",
                ip=self._client_identity(),
                user_agent=self.headers.get("User-Agent", ""),
            )
            new_cookie = visitor_hash
        is_bot = is_bot_user_agent(self.headers.get("User-Agent", ""))
        return visitor_hash, new_cookie, is_bot

    @staticmethod
    def _newsletter_unsubscribe_html(
        *, token: str = "", preview: Optional[Dict[str, Any]] = None,
        message: str = "", error: str = "",
    ) -> str:
        """Render the public, prefetch-safe newsletter unsubscribe confirmation page."""
        if message:
            body = (
                f"<h1>{html_escape(message)}</h1>"
                "<p>You will not receive future Mirror Talk newsletter emails.</p>"
                '<p><a href="/">Return to Mirror Talk</a></p>'
            )
        elif error:
            body = (
                "<h1>Unsubscribe link unavailable</h1>"
                f"<p>{html_escape(error)}</p>"
                '<p>If you keep receiving emails you do not want, reply to any Mirror Talk email and ask us to remove your address.</p>'
            )
        elif preview:
            address = html_escape(str(preview.get("masked_email") or "this email address"))
            name_line = f" for {html_escape(str(preview.get('name') or ''))}" if preview.get("name") else ""
            if str(preview.get("status") or "") == "unsubscribed":
                body = (
                    f"<h1>Already unsubscribed</h1>"
                    f"<p>{address}{name_line} is already on the do-not-send list.</p>"
                )
            else:
                body = (
                    "<h1>Unsubscribe from Mirror Talk newsletters?</h1>"
                    f"<p>Confirm that you want to stop newsletter emails to {address}{name_line}.</p>"
                    '<form method="post" action="/newsletter/unsubscribe">'
                    f'<input type="hidden" name="token" value="{html_escape(token)}">'
                    '<button type="submit">Unsubscribe</button>'
                    "</form>"
                    "<p>This link is checked before unsubscribing so email security scanners do not remove you by accident.</p>"
                )
        else:
            body = "<h1>Unsubscribe from Mirror Talk</h1><p>Use the link from your Mirror Talk email.</p>"
        return (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>Unsubscribe · Mirror Talk</title>"
            "<style>body{margin:0;background:#f4efe9;color:#241b18;font-family:Arial,sans-serif}"
            "main{max-width:560px;margin:48px auto;padding:32px;background:#fffaf3;"
            "border:1px solid #e1d6cb;border-radius:18px}button{background:#b53b0b;color:#fff;"
            "border:0;border-radius:999px;padding:12px 22px;font-weight:700;cursor:pointer}"
            "a{color:#8f2d08}p{line-height:1.6}</style></head><body><main>"
            f"{body}</main></body></html>"
        )

    @staticmethod
    def _partner_opt_out_html(
        *, draft_id: int = 0, outbox_id: int = 0, signature: str = "",
        message: str = "", error: str = "",
    ) -> str:
        """Render the confirmation page for partner outreach opt-out links."""
        if message:
            body = (
                f"<h1>{html_escape(message)}</h1>"
                '<p><a href="https://mirrortalkpodcast.com/">Return to Mirror Talk</a></p>'
            )
        elif error:
            body = (
                "<h1>Opt-out link unavailable</h1>"
                f"<p>{html_escape(error)}</p>"
                "<p>If you keep receiving outreach emails you do not want, reply to the message and ask to be removed.</p>"
            )
        else:
            action = html_escape(
                f"/api/partner-outreach/opt-out?d={int(draft_id)}&o={int(outbox_id)}&s={signature}"
            )
            body = (
                "<h1>Opt out of Mirror Talk outreach?</h1>"
                "<p>Confirm that you do not want to receive further partnership or guest outreach emails from Mirror Talk.</p>"
                f'<form method="post" action="{action}">'
                '<button type="submit">Confirm opt-out</button>'
                "</form>"
                "<p>Email link scanners only load this page; opting out happens after you confirm.</p>"
            )
        return (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>Opt out · Mirror Talk</title>"
            "<style>body{margin:0;background:#f4efe9;color:#241b18;font-family:Arial,sans-serif}"
            "main{max-width:560px;margin:48px auto;padding:32px;background:#fffaf3;"
            "border:1px solid #e1d6cb;border-radius:18px}button{background:#b53b0b;color:#fff;"
            "border:0;border-radius:999px;padding:12px 22px;font-weight:700;cursor:pointer}"
            "a{color:#8f2d08}p{line-height:1.6}</style></head><body><main>"
            f"{body}</main></body></html>"
        )

    def _send_tracking_pixel(self) -> None:
        payload = b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
        self.send_response(HTTPStatus.OK)
        self._send_cors_headers(None)
        self.send_header("Content-Type", "image/gif")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _send_html(
        self, status: HTTPStatus, payload: str, *, visitor_cookie: str = "",
        content_security_policy: str = "",
    ) -> None:
        response = payload.encode("utf-8")
        self._custom_content_security_policy = content_security_policy or (
            "default-src 'none'; img-src https: data:; style-src 'unsafe-inline'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        self.send_response(status)
        self._send_cors_headers(None)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if visitor_cookie:
            self.send_header(
                "Set-Cookie",
                f"mt_vid={visitor_cookie}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"
                + ("; Secure" if _is_production() or self._request_is_secure() else ""),
            )
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        try:
            self.wfile.write(response)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _cookies(self) -> SimpleCookie:
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except Exception:
            return SimpleCookie()
        return cookies

    def _session_claims(self) -> Optional[Dict[str, Any]]:
        cookie = self._cookies().get("dashboard_session")
        if not cookie:
            return None
        try:
            claims = self.__class__._session_signer.verify(cookie.value)
            if claims.get("aid") is not None:
                account = self.service.accounts.session_account(int(claims["aid"]))
                if not account or int(account["auth_version"]) != int(claims.get("av") or 0):
                    return None
                claims["role"] = account["role"]
                claims["sub"] = account["username"]
            return claims
        except SessionError:
            return None

    def _session_should_rotate(self) -> bool:
        claims = self._session_claims()
        if not claims:
            return True
        lifetime = int(claims.get("exp", 0)) - int(claims.get("iat", 0))
        return int(datetime.now(timezone.utc).timestamp()) - int(claims.get("iat", 0)) >= max(60, lifetime // 2)

    @staticmethod
    def _required_role_for_request(method: str, path: str) -> str:
        if method == "GET":
            return "viewer"
        if method == "DELETE" or path in {"/api/action-queue/duplicate-review", "/api/import", "/api/episodes/import", "/api/system/backup", "/api/exports", "/api/identity-merge", "/api/identity-shared-inbox", "/api/recommendation-learning/settings", "/api/recommendation-learning/promote", "/api/recommendation-learning/rollback", "/api/recommendation-learning/cycle", "/api/podcast-reach/refresh", "/api/analytics-connectors/openpodcast/sync", "/api/analytics-connectors/google/connect", "/api/analytics-connectors/google/sync", "/api/analytics-connectors/local/configure",
            "/api/social/schedule", "/api/social/schedule-window", "/api/social/clips/import",
            "/api/social/posts/cancel", "/api/social/posts/requeue", "/api/social/deliveries/retry",
            "/api/social/accounts", "/api/social/ingest",
            "/api/growth/cycle", "/api/growth/experiments/ensure",
            "/api/system/catalog/reconcile",
            "/api/system/metadata-hygiene/apply"}:
            return "admin"
        if path.startswith("/api/newsletter/"):
            return "admin"
        if path.startswith("/api/growth/loops/"):
            return "admin"
        if path.startswith("/api/social/clips/") and path.endswith("/assign"):
            return "admin"
        if path.startswith("/api/social/providers/"):
            return "admin"
        if path.startswith("/api/social/media/"):
            return "admin"
        return "operator"

    def _invalidate_learning_cache(self) -> None:
        self.service._invalidate_payload_cache("planning", "planning_ai_copilot")

    def _enforce_dashboard_security(self, *, required_role: str, require_csrf: bool) -> bool:
        claims = self._session_claims()
        if claims:
            if not role_allows(str(claims.get("role")), required_role):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Insufficient dashboard permissions"})
                return False
            if required_role == "super_admin" and _is_production():
                account = self.service.accounts.session_account(int(claims.get("aid") or 0))
                if not (account or {}).get("mfa_enabled"):
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "MFA is required for account administration"})
                    return False
            if require_csrf:
                csrf_header = self.headers.get("X-CSRF-Token", "").strip()
                csrf_cookie = self._cookies().get("dashboard_csrf")
                csrf_cookie_value = csrf_cookie.value if csrf_cookie else ""
                expected = str(claims.get("csrf") or "")
                if not (
                    csrf_header
                    and csrf_cookie_value
                    and secrets.compare_digest(csrf_header, expected)
                    and secrets.compare_digest(csrf_cookie_value, expected)
                ):
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid or missing CSRF token"})
                    return False
            return True

        basic_identity = self._basic_auth_identity()
        if basic_identity:
            return role_allows(basic_identity[1], required_role)

        if not _dashboard_auth_configured() and not self.service.accounts.has_accounts():
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized dashboard request"})
        return False

    def _send_json(self, status: HTTPStatus, payload: Dict[str, Any]) -> None:
        response = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers(self.headers.get("Origin"))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        try:
            self.wfile.write(response)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _send_csv(self, status: HTTPStatus, payload: str, filename: str) -> None:
        response = payload.encode("utf-8")
        self.send_response(status)
        self._send_cors_headers(self.headers.get("Origin"))
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def _send_file(self, status: HTTPStatus, payload: bytes, filename: str, content_type: str) -> None:
        self.send_response(status)
        self._send_cors_headers(self.headers.get("Origin"))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _send_inline_png(
        self, payload: bytes, *, filename: str, content_type: str = "image/png",
        head_only: bool = False,
    ) -> None:
        self.send_response(HTTPStatus.OK)
        self._send_cors_headers(self.headers.get("Origin"))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'inline; filename="{filename}"')
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "public, max-age=300")
        self.end_headers()
        if head_only or getattr(self, "command", "GET") == "HEAD":
            return
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _send_cors_headers(self, origin: Optional[str]) -> None:
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _is_authorized_request(self) -> bool:
        configured_token = os.environ.get(API_TOKEN_ENV_VAR, "").strip()
        if not configured_token:
            return True

        request_token = self.headers.get("X-Api-Token", "").strip()
        if request_token and request_token == configured_token:
            return True

        return self._is_trusted_public_intake_request()

    def _is_trusted_public_intake_request(self) -> bool:
        """Allow public intake submissions from the known website and this live service origin."""
        origin = (self.headers.get("Origin") or "").strip()
        referer = (self.headers.get("Referer") or "").strip()

        trusted_origins = set(ALLOWED_ORIGINS)
        current_origin = self._current_service_origin()
        if current_origin:
            trusted_origins.add(current_origin)

        if origin and origin in trusted_origins:
            return True

        if referer:
            referer_origin = self._extract_origin(referer)
            if referer_origin and referer_origin in trusted_origins:
                return True

        return False

    def _current_service_origin(self) -> str:
        """Infer the current public service origin from forwarded or host headers."""
        configured = os.environ.get(PUBLIC_URL_ENV_VAR, "").strip().rstrip("/")
        if configured:
            return configured
        forwarded_proto = (self.headers.get("X-Forwarded-Proto") or "").strip()
        proto = forwarded_proto or ("https" if self.server.server_port == 443 else "http")

        forwarded_host = (self.headers.get("X-Forwarded-Host") or "").strip()
        host = forwarded_host or (self.headers.get("Host") or "").strip()
        if not host:
            return ""

        return f"{proto}://{host}"

    @staticmethod
    def _extract_origin(url: str) -> str:
        """Return a normalized origin string from a full URL."""
        try:
            parts = urlsplit(url)
        except Exception:
            return ""

        if not parts.scheme or not parts.netloc:
            return ""

        return f"{parts.scheme}://{parts.netloc}"

    def _is_authorized_dashboard_request(self) -> bool:
        # Accept a previously issued session cookie so that JavaScript fetch()
        # calls (which don't automatically forward HTTP Basic Auth credentials)
        # still authenticate correctly after the user has logged in via the browser.
        claims = self._session_claims()
        if claims and role_allows(str(claims.get("role")), "viewer"):
            return True

        if not _dashboard_auth_configured() and not self.service.accounts.has_accounts():
            return True

        return self._is_valid_basic_auth()

    def _is_valid_basic_auth(self) -> bool:
        return self._basic_auth_identity() is not None

    def _basic_auth_identity(self) -> Optional[tuple[str, str]]:
        if _is_production():
            return None
        if not _dashboard_auth_configured() and not self.service.accounts.has_accounts():
            return "dashboard", "admin"
        auth_header = self.headers.get("Authorization", "")
        if not auth_header.startswith("Basic "):
            return None

        try:
            encoded_credentials = auth_header.split(" ", 1)[1]
            decoded_credentials = b64decode(encoded_credentials).decode("utf-8")
            username, password = decoded_credentials.split(":", 1)
        except Exception:
            return None

        matched = self.service.accounts.authenticate(username, password)
        if matched:
            return matched["username"], matched["role"]
        return None

    def _send_basic_auth_challenge(self) -> None:
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("WWW-Authenticate", 'Basic realm="Mirror Talk Dashboard"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Authentication required")

    @staticmethod
    def _extract_guest_id(path: str, suffix: str = "") -> Optional[int]:
        prefix = "/api/guests/"
        trimmed = path.removeprefix(prefix)
        if suffix and trimmed.endswith(suffix):
            trimmed = trimmed[: -len(suffix)]
        trimmed = trimmed.strip("/")

        try:
            return int(trimmed)
        except ValueError:
            return None

    @staticmethod
    def _extract_record_id(path: str, prefix: str) -> Optional[int]:
        trimmed = path.removeprefix(prefix).strip("/")
        try:
            return int(trimmed)
        except ValueError:
            return None


class GuestThreadingHTTPServer(ThreadingHTTPServer):
    """Bounded-process web server tuned for short concurrent browser/API bursts."""

    request_queue_size = 128
    daemon_threads = True
    block_on_close = True


def create_web_server(
    host: str = "127.0.0.1",
    port: int = 8601,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> ThreadingHTTPServer:
    """Create the HTTP server for the direct web interface."""
    configured_secret = os.environ.get(DASHBOARD_SESSION_SECRET_ENV_VAR, "").strip()
    _validate_production_auth_config(configured_secret)
    server = GuestThreadingHTTPServer((host, port), GuestWebRequestHandler)
    effective_secret = configured_secret or secrets.token_urlsafe(32)
    GuestWebRequestHandler.service = GuestWebService(Path(db_path), account_encryption_secret=effective_secret)
    session_ttl = int(os.environ.get(DASHBOARD_SESSION_TTL_ENV_VAR, str(8 * 60 * 60)) or str(8 * 60 * 60))
    GuestWebRequestHandler._session_signer = SessionSigner(effective_secret, ttl_seconds=session_ttl)
    GuestWebRequestHandler._login_limiter = LoginRateLimiter()
    GuestWebRequestHandler._recovery_limiter = LoginRateLimiter(max_failures=6, window_seconds=5 * 60, lock_seconds=15 * 60)
    GuestWebRequestHandler._public_write_limiter = SlidingWindowLimiter(max_events=60, window_seconds=60)
    return server


def run_web_interface(
    host: str = "127.0.0.1",
    port: int = 8601,
    db_path: Path | str = DEFAULT_DB_PATH,
    open_browser: bool = True,
) -> None:
    """Run the direct web interface server."""
    server = create_web_server(host=host, port=port, db_path=db_path)
    try:
        retention = prune_pre_deploy_backups(Path(db_path).parent / "backups", keep=3)
        if retention.get("deleted"):
            logger.info(
                "Pruned %s pre-deploy backup(s); kept %s",
                len(retention["deleted"]),
                len(retention.get("kept") or []),
            )
    except Exception:
        logger.exception("Pre-deploy backup retention failed")
    try:
        service = GuestWebRequestHandler.service
        public_base = service._service_public_url()
        service.content_amplification.refresh_public_links(public_base)
        service.social_studio.refresh_public_links(public_base)
    except Exception:
        logger.exception("Startup public link refresh failed")
    GuestWebRequestHandler.service.start_outbox_worker()
    GuestWebRequestHandler.service.start_learning_worker()
    GuestWebRequestHandler.service.start_transcript_worker()
    GuestWebRequestHandler.service.start_partner_engine_worker()
    GuestWebRequestHandler.service.start_partner_reply_sync_worker()
    GuestWebRequestHandler.service.start_amplification_publish_worker()
    GuestWebRequestHandler.service.start_social_studio_worker()
    GuestWebRequestHandler.service.start_newsletter_automation_worker()
    url = f"http://{host}:{port}"
    print(f"🌐 Starting direct web interface at {url}")
    print(f"🗄️ Using database: {Path(db_path)}")

    if open_browser:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n🛑 Shutting down web interface...")
    finally:
        GuestWebRequestHandler.service.stop_outbox_worker()
        GuestWebRequestHandler.service.stop_learning_worker()
        GuestWebRequestHandler.service.stop_transcript_worker()
        GuestWebRequestHandler.service.stop_partner_engine_worker()
        GuestWebRequestHandler.service.stop_amplification_publish_worker()
        GuestWebRequestHandler.service.stop_social_studio_worker()
        server.server_close()
