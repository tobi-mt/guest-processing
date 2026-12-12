"""First-party per-post social engagement collected straight from platform APIs.

Publishing may go through Bundle.social, but engagement is read from the
platform that owns the post. Snapshots are keyed to the local amplification
post and episode, so every number is auditable against a permalink we stored.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional
from urllib.parse import parse_qs, urlsplit

import requests

from guest_database_manager.bundle_social import BundleSocialClient, BundleSocialError
from guest_database_manager.db_connection import connect_database

BLUESKY_PUBLIC_BASE = "https://public.api.bsky.app/xrpc"
YOUTUBE_DATA_BASE = "https://www.googleapis.com/youtube/v3"

PLATFORM_SUPPORT = {
    "bluesky": "bluesky_public",
    "youtube": "youtube_data_api",
}
MAX_WINDOW_DAYS = 90


class SocialEngagementError(RuntimeError):
    """A platform engagement request could not be completed."""


def youtube_video_id(url: str) -> str:
    """Extract a YouTube video id from every public URL shape."""
    parts = urlsplit(str(url or "").strip())
    host = (parts.hostname or "").casefold()
    if host in {"youtu.be", "www.youtu.be"}:
        return parts.path.strip("/").split("/")[0]
    if host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        query_id = (parse_qs(parts.query).get("v") or [""])[0]
        if query_id:
            return query_id
        match = re.match(r"^/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{6,})", parts.path)
        if match:
            return match.group(1)
    return ""


def bluesky_post_parts(url: str) -> tuple[str, str]:
    """Return (handle, record-key) from a bsky.app permalink."""
    parts = urlsplit(str(url or "").strip())
    if (parts.hostname or "").casefold() not in {"bsky.app", "www.bsky.app"}:
        return "", ""
    match = re.match(r"^/profile/([^/]+)/post/([^/?#]+)", parts.path)
    return (match.group(1), match.group(2)) if match else ("", "")


class SocialEngagementCollector:
    """Poll Bluesky and YouTube directly for engagement on published posts."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        http_get: Callable[..., Any] = requests.get,
        youtube_tokens: Optional[Callable[[], Iterable[Dict[str, Any]]]] = None,
        bundle_client_factory: Optional[Callable[[], Optional[BundleSocialClient]]] = None,
    ):
        self.db_path = str(db_path)
        self._http_get = http_get
        self._youtube_tokens = youtube_tokens
        self._bundle_client_factory = bundle_client_factory

    # ------------------------------------------------------------------ status
    def due(self) -> bool:
        """True when today's engagement snapshots are missing."""
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM social_post_engagement WHERE captured_date = ? LIMIT 1",
                (date.today().isoformat(),),
            ).fetchone()
        return row is None

    def dashboard(self, *, limit: int = 20) -> Dict[str, Any]:
        """Latest engagement snapshot per published post, plus episode totals."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [
                dict(row)
                for row in conn.execute(
                    """SELECT s.*, p.platform, p.provider_permalink,
                              COALESCE(NULLIF(e.published_title, ''), NULLIF(e.working_title, ''),
                                       NULLIF(e.episode_title, ''), 'Episode ' || e.id) AS episode_title
                       FROM social_post_engagement s
                       JOIN amplification_posts p ON p.id = s.amplification_post_id
                       JOIN episodes e ON e.id = s.episode_id
                       WHERE s.captured_date = (
                           SELECT MAX(latest.captured_date) FROM social_post_engagement latest
                           WHERE latest.amplification_post_id = s.amplification_post_id
                       )
                       ORDER BY s.captured_at DESC, s.id DESC"""
                ).fetchall()
            ]
            eligible = conn.execute(
                """SELECT COUNT(*) FROM amplification_posts
                   WHERE status = 'sent' AND provider_permalink != ''
                     AND created_at >= date('now', ?)""",
                (f"-{MAX_WINDOW_DAYS} day",),
            ).fetchone()[0]
        posts = [
            {
                "amplification_post_id": int(row["amplification_post_id"]),
                "episode_id": int(row["episode_id"]),
                "episode_title": row["episode_title"],
                "platform": row["platform"],
                "permalink": row["provider_permalink"] or row["permalink"],
                "platform_post_id": row["platform_post_id"],
                "captured_date": row["captured_date"],
                "source": row["source"],
                "error_code": row["error_code"],
                "metrics": {
                    key: row[key]
                    for key in ("impressions", "views", "likes", "comments", "shares", "saves")
                    if row.get(key) is not None
                },
            }
            for row in rows
        ]
        episodes: Dict[int, Dict[str, Any]] = {}
        for post in posts:
            bucket = episodes.setdefault(
                post["episode_id"],
                {
                    "episode_id": post["episode_id"],
                    "episode_title": post["episode_title"],
                    "posts": 0,
                    "likes": 0,
                    "comments": 0,
                    "shares": 0,
                    "views": 0,
                    "impressions": 0,
                    "saves": 0,
                    "platforms": [],
                },
            )
            bucket["posts"] += 1
            bucket["platforms"].append(post["platform"])
            for metric in ("likes", "comments", "shares", "views", "impressions", "saves"):
                bucket[metric] += int(post["metrics"].get(metric) or 0)
        measured = [post for post in posts if not post["error_code"] and post["metrics"]]
        return {
            "posts": posts[: max(1, int(limit))],
            "episodes": sorted(episodes.values(), key=lambda item: (item["likes"] + item["comments"]), reverse=True),
            "eligible_posts": int(eligible),
            "collected_posts": len({post["amplification_post_id"] for post in measured}),
            "platforms": sorted({post["platform"] for post in posts}),
            "supported_platforms": sorted(PLATFORM_SUPPORT),
            "captured_at": max((post["captured_date"] for post in posts), default=None),
        }

    # ---------------------------------------------------------------- collect
    def collect(self, *, actor: str) -> Dict[str, Any]:
        posts = self._eligible_posts()
        results: Dict[str, Any] = {
            "eligible": len(posts), "collected": 0, "failed": 0, "skipped": 0, "fallback": 0,
        }
        direct_failed_ids: set[int] = set()
        for platform, collector in (("bluesky", self._collect_bluesky), ("youtube", self._collect_youtube)):
            platform_posts = [post for post in posts if post["platform"] == platform]
            if not platform_posts:
                continue
            outcome = collector(platform_posts)
            results["collected"] += int(outcome.get("collected") or 0)
            results["failed"] += int(outcome.get("failed") or 0)
            direct_failed_ids.update(outcome.get("failed_ids") or [])
        fallback_posts = [
            post for post in posts
            if post["platform"] not in PLATFORM_SUPPORT
            or int(post["amplification_post_id"]) in direct_failed_ids
        ]
        if fallback_posts:
            outcome = self._collect_bundle(fallback_posts)
            results["fallback"] = int(outcome.get("collected") or 0)
            results["collected"] += int(outcome.get("collected") or 0)
            results["failed"] += int(outcome.get("failed") or 0)
            results["skipped"] += int(outcome.get("skipped") or 0)
        results["actor"] = actor
        return {"status": "completed", **results}

    def _eligible_posts(self) -> list[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            return [
                dict(row)
                for row in conn.execute(
                    """SELECT id AS amplification_post_id, episode_id, platform, provider_permalink,
                              provider_post_id
                       FROM amplification_posts
                       WHERE status = 'sent' AND provider_permalink != ''
                         AND created_at >= date('now', ?)
                       ORDER BY id DESC""",
                    (f"-{MAX_WINDOW_DAYS} day",),
                ).fetchall()
            ]

    def _collect_bluesky(self, posts: list[Dict[str, Any]]) -> Dict[str, Any]:
        handle_dids: Dict[str, str] = {}
        resolved: list[tuple[Dict[str, Any], str]] = []
        failed = 0
        failed_ids: list[int] = []
        for post in posts:
            handle, record_key = bluesky_post_parts(post["provider_permalink"])
            if not handle or not record_key:
                self._record(post, platform_post_id="", metrics={}, source="bluesky_public",
                             error_code="permalink_unparsed")
                failed += 1
                failed_ids.append(int(post["amplification_post_id"]))
                continue
            try:
                did = handle_dids.get(handle) or self._resolve_bluesky_handle(handle)
                handle_dids[handle] = did
            except SocialEngagementError:
                self._record(post, platform_post_id="", metrics={}, source="bluesky_public",
                             error_code="handle_unresolved")
                failed += 1
                failed_ids.append(int(post["amplification_post_id"]))
                continue
            resolved.append((post, f"at://{did}/app.bsky.feed.post/{record_key}"))
        collected = 0
        for chunk in _chunks(resolved, 25):
            uris = [uri for _post, uri in chunk]
            try:
                payload = self._get_json(
                    f"{BLUESKY_PUBLIC_BASE}/app.bsky.feed.getPosts", params={"uris": uris}
                )
                by_uri = {str(item.get("uri")): item for item in payload.get("posts") or []}
            except (SocialEngagementError, requests.RequestException):
                for post, _uri in chunk:
                    self._record(post, platform_post_id="", metrics={}, source="bluesky_public",
                                 error_code="request_failed")
                failed += len(chunk)
                failed_ids.extend(int(post["amplification_post_id"]) for post, _uri in chunk)
                continue
            for post, uri in chunk:
                item = by_uri.get(uri)
                if not item:
                    self._record(post, platform_post_id=uri, metrics={}, source="bluesky_public",
                                 error_code="post_not_found")
                    failed += 1
                    failed_ids.append(int(post["amplification_post_id"]))
                    continue
                metrics = {
                    "likes": _int(item.get("likeCount")),
                    "comments": _int(item.get("replyCount")),
                    "shares": _sum(_int(item.get("repostCount")), _int(item.get("quoteCount"))),
                }
                self._record(post, platform_post_id=uri, metrics=metrics,
                             source="bluesky_public", error_code="")
                collected += 1
        return {"collected": collected, "failed": failed, "failed_ids": failed_ids}

    def _collect_youtube(self, posts: list[Dict[str, Any]]) -> Dict[str, Any]:
        token = self._youtube_access_token()
        if not token:
            for post in posts:
                self._record(post, platform_post_id="", metrics={}, source="youtube_data_api",
                             error_code="youtube_not_connected")
            return {
                "collected": 0, "failed": len(posts),
                "failed_ids": [int(post["amplification_post_id"]) for post in posts],
            }
        resolved: list[tuple[Dict[str, Any], str]] = []
        failed = 0
        failed_ids: list[int] = []
        for post in posts:
            video_id = youtube_video_id(post["provider_permalink"])
            if video_id:
                resolved.append((post, video_id))
            else:
                self._record(post, platform_post_id="", metrics={}, source="youtube_data_api",
                             error_code="permalink_unparsed")
                failed += 1
                failed_ids.append(int(post["amplification_post_id"]))
        collected = 0
        for chunk in _chunks(resolved, 50):
            ids = [video_id for _post, video_id in chunk]
            try:
                payload = self._get_json(
                    f"{YOUTUBE_DATA_BASE}/videos",
                    params={"part": "statistics", "id": ",".join(ids), "maxResults": 50},
                    headers={"Authorization": f"Bearer {token}"},
                )
                by_id = {str(item.get("id")): item for item in payload.get("items") or []}
            except (SocialEngagementError, requests.RequestException):
                for post, _video_id in chunk:
                    self._record(post, platform_post_id="", metrics={}, source="youtube_data_api",
                                 error_code="request_failed")
                failed += len(chunk)
                failed_ids.extend(int(post["amplification_post_id"]) for post, _video_id in chunk)
                continue
            for post, video_id in chunk:
                item = by_id.get(video_id)
                if not item:
                    self._record(post, platform_post_id=video_id, metrics={}, source="youtube_data_api",
                                 error_code="post_not_found")
                    failed += 1
                    failed_ids.append(int(post["amplification_post_id"]))
                    continue
                statistics = item.get("statistics") or {}
                metrics = {
                    "views": _int(statistics.get("viewCount")),
                    "likes": _int(statistics.get("likeCount")),
                    "comments": _int(statistics.get("commentCount")),
                }
                self._record(post, platform_post_id=video_id, metrics=metrics,
                             source="youtube_data_api", error_code="")
                collected += 1
        return {"collected": collected, "failed": failed, "failed_ids": failed_ids}

    def _collect_bundle(self, posts: list[Dict[str, Any]]) -> Dict[str, Any]:
        """Fallback to Bundle analytics only when direct platform access is missing."""
        client = self._bundle_client_factory() if self._bundle_client_factory else None
        if not client:
            return {"collected": 0, "failed": 0, "skipped": len(posts)}
        collected = 0
        failed = 0
        skipped = 0
        blocked = False
        for post in posts:
            bundle_post_id = str(post.get("provider_post_id") or "").strip()
            if not bundle_post_id:
                skipped += 1
                continue
            if blocked:
                self._record(post, platform_post_id=bundle_post_id, metrics={}, source="bundle_social",
                             error_code="plan_required")
                failed += 1
                continue
            try:
                payload = client.post_analytics(str(post["platform"]), bundle_post_id)
            except BundleSocialError as exc:
                message = str(exc)
                code = "plan_required" if "HTTP 403" in message else "request_failed"
                if code == "plan_required":
                    blocked = True
                self._record(post, platform_post_id=bundle_post_id, metrics={}, source="bundle_social",
                             error_code=code)
                failed += 1
                continue
            items = payload.get("items") or []
            latest = items[0] if items else {}
            metrics = {
                "impressions": _int(latest.get("impressions")),
                "views": _int(latest.get("views")),
                "likes": _int(latest.get("likes")),
                "comments": _int(latest.get("comments")),
                "shares": _int(latest.get("shares")),
                "saves": _int(latest.get("saves")),
            }
            if not any(value is not None for value in metrics.values()):
                self._record(post, platform_post_id=bundle_post_id, metrics={}, source="bundle_social",
                             error_code="no_metrics")
                failed += 1
                continue
            self._record(post, platform_post_id=bundle_post_id, metrics=metrics,
                         source="bundle_social", error_code="")
            collected += 1
        return {"collected": collected, "failed": failed, "skipped": skipped}

    # ----------------------------------------------------------------- helpers
    def _resolve_bluesky_handle(self, handle: str) -> str:
        payload = self._get_json(
            f"{BLUESKY_PUBLIC_BASE}/com.atproto.identity.resolveHandle",
            params={"handle": handle},
        )
        did = str(payload.get("did") or "").strip()
        if not did:
            raise SocialEngagementError("Bluesky handle did not resolve.")
        return did

    def _youtube_access_token(self) -> str:
        if not self._youtube_tokens:
            return ""
        try:
            tokens = list(self._youtube_tokens())
        except Exception:
            return ""
        for item in tokens:
            token = str((item or {}).get("access_token") or "").strip()
            if token:
                return token
        return ""

    def _get_json(self, url: str, *, params: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        try:
            response = self._http_get(url, params=params, headers=headers or {}, timeout=20)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise SocialEngagementError("The platform could not be reached.") from exc
        except ValueError as exc:
            raise SocialEngagementError("The platform returned an unreadable response.") from exc
        if not isinstance(payload, dict):
            raise SocialEngagementError("The platform returned an unexpected response.")
        return payload

    def _record(
        self,
        post: Dict[str, Any],
        *,
        platform_post_id: str,
        metrics: Dict[str, Optional[int]],
        source: str,
        error_code: str,
    ) -> None:
        captured_date = date.today().isoformat()
        captured_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        guard = (
            " WHERE social_post_engagement.error_code != ''" if error_code else ""
        )
        with connect_database(self.db_path) as conn:
            conn.execute(
                f"""INSERT INTO social_post_engagement
                    (amplification_post_id, episode_id, platform, permalink, platform_post_id,
                     captured_date, impressions, views, likes, comments, shares, saves,
                     source, error_code, captured_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(amplification_post_id, captured_date) DO UPDATE SET
                        platform_post_id=excluded.platform_post_id,
                        impressions=excluded.impressions, views=excluded.views,
                        likes=excluded.likes, comments=excluded.comments,
                        shares=excluded.shares, saves=excluded.saves,
                        source=excluded.source, error_code=excluded.error_code,
                        captured_at=excluded.captured_at{guard}""",
                (
                    int(post["amplification_post_id"]),
                    int(post["episode_id"]),
                    str(post["platform"]),
                    str(post["provider_permalink"]),
                    platform_post_id[:300],
                    captured_date,
                    metrics.get("impressions"),
                    metrics.get("views"),
                    metrics.get("likes"),
                    metrics.get("comments"),
                    metrics.get("shares"),
                    metrics.get("saves"),
                    source,
                    error_code,
                    captured_at,
                ),
            )
            conn.commit()


def _chunks(items: list[tuple[Dict[str, Any], str]], size: int) -> list[list[tuple[Dict[str, Any], str]]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return None


def _sum(*values: Optional[int]) -> Optional[int]:
    present = [value for value in values if value is not None]
    return sum(present) if present else None
