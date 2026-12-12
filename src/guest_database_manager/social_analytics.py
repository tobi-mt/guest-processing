"""Read-only social-audience analytics from connected social channels.

Two collection paths exist:

* Bundle.social's normalized account-analytics API (paid plans only). It covers
  every social account connected to the Mirror Talk team.
* Bluesky's public AT Protocol endpoints, which expose account counters without
  credentials.

Snapshots are stored once per platform per day so the dashboard can show the
latest value and a short trend without inventing numbers for channels that do
not expose analytics.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import requests

from guest_database_manager.bundle_social import (
    PLATFORM_MAP,
    BundleSocialClient,
    BundleSocialError,
)
from guest_database_manager.db_connection import connect_database

BLUESKY_PUBLIC_BASE = "https://public.api.bsky.app/xrpc"
BLUESKY_HANDLE_ENV = "MIRROR_TALK_BLUESKY_HANDLE"
DEFAULT_BLUESKY_HANDLE = "mirrortalk.bsky.social"

SOCIAL_PLATFORMS = (
    "linkedin",
    "x",
    "instagram",
    "facebook",
    "threads",
    "bluesky",
    "youtube",
    "tiktok",
    "reddit",
)
BUNDLE_PLATFORMS = tuple(platform for platform in SOCIAL_PLATFORMS if platform in PLATFORM_MAP)

SNAPSHOT_FIELDS = (
    "followers",
    "following",
    "posts",
    "impressions",
    "impressions_unique",
    "views",
    "views_unique",
    "likes",
    "comments",
    "shares",
    "saves",
)


class SocialAnalyticsError(RuntimeError):
    """A social analytics request could not be completed."""


def _integer(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return None


class SocialAnalyticsCollector:
    """Collect account-level social audience snapshots without guesses."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        bundle_factory: Optional[Callable[[], Optional[BundleSocialClient]]] = None,
        http_get: Callable[..., Any] = requests.get,
    ):
        self.db_path = str(db_path)
        self._bundle_factory = bundle_factory
        self._http_get = http_get

    # ------------------------------------------------------------------ status
    def due(self) -> bool:
        """True when today's social snapshots have not been collected yet."""
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM social_audience_snapshots WHERE snapshot_date = ? LIMIT 1",
                (date.today().isoformat(),),
            ).fetchone()
        return row is None

    def dashboard(self) -> Dict[str, Any]:
        """Return the latest snapshot and short history for each social channel."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [
                dict(row)
                for row in conn.execute(
                    """SELECT * FROM social_audience_snapshots
                       ORDER BY snapshot_date DESC, id DESC"""
                ).fetchall()
            ]
        latest: Dict[str, Dict[str, Any]] = {}
        history: Dict[str, list[Dict[str, Any]]] = {}
        for row in rows:
            platform = str(row["platform"])
            history.setdefault(platform, []).append(row)
            latest.setdefault(platform, row)
        channels = []
        for platform in SOCIAL_PLATFORMS:
            snapshot = latest.get(platform)
            if snapshot:
                status = "current" if not snapshot.get("error_code") else str(snapshot["error_code"])
            else:
                status = "not_collected"
            if platform == "youtube" and status != "current":
                status = "covered_by_youtube_analytics"
            channels.append(
                {
                    "platform": platform,
                    "account": (snapshot or {}).get("account", ""),
                    "status": status,
                    "source": (snapshot or {}).get("source", ""),
                    "captured_at": (snapshot or {}).get("captured_at"),
                    "metrics": {
                        field: (snapshot or {}).get(field)
                        for field in SNAPSHOT_FIELDS
                        if (snapshot or {}).get(field) is not None
                    },
                    "history": [
                        {
                            "date": item["snapshot_date"],
                            **{
                                field: item.get(field)
                                for field in SNAPSHOT_FIELDS
                                if item.get(field) is not None
                            },
                        }
                        for item in history.get(platform, [])[:14]
                    ][::-1],
                }
            )
        collected = sum(
            1 for channel in channels
            if channel["status"] == "current" or channel["status"] == "covered_by_youtube_analytics"
        )
        return {
            "channels": channels,
            "collected_platforms": collected,
            "expected_platforms": len(SOCIAL_PLATFORMS),
            "note": (
                "Account-level followers and engagement are stored exactly as reported. "
                "Channels without an analytics API stay labeled instead of being estimated."
            ),
        }

    # ---------------------------------------------------------------- collect
    def collect(self, *, actor: str, bundle_client: Optional[BundleSocialClient] = None) -> Dict[str, Any]:
        results = [self.collect_bluesky(actor=actor)]
        client = bundle_client or (self._bundle_factory() if self._bundle_factory else None)
        if client:
            results.extend(self.collect_bundle(client, actor=actor))
        return {"status": "completed", "results": results}

    def collect_bluesky(self, *, actor: str, handle: str = "") -> Dict[str, Any]:
        handle = (handle or os.environ.get(BLUESKY_HANDLE_ENV, "") or DEFAULT_BLUESKY_HANDLE).strip()
        try:
            response = self._http_get(
                f"{BLUESKY_PUBLIC_BASE}/app.bsky.actor.getProfile",
                params={"actor": handle},
                timeout=15,
            )
            response.raise_for_status()
            profile = response.json()
        except (requests.RequestException, ValueError) as exc:
            code = type(exc).__name__
            self._record(
                platform="bluesky", account=handle, source="bluesky_public",
                error_code=code, values={}, actor=actor,
            )
            return {"platform": "bluesky", "status": "unavailable", "error_code": code}
        self._record(
            platform="bluesky",
            account=handle,
            source="bluesky_public",
            error_code="",
            values={
                "followers": _integer(profile.get("followersCount")),
                "following": _integer(profile.get("followsCount")),
                "posts": _integer(profile.get("postsCount")),
            },
            actor=actor,
        )
        return {"platform": "bluesky", "status": "collected"}

    def collect_bundle(self, client: BundleSocialClient, *, actor: str) -> list[Dict[str, Any]]:
        """Collect every Bundle-connected channel; stop early when the plan blocks analytics."""
        results: list[Dict[str, Any]] = []
        blocked = False
        for platform in BUNDLE_PLATFORMS:
            if blocked:
                self._record(
                    platform=platform, account="", source="bundle_social",
                    error_code="plan_required", values={}, actor=actor,
                )
                results.append({"platform": platform, "status": "plan_required"})
                continue
            try:
                payload = client.account_analytics(platform)
            except BundleSocialError as exc:
                message = str(exc)
                if "HTTP 403" in message:
                    blocked = True
                    code = "plan_required"
                else:
                    code = "request_failed"
                self._record(
                    platform=platform, account="", source="bundle_social",
                    error_code=code, values={}, actor=actor,
                )
                results.append({"platform": platform, "status": code})
                continue
            items = payload.get("items") or []
            latest = items[0] if items else {}
            account = payload.get("socialAccount") or {}
            self._record(
                platform=platform,
                account=str(account.get("username") or account.get("name") or ""),
                source="bundle_social",
                error_code="",
                values={
                    "followers": _integer(latest.get("followers")),
                    "following": _integer(latest.get("following")),
                    "posts": _integer(latest.get("postCount", latest.get("posts"))),
                    "impressions": _integer(latest.get("impressions")),
                    "impressions_unique": _integer(latest.get("impressionsUnique")),
                    "views": _integer(latest.get("views")),
                    "views_unique": _integer(latest.get("viewsUnique")),
                    "likes": _integer(latest.get("likes")),
                    "comments": _integer(latest.get("comments")),
                    "shares": _integer(latest.get("shares")),
                    "saves": _integer(latest.get("saves")),
                },
                actor=actor,
            )
            results.append({"platform": platform, "status": "collected"})
        return results

    # ------------------------------------------------------------------ store
    def _record(
        self,
        *,
        platform: str,
        account: str,
        source: str,
        error_code: str,
        values: Dict[str, Optional[int]],
        actor: str,
    ) -> None:
        snapshot_date = date.today().isoformat()
        columns = ["platform", "account", "snapshot_date", "source", "error_code"]
        params: list[Any] = [platform, account[:200], snapshot_date, source, error_code[:80]]
        for field in SNAPSHOT_FIELDS:
            columns.append(field)
            params.append(values.get(field))
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(
            f"{column}=excluded.{column}" for column in columns if column not in {"platform", "snapshot_date"}
        )
        guard = (
            " WHERE social_audience_snapshots.error_code != ''"
            if error_code else ""
        )
        with connect_database(self.db_path) as conn:
            conn.execute(
                f"""INSERT INTO social_audience_snapshots ({', '.join(columns)}, captured_at)
                    VALUES ({placeholders}, ?)
                    ON CONFLICT(platform, snapshot_date) DO UPDATE SET {updates},
                        captured_at=excluded.captured_at{guard}""",
                (*params, datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")),
            )
            conn.commit()
