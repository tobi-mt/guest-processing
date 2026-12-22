"""Failure classification, bounded retries, and preflight checks for publishing.

The publishing queue should only stop retrying when a provider tells us the
failure is permanent. Transient network, rate-limit, processing, and upstream
provider incidents are retried with increasing delays; quota exhaustion and
configuration problems are surfaced immediately with a clear reason.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Dict, Iterable, Optional

from guest_database_manager.social_text import clean_post_text


MAX_PUBLISH_ATTEMPTS = 12
MAX_UNKNOWN_ATTEMPTS = 4
RETRY_DELAYS_SECONDS = (300, 900, 1800, 3600, 7200, 14400, 21600, 28800)

PLATFORM_CAPTION_LIMITS = {
    "x": 280,
    "bluesky": 300,
    "threads": 500,
    "linkedin": 3000,
    "instagram": 2200,
    "facebook": 63206,
    "tiktok": 2200,
    "youtube": 5000,
    "wordpress": 20000,
    "pinterest": 500,
    "tumblr": 4000,
    "mastodon": 500,
    "reddit": 4000,
    "medium": 10000,
    "substack": 4000,
    "flipboard": 500,
    "telegram": 1024,
    "discord": 2000,
}

_QUOTA_MARKERS = (
    "monthly post limit",
    "monthly limit reached",
    "limit for this month",
    "post limit reached for this month",
    "quota exceeded",
    "not enough credits",
    "insufficient credits",
    "out of credits",
)

_TRANSIENT_MARKERS = (
    "could not be reached",
    "could not receive",
    "could not start the upload",
    "could not start the media",
    "could not process the media",
    "could not process the image",
    "could not upload",
    "did not finish processing",
    "did not finish the",
    "did not finish processing the",
    "still processing",
    "processing your image",
    "processing the media",
    "processing the image",
    "try again",
    "temporarily",
    "temporary",
    "timed out",
    "timeout",
    "connection reset",
    "connection aborted",
    "connection refused",
    "remote end closed",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
    "too many requests",
    "rate limit",
    "rate-limit",
    "experiencing issues",
    "status.buffer.com",
    "upstream",
    "please retry",
    "retry later",
    "image was not uploaded",
    "not ready yet",
    "internal server error",
    "network",
)

_CONFIG_MARKERS = (
    "not configured",
    "connect the mirror talk",
    "no connected",
    "no publisher",
    "not connected",
    "reconnect",
    "needs to be reauthorized",
    "refresh the upload permission",
    "rejected the credentials",
    "rejected the api key",
    "invalid api key",
    "invalid credentials",
    "token has expired",
    "expired token",
    "unauthorized",
    "missing scope",
    "missing permission",
    "permission denied",
    "not authorized",
    "not permitted",
    "app credentials",
    "signing key",
    "client id and client secret",
)

_PERMANENT_MARKERS = (
    "requires at least one image",
    "needs at least one image",
    "a caption is required",
    "caption is empty",
    "image upload was empty",
    "empty caption",
    "no artwork slides",
    "artwork slide",
    "unsupported",
    "needs public https",
    "requires public https",
    "not a supported",
    "invalid image",
    "image too large",
    "unsupported media",
    "violat",
    "policy",
    "duplicate content",
    "already exists",
)


def classify_publish_error(error: Any, *, provider_status: str = "") -> str:
    """Classify a publish error as quota, config, permanent, transient, or unknown."""
    message = " ".join(str(error or "").split()).casefold()
    status = str(provider_status or "").strip().upper()
    if status == "QUOTA":
        return "quota"
    if any(marker in message for marker in _QUOTA_MARKERS):
        return "quota"
    if any(marker in message for marker in _CONFIG_MARKERS):
        return "config"
    if any(marker in message for marker in _TRANSIENT_MARKERS):
        return "transient"
    if any(marker in message for marker in _PERMANENT_MARKERS):
        return "permanent"
    status_codes = [int(code) for code in re.findall(r"\b(?:http\s*)?([45]\d\d)\b", message)]
    if status_codes:
        if any(code in {408, 425, 429} or 500 <= code <= 599 for code in status_codes):
            return "transient"
        if any(code in {400, 401, 403, 404, 405, 409, 410, 413, 415, 422} for code in status_codes):
            return "config" if any(code in {401, 403} for code in status_codes) else "permanent"
    return "unknown"


def is_retryable_failure(kind: str) -> bool:
    return str(kind or "").casefold() in {"transient", "unknown"}


def max_attempts_for_failure(kind: str) -> int:
    if str(kind or "").casefold() == "unknown":
        return MAX_UNKNOWN_ATTEMPTS
    return MAX_PUBLISH_ATTEMPTS


def retry_delay_seconds(attempts: int) -> int:
    """Exponential backoff: 5m, 15m, 30m, 1h, 2h, 4h, 6h, then every 8h."""
    index = min(max(int(attempts or 1) - 1, 0), len(RETRY_DELAYS_SECONDS) - 1)
    return int(RETRY_DELAYS_SECONDS[index])


def next_retry_at(attempts: int, *, now: Optional[datetime] = None) -> str:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    due = moment + timedelta(seconds=retry_delay_seconds(attempts))
    return due.replace(microsecond=0).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def fit_platform_text(platform: str, text: str) -> str:
    """Fit a caption to the platform limit while keeping the listen link intact."""
    key = str(platform or "").strip().casefold()
    body = clean_post_text(text)
    limit = PLATFORM_CAPTION_LIMITS.get(key)
    if not limit or len(body) <= limit:
        return body
    urls = re.findall(r"https?://[^\s]+", body)
    if urls:
        url = urls[-1].rstrip(".,);]")
        url_index = body.rfind(url)
        if url_index >= 0:
            label_start = body.rfind("Listen", 0, url_index)
            suffix_start = label_start if label_start >= 0 else url_index
            suffix = body[suffix_start:].strip()
            if len(suffix) + 2 < limit:
                prefix = body[:suffix_start].rstrip()
                available = limit - len(suffix) - 2
                if len(prefix) > available:
                    prefix = prefix[:available].rstrip()
                    if prefix and prefix[-1] not in ".,;:!?…":
                        prefix += "…"
                    prefix = prefix[:available].rstrip()
                candidate = f"{prefix} {suffix}".strip() if prefix else suffix
                if len(candidate) <= limit:
                    return candidate
    if limit <= 1:
        return body[:limit]
    return body[: limit - 1].rstrip() + "…"


def validate_publish_payload(platform: str, text: str, slides: Iterable[Dict[str, Any]]) -> str:
    """Return the normalized caption or raise ValueError before any remote call."""
    key = str(platform or "").strip().casefold()
    body = fit_platform_text(key, text)
    if not body or not body.strip():
        raise ValueError("A caption is required before publishing.")
    slide_list = list(slides or [])
    if not slide_list:
        raise ValueError("No artwork slides could be rendered for this post.")
    for index, slide in enumerate(slide_list, start=1):
        payload = (slide or {}).get("png") if isinstance(slide, dict) else None
        if not isinstance(payload, (bytes, bytearray)) or not payload:
            raise ValueError(f"Artwork slide {index} could not be rendered for this post.")
    return body
