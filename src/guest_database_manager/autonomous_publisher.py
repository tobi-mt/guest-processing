"""Autonomous publisher preflight and reporting rules for Mirror Talk.

Adapted from the Your Book Digest operating prompt, but only the principles that
fit a podcast: truthfulness, one clear CTA with its link, platform length,
recent-post deduplication, safe destinations, post-publish link checks, daily
reports, and channel pause/alert after repeated failures.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

PLATFORM_LIMITS = {
    "x": 280, "twitter": 280, "bluesky": 300, "threads": 500,
    "instagram": 2200, "tiktok": 2200, "linkedin": 3000,
    "facebook": 5000, "youtube": 5000, "pinterest": 800, "telegram": 4096,
}
MAX_POSTS_PER_DAY = {"x": 2, "twitter": 2, "bluesky": 3, "threads": 3, "instagram": 1, "tiktok": 2, "linkedin": 1}
MAX_CONSECUTIVE_FAILURES = 3
URL_RE = re.compile(r"https?://[^\s]+", re.I)
CTA_LINK_AFTER_RE = re.compile(
    r"(listen|watch|share|read|join|subscribe|reserve|book|explore|discover)[^.!?\n]{0,80}https?://",
    re.I,
)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"https?://\S+", "", str(text or "")).casefold()).strip()


def _tokens(text: str) -> set[str]:
    return {token for token in re.findall(r"[a-z0-9’']+", _normalise(text)) if len(token) > 2}


def is_safe_destination(url: str) -> bool:
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return False
    host = (parts.hostname or "").casefold()
    if host in LOCAL_HOSTS or host.endswith(".local") or host.startswith("127."):
        return False
    if "test" in host.split(".")[0] and host not in {"go.mirrortalkpodcast.com"}:
        return False
    return True


def duplicate_of_recent(text: str, recent_texts: Iterable[str], *, threshold: float = 0.8) -> Optional[str]:
    current = _tokens(text)
    if not current:
        return None
    for previous in recent_texts or []:
        other = _tokens(previous)
        if not other:
            continue
        overlap = len(current & other) / max(1, min(len(current), len(other)))
        if overlap >= threshold:
            return str(previous)
    return None


def preflight_post(
    *, text: str, link: str, platform: str, recent_texts: Iterable[str] = (),
) -> dict[str, Any]:
    """Check one post before queueing. A failure means skip, not weaken the check."""
    platform = str(platform or "").strip().lower()
    body = str(text or "").strip()
    url = str(link or "").strip()
    errors: list[str] = []
    limit = PLATFORM_LIMITS.get(platform)
    if not body:
        errors.append("empty_text")
    if limit and len(body) > limit:
        errors.append(f"too_long:{len(body)}>{limit}")
    if re.search(r"\*\*|^\s*#{1,6}\s", body, re.M):
        errors.append("stray_markdown")
    if url and not is_safe_destination(url) and os.environ.get("MIRROR_TALK_ENV", "").strip().casefold() == "production":
        errors.append("unsafe_or_local_destination")
    urls = URL_RE.findall(body)
    if len(urls) > 1:
        errors.append("multiple_links")
    # Existing publisher adapters may attach the tracked link from a separate
    # field, so only enforce CTA/link ordering when the body itself carries a URL.
    if urls and body and not CTA_LINK_AFTER_RE.search(body):
        errors.append("cta_not_followed_by_link")
    if len(body) >= 100 and duplicate_of_recent(body, recent_texts) is not None:
        errors.append("duplicate_of_recent_post")
    if re.search(r"\b(your book digest|first lines|reading rx|7-day reading reset|book club)\b", body, re.I):
        errors.append("wrong_brand_or_offer")
    if re.search(r"\b(you won'?t believe|shocking|destroyed|humiliated|idiot|stupid)\b", body, re.I):
        errors.append("negative_signal_language")
    return {"passed": not errors, "errors": errors, "platform": platform, "characters": len(body)}


def channel_should_pause(consecutive_failures: int) -> bool:
    return int(consecutive_failures or 0) >= MAX_CONSECUTIVE_FAILURES


def daily_report(
    *, published: Iterable[dict[str, Any]] = (), skipped: Iterable[dict[str, Any]] = (),
    broken_links: Iterable[dict[str, Any]] = (), replies_needing_human: Iterable[dict[str, Any]] = (),
    generated_at: Optional[str] = None,
) -> dict[str, Any]:
    published_list = list(published)
    skipped_list = list(skipped)
    broken_list = list(broken_links)
    replies = list(replies_needing_human)
    return {
        "generated_at": generated_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "published": published_list,
        "published_count": len(published_list),
        "skipped": skipped_list,
        "skipped_count": len(skipped_list),
        "broken_links": broken_list,
        "replies_needing_human": replies,
        "summary": (
            f"{len(published_list)} published, {len(skipped_list)} skipped, "
            f"{len(broken_list)} broken links, {len(replies)} replies for a human."
        ),
    }


def links_to_audit(posts: Iterable[dict[str, Any]], *, now: Optional[datetime] = None, days: int = 30) -> list[dict[str, Any]]:
    reference = now or datetime.now(timezone.utc)
    cutoff = reference - timedelta(days=days)
    output = []
    for post in posts or []:
        sent_at = str(post.get("sent_at") or post.get("created_at") or "")
        try:
            moment = datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        link = str(post.get("link") or post.get("provider_permalink") or "").strip()
        if link and moment >= cutoff:
            output.append({"id": post.get("id"), "platform": post.get("platform"), "link": link, "sent_at": moment.isoformat()})
    return output
