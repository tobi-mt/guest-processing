"""Supported, read-only OAuth collection for private podcast analytics."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from cryptography.fernet import Fernet, InvalidToken

from guest_database_manager.db_connection import connect_database
from guest_database_manager.growth_intelligence import GrowthIntelligence

GOOGLE_CLIENT_ID_ENV = "MIRROR_TALK_GOOGLE_ANALYTICS_CLIENT_ID"
GOOGLE_CLIENT_SECRET_ENV = "MIRROR_TALK_GOOGLE_ANALYTICS_CLIENT_SECRET"
TOKEN_KEY_ENV = "MIRROR_TALK_ANALYTICS_TOKEN_ENCRYPTION_KEY"
GA4_PROPERTY_ENV = "MIRROR_TALK_GA4_PROPERTY_ID"
PUBLIC_URL_ENV = "MIRROR_TALK_PUBLIC_URL"
COLLECTOR_TOKEN_ENV = "MIRROR_TALK_ANALYTICS_COLLECTOR_TOKEN"
OPENPODCAST_TOKEN_ENV = "MIRROR_TALK_OPENPODCAST_TOKEN"
OPENPODCAST_PODCAST_ID_ENV = "MIRROR_TALK_OPENPODCAST_PODCAST_ID"
OPENPODCAST_AUTO_SYNC_ENV = "MIRROR_TALK_OPENPODCAST_AUTO_SYNC"
OPENPODCAST_API_BASE = "https://api.openpodcast.dev/analytics/v1"
OPENPODCAST_DAILY_CHUNK_DAYS = 7
OPENPODCAST_ENDPOINTS = (
    "episodesDailyMetrics", "podcastFollowers", "spotifyImpressionsSources", "spotifyCountries",
)
WEBSITE_PLAYER_URL_ENV = "MIRROR_TALK_WEBSITE_ANALYTICS_URL"
WEBSITE_PLAYER_USER_ENV = "MIRROR_TALK_WEBSITE_ANALYTICS_USER"
WEBSITE_PLAYER_PASSWORD_ENV = "MIRROR_TALK_WEBSITE_ANALYTICS_APP_PASSWORD"
WEBSITE_PLAYER_DEFAULT_URL = "https://mirrortalkpodcast.com"
WEBSITE_PLAYER_ROUTE = "/wp-json/mirror-talk/v1/intelligence/podcast-player"
WEBSITE_PLAYER_SOURCE = "mirror-talk-website"
WEBSITE_PLAYER_WINDOW_DAYS = 30
# First-party WordPress counters -> the same metrics the GA4 player events populate.
WEBSITE_PLAYER_METRICS = {
    "plays": "web_player_play_starts",
    "pauses": "web_player_pauses",
    "progress_25": "web_player_progress_25",
    "progress_50": "web_player_progress_50",
    "progress_75": "web_player_progress_75",
    "completions": "web_player_completions",
}
LOCAL_COLLECTOR_PROVIDERS = {"spotify", "apple_podcasts"}
LOCAL_COLLECTOR_STALE_AFTER = timedelta(days=2)
WEB_PLAYER_EVENTS = {
    "audio_play": "web_player_play_starts",
    "audio_pause": "web_player_pauses",
    "audio_progress_25": "web_player_progress_25",
    "audio_progress_50": "web_player_progress_50",
    "audio_progress_75": "web_player_progress_75",
    "audio_complete": "web_player_completions",
}

GOOGLE_SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/analytics.readonly",
)


class AnalyticsConnectorError(ValueError):
    """A safe, user-facing connector failure."""


class WebsitePlayerError(AnalyticsConnectorError):
    """A website-player sync failure carrying a non-sensitive status code."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class OpenPodcastQueryError(AnalyticsConnectorError):
    """OpenPodcast accepted the request but could not run the analytics query."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _parse_datetime(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


class PodcastAnalyticsConnectors:
    """Own OAuth credentials, collection, retry state, and disconnect behavior."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        self.growth = GrowthIntelligence(db_path)

    @staticmethod
    def _config() -> dict[str, Any]:
        return {
            "client_id": os.environ.get(GOOGLE_CLIENT_ID_ENV, "").strip(),
            "client_secret": os.environ.get(GOOGLE_CLIENT_SECRET_ENV, "").strip(),
            "token_key": os.environ.get(TOKEN_KEY_ENV, "").strip(),
            "ga4_property_id": os.environ.get(GA4_PROPERTY_ENV, "").strip().removeprefix("properties/"),
            "public_url": os.environ.get(PUBLIC_URL_ENV, "").strip().rstrip("/"),
            "collector_token": os.environ.get(COLLECTOR_TOKEN_ENV, "").strip(),
            "openpodcast_token": os.environ.get(OPENPODCAST_TOKEN_ENV, "").strip(),
            "openpodcast_podcast_id": os.environ.get(OPENPODCAST_PODCAST_ID_ENV, "").strip(),
            "openpodcast_auto_sync": os.environ.get(
                OPENPODCAST_AUTO_SYNC_ENV, "false"
            ).strip().casefold() == "true",
            "website_player_url": (
                os.environ.get(WEBSITE_PLAYER_URL_ENV, "").strip() or WEBSITE_PLAYER_DEFAULT_URL
            ).rstrip("/"),
            "website_player_user": os.environ.get(WEBSITE_PLAYER_USER_ENV, "").strip(),
            # WordPress displays application passwords in spaced groups; both forms authenticate.
            "website_player_password": os.environ.get(WEBSITE_PLAYER_PASSWORD_ENV, "").replace(" ", "").strip(),
        }

    @classmethod
    def _cipher(cls) -> Fernet:
        secret = cls._config()["token_key"]
        if len(secret) < 32:
            raise AnalyticsConnectorError("Analytics token encryption is not configured.")
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
        return Fernet(key)

    @classmethod
    def _redirect_uri(cls, origin: str = "") -> str:
        base = cls._config()["public_url"] or origin.rstrip("/")
        if not base:
            raise AnalyticsConnectorError("The public application URL is not configured.")
        return f"{base}/api/analytics-connectors/google/callback"

    def status(self) -> dict[str, Any]:
        config = self._config()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT id, provider, account_email, youtube_channel_id, youtube_channel_title,
                          youtube_channel_thumbnail, sync_ga4, status, scopes_json, connected_at,
                          last_sync_at, last_success_at, last_error_code, last_error_at,
                          next_retry_at, consecutive_failures, revoked_at, updated_at
                   FROM analytics_oauth_connections WHERE provider = 'google'
                   ORDER BY connected_at, id"""
            ).fetchall()
            collector_rows = conn.execute(
                """SELECT provider, enabled, status, last_seen_at, last_sync_at, last_success_at,
                          last_error_code, last_error_at, consecutive_failures, updated_at
                   FROM analytics_browser_collectors ORDER BY provider"""
            ).fetchall()
            openpodcast_event = conn.execute(
                """SELECT event_type, actor, after_json, created_at FROM audit_events
                   WHERE entity_type = 'analytics_connector' AND entity_id = 'openpodcast'
                     AND event_type IN ('analytics_sync_completed', 'analytics_sync_failed')
                   ORDER BY id DESC LIMIT 1"""
            ).fetchone()
            website_player_event = conn.execute(
                """SELECT event_type, after_json, created_at FROM audit_events
                   WHERE entity_type = 'analytics_connector' AND entity_id = 'website_player'
                     AND event_type IN ('analytics_sync_completed', 'analytics_sync_failed')
                   ORDER BY id DESC LIMIT 1"""
            ).fetchone()
        connections = [dict(row) for row in rows]
        for connection in connections:
            connection["scopes"] = json.loads(connection.pop("scopes_json") or "[]")
            connection["sync_ga4"] = bool(connection["sync_ga4"])
        oauth_ready = bool(config["client_id"] and config["client_secret"] and len(config["token_key"]) >= 32)
        collectors = {str(row["provider"]): dict(row) for row in collector_rows}
        for provider in LOCAL_COLLECTOR_PROVIDERS:
            collectors.setdefault(provider, {
                "provider": provider, "enabled": 0, "status": "disconnected",
                "last_seen_at": None, "last_sync_at": None, "last_success_at": None,
                "last_error_code": "", "last_error_at": None,
                "consecutive_failures": 0, "updated_at": None,
            })
        for item in collectors.values():
            item["enabled"] = bool(item["enabled"])
            if item.get("status") == "connected" and str(item.get("last_error_code") or "").startswith(
                "missing_reports_"
            ):
                item["status"] = "degraded"
                item["missing_reports"] = [
                    name for name in str(item["last_error_code"]).removeprefix("missing_reports_").split("_")
                    if name
                ]
            last_seen = _parse_datetime(item.get("last_seen_at"))
            if (
                item["enabled"] and item.get("status") in {"connected", "degraded"} and last_seen
                and _now() - last_seen > LOCAL_COLLECTOR_STALE_AFTER
            ):
                item["status"] = "stale"
        openpodcast_rows: list[dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            openpodcast_rows = [dict(row) for row in conn.execute(
                """SELECT imported_at, period_end FROM current_growth_metric_observations
                   WHERE source_reference LIKE 'openpodcast-api:%'
                   ORDER BY imported_at DESC, id DESC LIMIT 1"""
            ).fetchall()]
            website_player_rows = [dict(row) for row in conn.execute(
                """SELECT imported_at, period_end FROM current_growth_metric_observations
                   WHERE source_reference LIKE ?
                   ORDER BY imported_at DESC, id DESC LIMIT 1""",
                (f"{WEBSITE_PLAYER_SOURCE}:%",),
            ).fetchall()]
        website_player_ready = bool(config["website_player_user"] and config["website_player_password"])
        website_player_details = (
            json.loads(website_player_event["after_json"] or "{}") if website_player_event else {}
        )
        website_player_failed = bool(
            website_player_event and website_player_event["event_type"] == "analytics_sync_failed"
        )
        website_player_status = (
            "error" if website_player_ready and website_player_failed else
            "connected" if website_player_rows else
            "ready" if website_player_ready else "not_configured"
        )
        openpodcast_ready = bool(config["openpodcast_token"] and config["openpodcast_podcast_id"].isdigit())
        openpodcast_auto_sync = bool(config["openpodcast_auto_sync"])
        openpodcast_event_details = json.loads(openpodcast_event["after_json"] or "{}") if openpodcast_event else {}
        openpodcast_status = (
            "connected" if openpodcast_rows else
            "manual" if openpodcast_ready and not openpodcast_auto_sync else
            "ready" if openpodcast_ready else "not_configured"
        )
        if (
            openpodcast_event
            and openpodcast_event["event_type"] == "analytics_sync_failed"
            and (
                openpodcast_auto_sync
                or openpodcast_event["actor"] != "podcast-analytics-automation"
            )
        ):
            openpodcast_status = "error"
        elif (
            openpodcast_rows and openpodcast_event
            and openpodcast_event["event_type"] == "analytics_sync_completed"
            and openpodcast_event_details.get("failed_endpoints")
        ):
            openpodcast_status = "degraded"
        return {
            "openpodcast": {
                "configured": openpodcast_ready,
                "auto_sync_enabled": openpodcast_auto_sync,
                "status": openpodcast_status,
                "podcast_id": config["openpodcast_podcast_id"] if openpodcast_ready else None,
                "last_success_at": openpodcast_rows[0]["imported_at"] if openpodcast_rows else None,
                "latest_period_end": openpodcast_rows[0]["period_end"] if openpodcast_rows else None,
                "last_error_code": openpodcast_event_details.get("error_code", ""),
                "failed_endpoints": sorted(openpodcast_event_details.get("failed_endpoints") or {}),
                "last_error_at": (
                    openpodcast_event["created_at"]
                    if openpodcast_event and (
                        openpodcast_event["event_type"] == "analytics_sync_failed"
                        or openpodcast_status == "degraded"
                    ) else None
                ),
                "required_environment": [
                    OPENPODCAST_TOKEN_ENV, OPENPODCAST_PODCAST_ID_ENV,
                    OPENPODCAST_AUTO_SYNC_ENV,
                ],
            },
            "website_player": {
                "configured": website_player_ready,
                "status": website_player_status,
                "site_url": config["website_player_url"],
                "last_success_at": website_player_rows[0]["imported_at"] if website_player_rows else None,
                "latest_period_end": website_player_rows[0]["period_end"] if website_player_rows else None,
                "last_error_code": website_player_details.get("error_code", "") if website_player_failed else "",
                "last_error_at": website_player_event["created_at"] if website_player_failed else None,
                "required_environment": [WEBSITE_PLAYER_USER_ENV, WEBSITE_PLAYER_PASSWORD_ENV],
            },
            "google": {
                "oauth_configured": oauth_ready,
                "ga4_configured": bool(config["ga4_property_id"]),
                "youtube_supported": True,
                "ga4_supported": True,
                "connections": connections,
                "connection": connections[0] if len(connections) == 1 else None,
                "required_environment": [
                    GOOGLE_CLIENT_ID_ENV,
                    GOOGLE_CLIENT_SECRET_ENV,
                    TOKEN_KEY_ENV,
                    GA4_PROPERTY_ENV,
                ],
            },
            "local_collectors": {
                "configured": len(config["collector_token"]) >= 32,
                "connections": collectors,
                "session_storage": "local_only",
                "required_environment": [COLLECTOR_TOKEN_ENV],
            },
            "unsupported": [
                {"provider": "spotify_creators", "reason": "No supported private creator-analytics API."},
                {"provider": "apple_connect", "reason": "Apple does not provide third-party podcast analytics access."},
            ],
        }

    def openpodcast_auto_sync_due(
        self, *, now: datetime | None = None, cooldown: timedelta = timedelta(hours=20)
    ) -> bool:
        """Return whether the optional connector is explicitly enabled and outside backoff."""
        status = self.status().get("openpodcast", {})
        if not status.get("configured") or not status.get("auto_sync_enabled"):
            return False
        reference_times = [
            parsed for parsed in (
                _parse_datetime(status.get("last_success_at")),
                _parse_datetime(status.get("last_error_at")),
            ) if parsed is not None
        ]
        return not reference_times or (now or _now()) - max(reference_times) >= cooldown

    def website_player_sync_due(
        self, *, now: datetime | None = None, cooldown: timedelta = timedelta(hours=20)
    ) -> bool:
        status = self.status().get("website_player", {})
        if not status.get("configured"):
            return False
        reference_times = [
            parsed for parsed in (
                _parse_datetime(status.get("last_success_at")),
                _parse_datetime(status.get("last_error_at")),
            ) if parsed is not None
        ]
        return not reference_times or (now or _now()) - max(reference_times) >= cooldown

    def sync_website_player(self, *, actor: str, end: date | None = None) -> dict[str, Any]:
        """Collect first-party Mirror Talk website player counts for the last complete 30 days."""
        config = self._config()
        if not (config["website_player_user"] and config["website_player_password"]):
            raise AnalyticsConnectorError("Website player analytics is not configured in production.")
        end = end or _now().date() - timedelta(days=1)
        start = end - timedelta(days=WEBSITE_PLAYER_WINDOW_DAYS - 1)
        user = config["website_player_user"]
        password = config["website_player_password"]

        def fetch(period_start: date) -> dict[str, Any]:
            url = f"{config['website_player_url']}{WEBSITE_PLAYER_ROUTE}?" + urlencode(
                {"start": period_start.isoformat(), "end": end.isoformat()}
            )
            return self._get_website_player_json(url, user, password)

        try:
            payload = fetch(start)
            observations = self._normalize_website_player(payload, start=start, end=end)
            # Exact comparison windows are collected from first-party counters so the
            # dashboard does not depend on GA4 retaining daily audio events.
            window_counts: dict[str, int] = {}
            for days in (7, 28, 90):
                window_start = end - timedelta(days=days - 1)
                window_payload = fetch(window_start)
                window_observations = self._normalize_website_player(
                    window_payload,
                    start=window_start,
                    end=end,
                    source_reference=(
                        f"{WEBSITE_PLAYER_SOURCE}:first-party-window:{days}d"
                    ),
                    include_episodes=False,
                )
                observations.extend(window_observations)
                window_counts[str(days)] = len(window_observations)
        except AnalyticsConnectorError as exc:
            self._audit_website_player(actor, "analytics_sync_failed", {
                "error_code": getattr(exc, "code", "") or "sync_failed",
                "period_start": start.isoformat(), "period_end": end.isoformat(),
            })
            raise
        result = self.growth.record_observations(
            observations, actor=actor, correlation_id=f"website-player-{start.isoformat()}-{end.isoformat()}"
        )
        self._audit_website_player(actor, "analytics_sync_completed", {
            "period_start": start.isoformat(), "period_end": end.isoformat(),
            "observation_count": len(observations),
            "inserted": int(result.get("inserted") or 0), "duplicates": int(result.get("duplicates") or 0),
        })
        return {
            **result, "status": "completed", "observations": len(observations),
            "period_start": start.isoformat(), "period_end": end.isoformat(),
            "exact_windows": window_counts,
        }

    def _audit_website_player(self, actor: str, event_type: str, details: dict[str, Any]) -> None:
        with connect_database(self.db_path) as conn:
            self._audit(
                conn, event_type, actor, "First-party website player analytics synchronization",
                {"provider": "website_player", **details},
            )
            conn.commit()

    @staticmethod
    def _get_website_player_json(url: str, user: str, password: str) -> dict[str, Any]:
        credential = base64.b64encode(f"{user}:{password}".encode()).decode()
        request = Request(url, headers={"Authorization": f"Basic {credential}", "Accept": "application/json"})
        try:
            with urlopen(request, timeout=25) as response:  # noqa: S310 - configured first-party site
                payload = json.loads(response.read(2_000_000))
        except HTTPError as exc:
            if exc.code in {401, 403}:
                raise WebsitePlayerError(
                    "The website rejected the configured analytics credential.", "credential_rejected"
                ) from exc
            if exc.code == 404:
                raise WebsitePlayerError(
                    "The website has not published the podcast player report yet.", "report_unavailable"
                ) from exc
            raise WebsitePlayerError("Website player analytics could not be synchronized.", "http_error") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise WebsitePlayerError("Website player analytics could not be synchronized.", "unreachable") from exc
        if not isinstance(payload, dict):
            raise WebsitePlayerError("The website returned an unexpected player report.", "invalid_response")
        return payload

    @staticmethod
    def _normalize_website_player(
        payload: dict[str, Any],
        *,
        start: date,
        end: date,
        source_reference: str = "",
        include_episodes: bool = True,
    ) -> list[dict[str, Any]]:
        if (
            payload.get("period_start") != start.isoformat()
            or payload.get("period_end") != end.isoformat()
            or not isinstance(payload.get("totals"), dict)
            or not isinstance(payload.get("episodes", []), list)
        ):
            raise WebsitePlayerError("The website returned an unexpected player report.", "invalid_response")

        def counts(values: dict[str, Any]) -> dict[str, int]:
            parsed = {}
            for field, metric in WEBSITE_PLAYER_METRICS.items():
                value = values.get(field, 0)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    raise WebsitePlayerError("The website returned an unexpected player report.", "invalid_response")
                parsed[metric] = int(value)
            return parsed

        common = {
            "provider": "website", "period_start": start.isoformat(), "period_end": end.isoformat(),
            "traffic_scope": "all", "source_class": "website",
            "source_reference": source_reference or f"{WEBSITE_PLAYER_SOURCE}:first-party-player",
        }
        # A verified zero is real evidence from this first-party source, so totals are always stored.
        observations = [
            {**common, "metric_name": metric, "metric_value": value}
            for metric, value in counts(payload["totals"]).items()
        ]
        if not include_episodes:
            return observations
        for episode in payload.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            title = re.sub(r"\s+", " ", str(episode.get("episode_title") or "")).strip()[:300]
            if not title:
                continue
            reference = str(episode.get("episode_id") or "").strip()[:160]
            content_id = f"site:{reference}" if reference else "site-title:" + hashlib.sha256(
                title.casefold().encode()
            ).hexdigest()[:24]
            for metric, value in counts(episode).items():
                if value:
                    observations.append({
                        **common, "metric_name": metric, "metric_value": value,
                        "platform_content_id": content_id, "platform_content_title": title,
                    })
        return observations

    def sync_openpodcast(self, *, actor: str, start: date | None = None, end: date | None = None) -> dict[str, Any]:
        """Collect read-only, show-level OpenPodcast evidence without persisting its bearer token."""
        config = self._config()
        token = config["openpodcast_token"]
        podcast_id = config["openpodcast_podcast_id"]
        if not token or not podcast_id.isdigit():
            raise AnalyticsConnectorError("OpenPodcast analytics is not configured in production.")
        end = end or _now().date()
        start = start or end - timedelta(days=29)
        if start > end or (end - start).days > 366:
            raise AnalyticsConnectorError("OpenPodcast sync dates must cover no more than 367 days.")

        payloads: dict[str, dict[str, Any]] = {}
        failed_endpoints: dict[str, str] = {}
        for endpoint in OPENPODCAST_ENDPOINTS:
            try:
                payloads[endpoint] = self._get_openpodcast_endpoint(
                    podcast_id, endpoint, token, start=start, end=end,
                )
            except AnalyticsConnectorError as exc:
                error_code = self._openpodcast_error_code(exc, endpoint)
                if error_code == "credential_rejected":
                    self._audit_openpodcast_failure(actor, podcast_id, endpoint, error_code)
                    raise AnalyticsConnectorError(
                        f"OpenPodcast analytics endpoint {endpoint} could not be synchronized."
                    ) from exc
                failed_endpoints[endpoint] = error_code
        if not payloads:
            endpoint, error_code = next(iter(failed_endpoints.items()))
            self._audit_openpodcast_failure(
                actor, podcast_id, endpoint, error_code, failed_endpoints=failed_endpoints
            )
            raise AnalyticsConnectorError(
                f"OpenPodcast analytics endpoint {endpoint} could not be synchronized."
            )
        try:
            observations = self._normalize_openpodcast(payloads, start=start, end=end)
            if not observations:
                if failed_endpoints:
                    endpoint, error_code = next(iter(failed_endpoints.items()))
                    self._audit_openpodcast_failure(
                        actor, podcast_id, endpoint, error_code, failed_endpoints=failed_endpoints
                    )
                    raise AnalyticsConnectorError(
                        f"OpenPodcast analytics endpoint {endpoint} could not be synchronized."
                    )
                raise AnalyticsConnectorError("OpenPodcast returned no usable analytics for the selected period.")
            correlation_id = f"openpodcast-{podcast_id}-{start.isoformat()}-{end.isoformat()}"
            result = self.growth.record_observations(observations, actor=actor, correlation_id=correlation_id)
        except AnalyticsConnectorError:
            raise
        except (TypeError, ValueError) as exc:
            raise AnalyticsConnectorError("OpenPodcast returned analytics values that could not be validated.") from exc
        partial = {
            "failed_endpoints": failed_endpoints,
            "error_code": next(iter(failed_endpoints.values())),
        } if failed_endpoints else {}
        with connect_database(self.db_path) as conn:
            self._audit(
                conn, "analytics_sync_completed", actor, "Read-only OpenPodcast analytics synchronization",
                {"provider": "openpodcast", "podcast_id": podcast_id, "period_start": start.isoformat(),
                 "period_end": end.isoformat(), **result, **partial},
            )
            conn.commit()
        return {
            **result, "status": "partial" if failed_endpoints else "completed",
            "period_start": start.isoformat(), "period_end": end.isoformat(),
            **({"failed_endpoints": sorted(failed_endpoints)} if failed_endpoints else {}),
        }

    def _get_openpodcast_endpoint(
        self, podcast_id: str, endpoint: str, token: str, *, start: date, end: date,
    ) -> dict[str, Any]:
        """Fetch one endpoint, splitting per-episode daily metrics into bounded windows.

        ``episodesDailyMetrics`` returns one row per catalog episode per day (about 18 MB
        for 30 days of a 2,000-episode catalog), so one request exceeds the response cap.
        """
        def fetch(window_start: date, window_end: date) -> dict[str, Any]:
            query = urlencode({"start": window_start.isoformat(), "end": window_end.isoformat()})
            return self._get_openpodcast_json(f"{OPENPODCAST_API_BASE}/{podcast_id}/{endpoint}?{query}", token)

        if endpoint != "episodesDailyMetrics":
            return fetch(start, end)
        rows: list[Any] = []
        window_start = start
        while window_start <= end:
            window_end = min(end, window_start + timedelta(days=OPENPODCAST_DAILY_CHUNK_DAYS - 1))
            rows.extend(fetch(window_start, window_end).get("data") or [])
            window_start = window_end + timedelta(days=1)
        return {"data": rows}

    @staticmethod
    def _openpodcast_error_code(exc: AnalyticsConnectorError, endpoint: str) -> str:
        """Return a safe diagnostic code without upstream bodies or credentials."""
        if "credential" in str(exc).casefold():
            return "credential_rejected"
        if isinstance(exc, OpenPodcastQueryError):
            return f"upstream_query_failed:{endpoint}"
        if "too large" in str(exc).casefold():
            return f"response_too_large:{endpoint}"
        cause = exc.__cause__
        if isinstance(cause, HTTPError):
            return f"http_{cause.code}:{endpoint}"
        if isinstance(cause, (TimeoutError, URLError)):
            return f"network_failed:{endpoint}"
        if isinstance(cause, json.JSONDecodeError):
            return f"invalid_response:{endpoint}"
        return f"endpoint_failed:{endpoint}"

    def _audit_openpodcast_failure(
        self, actor: str, podcast_id: str, endpoint: str, error_code: str,
        *, failed_endpoints: dict[str, str] | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "provider": "openpodcast", "podcast_id": podcast_id,
            "endpoint": endpoint, "error_code": error_code,
        }
        if failed_endpoints:
            details["failed_endpoints"] = failed_endpoints
        with connect_database(self.db_path) as conn:
            self._audit(
                conn, "analytics_sync_failed", actor,
                "OpenPodcast analytics synchronization failed", details,
            )
            conn.commit()

    @staticmethod
    def _normalize_openpodcast(payloads: dict[str, dict[str, Any]], *, start: date, end: date) -> list[dict[str, Any]]:
        observations: list[dict[str, Any]] = []

        def add(provider: str, metric: str, value: Any, period_start: str, period_end: str, endpoint: str) -> None:
            if value in (None, ""):
                return
            observations.append({
                "provider": provider, "metric_name": metric, "metric_value": value,
                "period_start": period_start, "period_end": period_end, "traffic_scope": "all",
                "source_reference": f"openpodcast-api:{endpoint}",
                "source_class": "aggregator_copy",
                "overlap_group": f"{provider}_native_{metric}",
            })

        daily: dict[tuple[str, str, str], float] = {}
        # Rows are per episode. Plays add up to show totals; per-episode listener counts
        # do not, because one listener of several episodes would be counted repeatedly.
        metric_map = {
            "spotify_streams": ("spotify", "plays"),
            "apple_plays": ("apple_podcasts", "plays"),
        }
        for row in payloads.get("episodesDailyMetrics", {}).get("data") or []:
            day = str(row.get("date") or "")[:10]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                continue
            for field, (provider, metric) in metric_map.items():
                if row.get(field) not in (None, ""):
                    key = (provider, metric, day)
                    daily[key] = daily.get(key, 0.0) + float(row[field])
        for (provider, metric, day), value in daily.items():
            add(provider, metric, value, day, day, "episodesDailyMetrics")

        for row in payloads.get("podcastFollowers", {}).get("data") or []:
            day = str(row.get("date") or "")[:10]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                add("spotify", "followers", row.get("spotify_total_followers"), day, day, "podcastFollowers")
                add("apple_podcasts", "followers", row.get("apple_total_followers"), day, day, "podcastFollowers")
        for row in payloads.get("spotifyImpressionsSources", {}).get("data") or []:
            source = str(row.get("source_id") or "").strip().casefold()
            metric = {"home": "spotify_home_impressions", "search": "spotify_search_impressions"}.get(source)
            if metric:
                add("spotify", metric, row.get("impression_count"), str(row.get("date_start") or start),
                    str(row.get("date_end") or end), "spotifyImpressionsSources")
        for row in payloads.get("spotifyCountries", {}).get("data") or []:
            country = re.sub(r"[^a-z0-9]+", "_", str(row.get("spotify_country_shortcode") or "").casefold()).strip("_")
            if country:
                add("spotify", f"country_listeners_{country}", row.get("spotify_listeners"),
                    start.isoformat(), end.isoformat(), "spotifyCountries")
        return observations

    @staticmethod
    def _local_provider(provider: str) -> str:
        normalized = str(provider or "").strip().casefold()
        if normalized not in LOCAL_COLLECTOR_PROVIDERS:
            raise AnalyticsConnectorError("The local collector supports only Spotify and Apple Podcasts.")
        return normalized

    def set_local_collector(self, provider: str, *, enabled: bool, actor: str) -> dict[str, Any]:
        provider = self._local_provider(provider)
        if enabled and len(self._config()["collector_token"]) < 32:
            raise AnalyticsConnectorError("The local analytics collector token is not configured in production.")
        now = _iso(_now())
        status = "waiting" if enabled else "disconnected"
        with connect_database(self.db_path) as conn:
            conn.execute(
                """INSERT INTO analytics_browser_collectors (provider, enabled, status, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(provider) DO UPDATE SET enabled=excluded.enabled, status=excluded.status,
                     last_error_code='', last_error_at=NULL, consecutive_failures=0, updated_at=excluded.updated_at""",
                (provider, int(enabled), status, now),
            )
            self._audit(
                conn, "analytics_local_collector_changed", actor,
                "Local-only browser analytics collector changed",
                {"provider": provider, "enabled": bool(enabled), "session_storage": "local_only"},
            )
            conn.commit()
        return {"provider": provider, "enabled": bool(enabled), "status": status}

    def register_local_collector(self, provider: str, *, token: str) -> dict[str, Any]:
        """Enable a collector during owner-run bootstrap using the ingestion credential."""
        expected = self._config()["collector_token"]
        if len(expected) < 32 or not secrets.compare_digest(str(token or ""), expected):
            raise AnalyticsConnectorError("The local analytics collector credential is invalid.")
        return self.set_local_collector(
            provider, enabled=True, actor="local-analytics-bootstrap"
        )

    def ingest_local_export(
        self, *, provider: str, token: str, csv_text: str, source_reference: str
    ) -> dict[str, Any]:
        provider = self._local_provider(provider)
        expected = self._config()["collector_token"]
        if len(expected) < 32 or not secrets.compare_digest(str(token or ""), expected):
            raise AnalyticsConnectorError("The local analytics collector credential is invalid.")
        now = _now()
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                "SELECT enabled FROM analytics_browser_collectors WHERE provider=?", (provider,)
            ).fetchone()
        if not row or not bool(row[0]):
            raise AnalyticsConnectorError("This local analytics collector is disabled in Podcast Reach.")
        try:
            preview = self.growth.preview_csv(
                csv_text, provider=provider, source_reference=source_reference, mapping=None
            )
            if int(preview["summary"].get("invalid") or 0):
                raise AnalyticsConnectorError(
                    "The provider export contains rows that require review; nothing was imported automatically."
                )
            observations = preview.get("observations") or []
            duplicate_count = int(preview["summary"].get("duplicates") or 0)
            if not observations and duplicate_count:
                result = {
                    "submitted": duplicate_count,
                    "inserted": 0,
                    "duplicates": duplicate_count,
                }
            elif not observations:
                raise AnalyticsConnectorError("The provider export contains no new valid observations.")
            else:
                result = self.growth.record_observations(
                    observations,
                    actor="local-analytics-collector",
                    correlation_id=f"local-{provider}-{hashlib.sha256(csv_text.encode()).hexdigest()[:20]}",
                )
        except Exception as exc:
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE analytics_browser_collectors SET status='error', last_seen_at=?, last_sync_at=?,
                       last_error_code='validation_failed', last_error_at=?,
                       consecutive_failures=consecutive_failures+1, updated_at=? WHERE provider=?""",
                    (_iso(now), _iso(now), _iso(now), _iso(now), provider),
                )
                conn.commit()
            if isinstance(exc, AnalyticsConnectorError):
                raise
            raise AnalyticsConnectorError("The provider export could not be validated safely.") from exc
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE analytics_browser_collectors SET status='connected', last_seen_at=?, last_sync_at=?,
                   last_success_at=?, last_error_code='', last_error_at=NULL,
                   consecutive_failures=0, updated_at=? WHERE provider=?""",
                (_iso(now), _iso(now), _iso(now), _iso(now), provider),
            )
            self._audit(
                conn, "analytics_local_sync_completed", "local-analytics-collector",
                "Validated local browser analytics export synchronized",
                {"provider": provider, "source_reference": source_reference,
                 "submitted": int(result.get("submitted") or 0),
                 "inserted": int(result.get("inserted") or 0),
                 "duplicates": int(result.get("duplicates") or 0)},
            )
            conn.commit()
        return {"provider": provider, "status": "completed", **result}

    def report_local_collector_status(
        self, *, provider: str, token: str, status: str, error_code: str = ""
    ) -> dict[str, Any]:
        provider = self._local_provider(provider)
        expected = self._config()["collector_token"]
        if len(expected) < 32 or not secrets.compare_digest(str(token or ""), expected):
            raise AnalyticsConnectorError("The local analytics collector credential is invalid.")
        normalized_status = str(status or "").strip().casefold()
        if normalized_status not in {"waiting", "connected", "degraded", "error", "reauth_required"}:
            raise AnalyticsConnectorError("The local collector reported an unsupported status.")
        safe_error = re.sub(r"[^a-z0-9_]+", "_", str(error_code or "").casefold()).strip("_")[:80]
        now = _iso(_now())
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                "SELECT enabled FROM analytics_browser_collectors WHERE provider=?", (provider,)
            ).fetchone()
            if not row or not bool(row[0]):
                raise AnalyticsConnectorError("This local analytics collector is disabled in Podcast Reach.")
            failed = normalized_status in {"error", "reauth_required"}
            # Degraded runs saved reports but missed optional breakdowns; keep the reason visible
            # without counting the run as a failure.
            explained = failed or normalized_status == "degraded"
            stored_status = "connected" if normalized_status == "degraded" else normalized_status
            if normalized_status == "degraded" and not safe_error.startswith("missing_reports_"):
                raise AnalyticsConnectorError("A degraded collector run must name its missing reports.")
            conn.execute(
                """UPDATE analytics_browser_collectors SET status=?, last_seen_at=?,
                   last_error_code=?, last_error_at=?,
                   consecutive_failures=CASE WHEN ? THEN consecutive_failures+1 ELSE 0 END,
                   updated_at=? WHERE provider=?""",
                (stored_status, now, safe_error if explained else "", now if explained else None,
                 int(failed), now, provider),
            )
            conn.commit()
        return {"provider": provider, "status": normalized_status, "error_code": safe_error if failed else ""}

    def begin_google(self, *, actor: str, origin: str) -> dict[str, str]:
        config = self._config()
        if not (config["client_id"] and config["client_secret"] and len(config["token_key"]) >= 32):
            raise AnalyticsConnectorError("Google analytics OAuth is not configured in production.")
        state = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).decode().rstrip("=")
        state_hash = hashlib.sha256(state.encode()).hexdigest()
        now = _now()
        with connect_database(self.db_path) as conn:
            conn.execute("DELETE FROM analytics_oauth_states WHERE expires_at < ? OR consumed_at IS NOT NULL", (_iso(now),))
            conn.execute(
                """INSERT INTO analytics_oauth_states
                   (state_hash, actor, code_verifier_ciphertext, expires_at, created_at) VALUES (?, ?, ?, ?, ?)""",
                (state_hash, actor, self._cipher().encrypt(code_verifier.encode()).decode(),
                 _iso(now + timedelta(minutes=10)), _iso(now)),
            )
            conn.commit()
        params = {
            "client_id": config["client_id"],
            "redirect_uri": self._redirect_uri(origin),
            "response_type": "code",
            "scope": " ".join(GOOGLE_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return {"authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)}

    def complete_google(self, *, state: str, code: str, origin: str) -> dict[str, Any]:
        if not state or not code:
            raise AnalyticsConnectorError("Google authorization was not completed.")
        state_hash = hashlib.sha256(state.encode()).hexdigest()
        now = _now()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            row = conn.execute(
                "SELECT actor, code_verifier_ciphertext, expires_at, consumed_at FROM analytics_oauth_states WHERE state_hash = ?",
                (state_hash,),
            ).fetchone()
            if not row or row["consumed_at"] or str(row["expires_at"]) < _iso(now):
                raise AnalyticsConnectorError("Google authorization state is invalid or expired.")
            changed = conn.execute(
                "UPDATE analytics_oauth_states SET consumed_at = ? WHERE state_hash = ? AND consumed_at IS NULL",
                (_iso(now), state_hash),
            ).rowcount
            conn.commit()
        if changed != 1:
            raise AnalyticsConnectorError("Google authorization state was already used.")
        try:
            code_verifier = self._cipher().decrypt(str(row["code_verifier_ciphertext"]).encode()).decode()
        except InvalidToken as exc:
            raise AnalyticsConnectorError("Google authorization state could not be verified.") from exc
        token = self._post_form(
            "https://oauth2.googleapis.com/token",
            {
                "code": code,
                "client_id": self._config()["client_id"],
                "client_secret": self._config()["client_secret"],
                "redirect_uri": self._redirect_uri(origin),
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
        )
        refresh_token = str(token.get("refresh_token") or "")
        if not refresh_token:
            raise AnalyticsConnectorError("Google did not issue durable offline access. Reconnect and grant consent.")
        access_token = str(token.get("access_token") or "")
        profile = self._get_json("https://openidconnect.googleapis.com/v1/userinfo", access_token)
        channel_payload = self._get_json(
            "https://www.googleapis.com/youtube/v3/channels?" + urlencode({
                "part": "id,snippet,statistics", "mine": "true", "maxResults": 50,
            }),
            access_token,
        )
        channel_items = channel_payload.get("items") or []
        if not channel_items:
            raise AnalyticsConnectorError("This Google account does not expose an owned YouTube channel.")
        channel = channel_items[0]
        channel_id = str(channel.get("id") or "").strip()
        snippet = channel.get("snippet") or {}
        if not channel_id:
            raise AnalyticsConnectorError("Google did not return a stable YouTube channel id.")
        thumbnails = snippet.get("thumbnails") or {}
        thumbnail = str((thumbnails.get("default") or thumbnails.get("medium") or {}).get("url") or "")
        cipher = self._cipher().encrypt(refresh_token.encode()).decode()
        scopes = sorted(set(str(token.get("scope") or "").split()))
        with connect_database(self.db_path) as conn:
            existing = conn.execute(
                "SELECT id, sync_ga4 FROM analytics_oauth_connections WHERE provider='google' AND youtube_channel_id=?",
                (channel_id,),
            ).fetchone()
            has_primary = bool(conn.execute(
                "SELECT 1 FROM analytics_oauth_connections WHERE provider='google' AND sync_ga4=1 LIMIT 1"
            ).fetchone())
            sync_ga4 = int(existing[1]) if existing else (0 if has_primary else 1)
            conn.execute(
                """INSERT INTO analytics_oauth_connections
                   (provider, account_subject, account_email, youtube_channel_id, youtube_channel_title,
                    youtube_channel_thumbnail, sync_ga4, refresh_token_ciphertext, scopes_json,
                    status, connected_at, consecutive_failures, updated_at)
                   VALUES ('google', ?, ?, ?, ?, ?, ?, ?, ?, 'connected', ?, 0, ?)
                   ON CONFLICT(provider, youtube_channel_id) DO UPDATE SET
                     account_subject=excluded.account_subject, account_email=excluded.account_email,
                     youtube_channel_title=excluded.youtube_channel_title,
                     youtube_channel_thumbnail=excluded.youtube_channel_thumbnail,
                     refresh_token_ciphertext=excluded.refresh_token_ciphertext, scopes_json=excluded.scopes_json,
                     status='connected', connected_at=excluded.connected_at, last_error_code='',
                     last_error_at=NULL, next_retry_at=NULL, consecutive_failures=0, revoked_at=NULL,
                     updated_at=excluded.updated_at""",
                (str(profile.get("sub") or ""), str(profile.get("email") or ""), channel_id,
                 str(snippet.get("title") or channel_id), thumbnail, sync_ga4, cipher,
                 json.dumps(scopes), _iso(now), _iso(now)),
            )
            connection_id = int(conn.execute(
                "SELECT id FROM analytics_oauth_connections WHERE provider='google' AND youtube_channel_id=?",
                (channel_id,),
            ).fetchone()[0])
            self._audit(conn, "analytics_oauth_connected", str(row["actor"]), "Read-only Google analytics access granted",
                        {"provider": "google", "connection_id": connection_id, "account_email": str(profile.get("email") or ""),
                         "youtube_channel_id": channel_id, "youtube_channel_title": str(snippet.get("title") or channel_id),
                         "scopes": scopes})
            conn.commit()
        return {"status": "connected", "connection_id": connection_id,
                "account_email": str(profile.get("email") or ""), "youtube_channel_id": channel_id,
                "youtube_channel_title": str(snippet.get("title") or channel_id)}

    def sync_google(self, *, actor: str, force: bool = False, connection_id: int | None = None) -> dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            if connection_id is None:
                rows = conn.execute(
                    "SELECT * FROM analytics_oauth_connections WHERE provider='google' AND status != 'disconnected' ORDER BY id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM analytics_oauth_connections WHERE provider='google' AND id=?", (connection_id,)
                ).fetchall()
        if not rows:
            return {"status": "not_connected", "inserted": 0}
        results = []
        for row in rows:
            try:
                results.append(self._sync_google_connection(row, actor=actor, force=force))
            except AnalyticsConnectorError as exc:
                results.append({
                    "status": "failed",
                    "connection_id": int(row["id"]),
                    "inserted": 0,
                    "error": str(exc)[:200],
                })
        return {
            "status": "completed" if all(item["status"] in {"completed", "fresh", "retry_scheduled"} for item in results) else "partial",
            "connections": results,
            "inserted": sum(int(item.get("inserted") or 0) for item in results),
            "duplicates": sum(int(item.get("duplicates") or 0) for item in results),
            "observations": sum(int(item.get("observations") or 0) for item in results),
        }

    def google_youtube_access_tokens(self) -> list[dict[str, Any]]:
        """Return short-lived OAuth tokens for connected YouTube channels.

        Used by first-party social engagement collection so statistics come
        straight from the YouTube Data API instead of a third-party aggregator.
        """
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT id, refresh_token_ciphertext FROM analytics_oauth_connections
                   WHERE provider='google' AND status='connected' AND refresh_token_ciphertext != ''
                   ORDER BY id"""
            ).fetchall()
        tokens: list[dict[str, Any]] = []
        for row in rows:
            try:
                refresh = self._cipher().decrypt(str(row["refresh_token_ciphertext"]).encode()).decode()
                access = self._refresh_access_token(refresh)
            except Exception:
                continue
            if access:
                tokens.append({"connection_id": int(row["id"]), "access_token": access})
        return tokens

    def _sync_google_connection(self, row: Any, *, actor: str, force: bool) -> dict[str, Any]:
        connection_id = int(row["id"])
        if row["status"] == "revoked":
            return {"status": "reconnect_required", "connection_id": connection_id, "inserted": 0}
        now = _now()
        if not force:
            if row["last_success_at"] and now - datetime.fromisoformat(str(row["last_success_at"]).replace("Z", "+00:00")) < timedelta(hours=20):
                return {"status": "fresh", "connection_id": connection_id, "inserted": 0}
            if row["next_retry_at"] and str(row["next_retry_at"]) > _iso(now):
                return {"status": "retry_scheduled", "connection_id": connection_id, "inserted": 0}
        try:
            refresh = self._cipher().decrypt(str(row["refresh_token_ciphertext"]).encode()).decode()
        except (InvalidToken, AnalyticsConnectorError) as exc:
            self._record_failure(connection_id, "credential_decryption_failed", revoked=True)
            raise AnalyticsConnectorError("Stored Google authorization cannot be decrypted; reconnect the account.") from exc
        try:
            access = self._refresh_access_token(refresh)
            channel_id = str(row["youtube_channel_id"] or "")
            channel_title = str(row["youtube_channel_title"] or "")
            if not channel_id:
                identity = self._youtube_channel_identity(access)
                channel_id, channel_title = identity["id"], identity["title"]
                with connect_database(self.db_path) as conn:
                    conflict = conn.execute(
                        "SELECT id FROM analytics_oauth_connections WHERE provider='google' AND youtube_channel_id=? AND id!=?",
                        (channel_id, connection_id),
                    ).fetchone()
                    if conflict:
                        raise AnalyticsConnectorError("This YouTube channel is already connected; disconnect the legacy duplicate.")
                    conn.execute(
                        """UPDATE analytics_oauth_connections
                           SET youtube_channel_id=?, youtube_channel_title=?, youtube_channel_thumbnail=?, updated_at=?
                           WHERE id=?""",
                        (channel_id, channel_title, identity["thumbnail"], _iso(now), connection_id),
                    )
                    conn.commit()
            observations = self._collect_google(
                access, channel_id=channel_id, channel_title=channel_title, sync_ga4=bool(row["sync_ga4"]),
            )
            result = self.growth.record_observations(
                observations, actor=actor, correlation_id=f"google-sync-{connection_id}-{now.date().isoformat()}"
            ) if observations else {"inserted": 0, "duplicates": 0}
        except AnalyticsConnectorError as exc:
            code = "authorization_revoked" if "authorization" in str(exc).lower() else "provider_sync_failed"
            self._record_failure(connection_id, code, revoked=code == "authorization_revoked")
            raise
        except Exception as exc:
            self._record_failure(connection_id, "provider_sync_failed", revoked=False)
            raise AnalyticsConnectorError("A configured Google analytics source could not be synchronized.") from exc
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE analytics_oauth_connections SET status='connected', last_sync_at=?, last_success_at=?,
                   last_error_code='', last_error_at=NULL, next_retry_at=NULL, consecutive_failures=0, updated_at=?
                   WHERE provider='google' AND id=?""",
                (_iso(now), _iso(now), _iso(now), connection_id),
            )
            self._audit(conn, "analytics_sync_completed", actor, "Scheduled private analytics synchronization",
                        {"provider": "google", "connection_id": connection_id,
                         "youtube_channel_id": str(row["youtube_channel_id"] or ""), "observation_count": len(observations),
                         "inserted": int(result.get("inserted") or 0), "duplicates": int(result.get("duplicates") or 0)})
            conn.commit()
        return {"status": "completed", "connection_id": connection_id, **result, "observations": len(observations)}

    def _youtube_channel_identity(self, access_token: str) -> dict[str, str]:
        payload = self._get_json(
            "https://www.googleapis.com/youtube/v3/channels?" + urlencode({
                "part": "id,snippet", "mine": "true", "maxResults": 50,
            }),
            access_token,
        )
        items = payload.get("items") or []
        if not items or not str(items[0].get("id") or "").strip():
            raise AnalyticsConnectorError("This Google account does not expose an owned YouTube channel.")
        snippet = items[0].get("snippet") or {}
        thumbnails = snippet.get("thumbnails") or {}
        return {
            "id": str(items[0]["id"]),
            "title": str(snippet.get("title") or items[0]["id"]),
            "thumbnail": str((thumbnails.get("default") or thumbnails.get("medium") or {}).get("url") or ""),
        }

    def disconnect_google(self, *, actor: str = "admin", connection_id: int | None = None) -> dict[str, Any]:
        with connect_database(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, refresh_token_ciphertext FROM analytics_oauth_connections WHERE provider='google'"
                + (" AND id=?" if connection_id is not None else ""),
                (connection_id,) if connection_id is not None else (),
            ).fetchall()
        if connection_id is None and len(rows) > 1:
            raise AnalyticsConnectorError("Choose the specific Google channel to disconnect.")
        row = rows[0] if rows else None
        if row and row[1]:
            try:
                refresh = self._cipher().decrypt(str(row[1]).encode()).decode()
                self._post_form("https://oauth2.googleapis.com/revoke", {"token": refresh}, expect_json=False)
            except Exception:
                pass  # Local revocation must still remove retained authorization.
        now = _iso(_now())
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE analytics_oauth_connections SET refresh_token_ciphertext='', status='disconnected',
                   revoked_at=?, next_retry_at=NULL, updated_at=? WHERE provider='google' AND id=?""",
                (now, now, int(row[0]) if row else -1),
            )
            self._audit(conn, "analytics_oauth_disconnected", actor, "Retained Google refresh token deleted",
                        {"provider": "google", "status": "disconnected"})
            conn.commit()
        return {"status": "disconnected", "connection_id": int(row[0]) if row else connection_id}

    def _collect_google(self, access_token: str, *, channel_id: str = "", channel_title: str = "",
                        sync_ga4: bool = True) -> list[dict[str, Any]]:
        end = date.today() - timedelta(days=3)
        start = end - timedelta(days=27)
        common = {"period_start": start.isoformat(), "period_end": end.isoformat(), "traffic_scope": "all"}
        rows: list[dict[str, Any]] = []
        channel_selector = f"channel=={channel_id}" if channel_id else "channel==MINE"
        youtube_provider = f"youtube:{channel_id}" if channel_id else "youtube"
        youtube_reference = f"youtube-analytics-api:{channel_id or 'mine'}"
        yt = self._get_json("https://youtubeanalytics.googleapis.com/v2/reports?" + urlencode({
            "ids": channel_selector, "startDate": start.isoformat(), "endDate": end.isoformat(),
            "metrics": "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage",
        }), access_token)
        values = list((yt.get("rows") or [[0, 0, 0, 0]])[0])
        values.extend([0] * max(0, 4 - len(values)))
        for metric, value in (("plays", values[0]), ("watch_time_hours", float(values[1]) / 60),
                              ("average_view_duration_seconds", values[2]),
                              ("average_view_percentage", values[3])):
            rows.append({**common, "provider": youtube_provider, "metric_name": metric, "metric_value": value,
                         "source_reference": youtube_reference,
                         "overlap_group": f"{youtube_provider}_native_{metric}"})
        lifetime_start = date(2005, 4, 23)
        lifetime = self._get_json("https://youtubeanalytics.googleapis.com/v2/reports?" + urlencode({
            "ids": channel_selector, "startDate": lifetime_start.isoformat(), "endDate": end.isoformat(),
            "metrics": "views,estimatedMinutesWatched",
        }), access_token)
        lifetime_values = list((lifetime.get("rows") or [[0, 0]])[0])
        lifetime_values.extend([0] * max(0, 2 - len(lifetime_values)))
        for metric, value in (
            ("lifetime_plays", lifetime_values[0]),
            ("lifetime_watch_time_hours", float(lifetime_values[1]) / 60),
        ):
            rows.append({
                "provider": youtube_provider, "metric_name": metric, "metric_value": value,
                "period_start": lifetime_start.isoformat(), "period_end": end.isoformat(),
                "traffic_scope": "all", "source_reference": youtube_reference,
            })
        channel = self._get_json(
            "https://www.googleapis.com/youtube/v3/channels?" + urlencode(
                {"part": "statistics", "id": channel_id} if channel_id else {"part": "statistics", "mine": "true"}
            ),
            access_token,
        )
        channel_items = channel.get("items") or []
        if channel_items:
            subscriber_count = (channel_items[0].get("statistics") or {}).get("subscriberCount")
            if subscriber_count is not None:
                today = date.today().isoformat()
                rows.append({"provider": youtube_provider, "metric_name": "subscribers", "metric_value": subscriber_count,
                             "period_start": today, "period_end": today, "traffic_scope": "all",
                             "source_reference": f"youtube-data-api:{channel_id or 'mine'}"})
        rows.extend(self._youtube_dimension(access_token, start, end, "deviceType", "device",
                                            channel_selector, youtube_provider, youtube_reference))
        rows.extend(self._youtube_dimension(access_token, start, end, "country", "country",
                                            channel_selector, youtube_provider, youtube_reference))
        rows.extend(self._youtube_demographics(
            access_token, start, end, channel_selector, youtube_provider, youtube_reference
        ))
        rows.extend(self._youtube_traffic_sources(
            access_token, start, end, channel_selector, youtube_provider, youtube_reference
        ))
        rows.extend(self._youtube_video_performance(
            access_token, start, end, channel_selector, youtube_provider, youtube_reference
        ))
        rows.extend(self._youtube_video_performance(
            access_token, lifetime_start, end, channel_selector, youtube_provider,
            youtube_reference, lifetime=True,
        ))

        property_id = self._config()["ga4_property_id"]
        if property_id and sync_ga4:
            organic_filter = {
                "filter": {"fieldName": "sessionDefaultChannelGroup", "stringFilter": {
                    "matchType": "EXACT", "value": "Organic Search", "caseSensitive": False,
                }}
            }
            ga = self._ga4_report(
                access_token, property_id, start, end, [], ["activeUsers"],
                dimension_filter=organic_filter,
            )
            active = ((ga.get("rows") or [{}])[0].get("metricValues") or [{"value": 0}])[0]["value"]
            rows.append({**common, "provider": "website", "metric_name": "organic_reach", "metric_value": active,
                         "traffic_scope": "organic", "source_reference": "ga4-data-api"})
            rows.extend(self._ga4_dimensions(access_token, property_id, start, end, "deviceCategory", "device"))
            rows.extend(self._ga4_dimensions(access_token, property_id, start, end, "country", "country"))
            rows.extend(self._ga4_web_player_events(access_token, property_id, start, end))
            rows.extend(self._ga4_web_player_referrals(access_token, property_id, start, end))
            rows.extend(self._ga4_web_player_daily(
                access_token, property_id, end - timedelta(days=89), end,
            ))
        return rows

    def _youtube_dimension(self, token: str, start: date, end: date, dimension: str, prefix: str,
                           channel_selector: str = "channel==MINE", provider: str = "youtube",
                           source_reference: str = "youtube-analytics-api") -> list[dict[str, Any]]:
        data = self._get_json("https://youtubeanalytics.googleapis.com/v2/reports?" + urlencode({
            "ids": channel_selector, "startDate": start.isoformat(), "endDate": end.isoformat(),
            "metrics": "views", "dimensions": dimension, "sort": "-views", "maxResults": 50,
        }), token)
        return [{"provider": provider, "metric_name": f"{prefix}_{self._slug(item[0])}", "metric_value": item[1],
                 "period_start": start.isoformat(), "period_end": end.isoformat(), "traffic_scope": "all",
                 "source_reference": source_reference} for item in data.get("rows") or []]

    def _youtube_demographics(
        self, token: str, start: date, end: date, channel_selector: str,
        provider: str, source_reference: str,
    ) -> list[dict[str, Any]]:
        try:
            data = self._get_json("https://youtubeanalytics.googleapis.com/v2/reports?" + urlencode({
                "ids": channel_selector, "startDate": start.isoformat(), "endDate": end.isoformat(),
                "metrics": "viewerPercentage", "dimensions": "ageGroup,gender",
                "sort": "-viewerPercentage", "maxResults": 50,
            }), token)
        except AnalyticsConnectorError:
            return []  # Privacy thresholds and channel eligibility can make this report unavailable.
        return [{
            "provider": provider, "metric_name": "viewer_percentage", "metric_value": item[2],
            "period_start": start.isoformat(), "period_end": end.isoformat(), "traffic_scope": "all",
            "source_reference": source_reference, "age_group": item[0], "gender": item[1],
            "source_class": "video_platform_consumption",
        } for item in data.get("rows") or [] if len(item) >= 3]

    def _youtube_traffic_sources(
        self, token: str, start: date, end: date, channel_selector: str,
        provider: str, source_reference: str,
    ) -> list[dict[str, Any]]:
        try:
            data = self._get_json("https://youtubeanalytics.googleapis.com/v2/reports?" + urlencode({
                "ids": channel_selector, "startDate": start.isoformat(), "endDate": end.isoformat(),
                "metrics": "views", "dimensions": "insightTrafficSourceType",
                "sort": "-views", "maxResults": 50,
            }), token)
        except AnalyticsConnectorError:
            return []
        return [{
            "provider": provider, "metric_name": "traffic_source_views", "metric_value": item[1],
            "period_start": start.isoformat(), "period_end": end.isoformat(), "traffic_scope": "all",
            "source_reference": source_reference, "traffic_source": item[0],
            "source_class": "video_platform_consumption",
        } for item in data.get("rows") or [] if len(item) >= 2]

    def _youtube_video_performance(
        self, token: str, start: date, end: date, channel_selector: str,
        provider: str, source_reference: str, *, lifetime: bool = False,
    ) -> list[dict[str, Any]]:
        try:
            data = self._get_json("https://youtubeanalytics.googleapis.com/v2/reports?" + urlencode({
                "ids": channel_selector, "startDate": start.isoformat(), "endDate": end.isoformat(),
                "metrics": "views,estimatedMinutesWatched,averageViewDuration", "dimensions": "video",
                "sort": "-views", "maxResults": 200,
            }), token)
        except AnalyticsConnectorError:
            return []
        analytics_rows = [item for item in data.get("rows") or [] if len(item) >= 4 and str(item[0] or "").strip()]
        video_ids = [str(item[0]).strip() for item in analytics_rows]
        titles: dict[str, str] = {}
        for offset in range(0, len(video_ids), 50):
            try:
                videos = self._get_json(
                    "https://www.googleapis.com/youtube/v3/videos?" + urlencode({
                        "part": "snippet", "id": ",".join(video_ids[offset:offset + 50]), "maxResults": 50,
                    }), token,
                )
            except AnalyticsConnectorError:
                break
            for video in videos.get("items") or []:
                video_id = str(video.get("id") or "")
                titles[video_id] = str((video.get("snippet") or {}).get("title") or "")
        observations = []
        for item in analytics_rows:
            video_id = str(item[0] or "").strip()
            prefix = "video_lifetime" if lifetime else "video"
            for metric, value in (
                (f"{prefix}_views", item[1]),
                (f"{prefix}_watch_time_hours", float(item[2]) / 60),
                (f"{prefix}_average_view_duration_seconds", item[3]),
            ):
                observations.append({
                    "provider": provider, "metric_name": metric, "metric_value": value,
                    "period_start": start.isoformat(), "period_end": end.isoformat(),
                    "traffic_scope": "all", "source_reference": source_reference,
                    "platform_content_id": video_id, "source_class": "video_platform_consumption",
                    "platform_content_title": titles.get(video_id, ""),
                })
        return observations

    def _ga4_web_player_daily(
        self, token: str, property_id: str, start: date, end: date,
    ) -> list[dict[str, Any]]:
        """Return bounded daily event counts used for 7/28/90-day comparisons."""
        event_filter = {
            "filter": {"fieldName": "eventName", "inListFilter": {"values": list(WEB_PLAYER_EVENTS)}}
        }
        data = self._ga4_report(
            token, property_id, start, end, ["date", "eventName"], ["eventCount"],
            dimension_filter=event_filter,
        )
        api_rows = list(data.get("rows") or [])
        # Some GA4 properties return the aggregate event report but silently omit
        # rows when date and eventName are combined. Retry each event with only the
        # date dimension so one partial GA response cannot suppress every trend.
        if not api_rows:
            for event_name in WEB_PLAYER_EVENTS:
                fallback = self._ga4_report(
                    token, property_id, start, end, ["date"], ["eventCount"],
                    dimension_filter={"filter": {
                        "fieldName": "eventName",
                        "stringFilter": {
                            "matchType": "EXACT", "value": event_name,
                            "caseSensitive": True,
                        },
                    }},
                )
                for row in fallback.get("rows") or []:
                    copied = dict(row)
                    dimensions = list(copied.get("dimensionValues") or [])
                    dimensions.append({"value": event_name})
                    copied["dimensionValues"] = dimensions
                    api_rows.append(copied)
        observations = []
        for row in api_rows:
            dimensions = row.get("dimensionValues") or []
            if len(dimensions) < 2:
                continue
            raw_date = str((dimensions[0] or {}).get("value") or "")
            event_name = str((dimensions[1] or {}).get("value") or "")
            metric_name = WEB_PLAYER_EVENTS.get(event_name)
            if not metric_name or not re.fullmatch(r"\d{8}", raw_date):
                continue
            observed = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}"
            observations.append({
                "provider": "website", "metric_name": metric_name,
                "metric_value": self._ga4_metric_value(row, 0),
                "period_start": observed, "period_end": observed,
                "traffic_scope": "all", "source_reference": "ga4-data-api:web-player-daily",
                "source_class": "website",
            })
        return observations

    def _ga4_report(self, token: str, property_id: str, start: date, end: date,
                    dimensions: list[str], metrics: list[str],
                    dimension_filter: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "dateRanges": [{"startDate": start.isoformat(), "endDate": end.isoformat()}],
            "dimensions": [{"name": item} for item in dimensions],
            "metrics": [{"name": item} for item in metrics], "limit": "10000",
        }
        if dimension_filter:
            payload["dimensionFilter"] = dimension_filter
        body = json.dumps(payload).encode()
        return self._request_json(f"https://analyticsdata.googleapis.com/v1beta/properties/{property_id}:runReport",
                                  token, data=body)

    @staticmethod
    def _ga4_metric_value(row: dict[str, Any], index: int) -> float:
        values = row.get("metricValues") or []
        try:
            return float((values[index] or {}).get("value") or 0)
        except (IndexError, TypeError, ValueError):
            return 0.0

    def _ga4_web_player_events(
        self, token: str, property_id: str, start: date, end: date,
    ) -> list[dict[str, Any]]:
        event_filter = {
            "filter": {"fieldName": "eventName", "inListFilter": {"values": list(WEB_PLAYER_EVENTS)}}
        }
        data = self._ga4_report(
            token, property_id, start, end, ["eventName"], ["eventCount", "totalUsers"],
            dimension_filter=event_filter,
        )
        observations = []
        for row in data.get("rows") or []:
            event_name = str(((row.get("dimensionValues") or [{}])[0]).get("value") or "")
            metric_name = WEB_PLAYER_EVENTS.get(event_name)
            if not metric_name:
                continue
            common = {
                "provider": "website", "period_start": start.isoformat(),
                "period_end": end.isoformat(), "traffic_scope": "all",
                "source_reference": "ga4-data-api:web-player", "source_class": "website",
            }
            observations.append({
                **common, "metric_name": metric_name,
                "metric_value": self._ga4_metric_value(row, 0),
            })
            if event_name == "audio_play":
                observations.append({
                    **common, "metric_name": "web_player_unique_users",
                    "metric_value": self._ga4_metric_value(row, 1),
                })
        content = self._ga4_report(
            token, property_id, start, end, ["eventName", "pagePath"], ["eventCount"],
            dimension_filter=event_filter,
        )
        for row in content.get("rows") or []:
            dimensions = row.get("dimensionValues") or []
            if len(dimensions) < 2:
                continue
            event_name = str((dimensions[0] or {}).get("value") or "")
            page_path = str((dimensions[1] or {}).get("value") or "")[:160]
            metric_name = WEB_PLAYER_EVENTS.get(event_name)
            if not metric_name or not page_path:
                continue
            observations.append({
                "provider": "website", "metric_name": metric_name,
                "metric_value": self._ga4_metric_value(row, 0),
                "period_start": start.isoformat(), "period_end": end.isoformat(),
                "traffic_scope": "all", "source_reference": "ga4-data-api:web-player",
                "source_class": "website", "platform_content_id": page_path,
                "platform_content_title": page_path,
            })
        return observations

    def _ga4_web_player_referrals(
        self, token: str, property_id: str, start: date, end: date,
    ) -> list[dict[str, Any]]:
        data = self._ga4_report(
            token, property_id, start, end, ["sessionSourceMedium"], ["activeUsers"],
            dimension_filter={"filter": {"fieldName": "eventName", "stringFilter": {"value": "audio_play"}}},
        )
        observations = []
        for row in data.get("rows") or []:
            source = str(((row.get("dimensionValues") or [{}])[0]).get("value") or "direct")
            observations.append({
                "provider": "website", "metric_name": "web_player_referral_users",
                "metric_value": self._ga4_metric_value(row, 0),
                "period_start": start.isoformat(), "period_end": end.isoformat(),
                "traffic_scope": "all", "source_reference": "ga4-data-api:web-player",
                "source_class": "website", "traffic_source": self._slug(source),
            })
        return observations

    def _ga4_dimensions(self, token: str, property_id: str, start: date, end: date,
                        dimension: str, prefix: str) -> list[dict[str, Any]]:
        data = self._ga4_report(token, property_id, start, end, [dimension], ["activeUsers"])
        rows = []
        for item in data.get("rows") or []:
            label = ((item.get("dimensionValues") or [{}])[0].get("value") or "other")
            value = ((item.get("metricValues") or [{}])[0].get("value") or 0)
            rows.append({"provider": "website", "metric_name": f"{prefix}_{self._slug(label)}", "metric_value": value,
                         "period_start": start.isoformat(), "period_end": end.isoformat(), "traffic_scope": "all",
                         "source_reference": "ga4-data-api"})
        return rows

    @staticmethod
    def _slug(value: Any) -> str:
        return re.sub(r"[^a-z0-9]+", "_", str(value).casefold()).strip("_")[:64] or "other"

    def _refresh_access_token(self, refresh_token: str) -> str:
        # Only an explicit invalid_grant from Google is treated as revoked. Network
        # errors, timeouts, 5xx and configuration errors are retryable sync failures.
        payload = self._post_form("https://oauth2.googleapis.com/token", {
            "client_id": self._config()["client_id"], "client_secret": self._config()["client_secret"],
            "refresh_token": refresh_token, "grant_type": "refresh_token",
        })
        token = str(payload.get("access_token") or "")
        if not token:
            raise AnalyticsConnectorError("Google token endpoint returned no access token.")
        return token

    def _record_failure(self, connection_id: int, code: str, *, revoked: bool) -> None:
        now = _now()
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                "SELECT consecutive_failures FROM analytics_oauth_connections WHERE provider='google' AND id=?",
                (connection_id,),
            ).fetchone()
            failures = int(row[0] if row else 0) + 1
            delay = min(24 * 60, 5 * (2 ** min(failures - 1, 8)))
            conn.execute(
                """UPDATE analytics_oauth_connections SET status=?, last_sync_at=?, last_error_code=?,
                   last_error_at=?, next_retry_at=?, consecutive_failures=?, updated_at=? WHERE provider='google' AND id=?""",
                ("revoked" if revoked else "error", _iso(now), code, _iso(now),
                 None if revoked else _iso(now + timedelta(minutes=delay)), failures, _iso(now), connection_id),
            )
            conn.commit()

    @staticmethod
    def _audit(conn: Any, event_type: str, actor: str, reason: str, after: dict[str, Any]) -> None:
        provider = str(after.get("provider") or "google")
        conn.execute(
            """INSERT INTO audit_events
               (entity_type, entity_id, event_type, actor, source, reason, correlation_id, after_json)
               VALUES ('analytics_connector', ?, ?, ?, 'podcast_analytics_connectors', ?, ?, ?)""",
            (provider, event_type, actor, reason, secrets.token_hex(16), json.dumps(after, sort_keys=True)),
        )

    @staticmethod
    def _post_form(url: str, values: dict[str, str], *, expect_json: bool = True) -> dict[str, Any]:
        request = Request(url, data=urlencode(values).encode(), headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urlopen(request, timeout=20) as response:  # noqa: S310 - fixed Google endpoints
                body = response.read(256_000)
        except HTTPError as exc:
            error_code = ""
            try:
                payload = json.loads(exc.read(16_000).decode("utf-8", errors="replace") or "{}")
                if isinstance(payload, dict):
                    error_code = str(payload.get("error") or "").strip().lower()
            except (ValueError, OSError, AttributeError):
                error_code = ""
            if error_code == "invalid_grant":
                raise AnalyticsConnectorError(
                    "Google authorization was revoked or expired; reconnect the account."
                ) from exc
            raise AnalyticsConnectorError(
                f"The Google authorization service failed with HTTP {getattr(exc, 'code', 'unknown')}."
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AnalyticsConnectorError("The Google authorization service could not be reached.") from exc
        return json.loads(body) if expect_json and body else {}

    @staticmethod
    def _get_json(url: str, token: str) -> dict[str, Any]:
        return PodcastAnalyticsConnectors._request_json(url, token)

    @staticmethod
    def _get_openpodcast_json(url: str, token: str) -> dict[str, Any]:
        request = Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        try:
            with urlopen(request, timeout=25) as response:  # noqa: S310 - fixed OpenPodcast API base
                body = response.read(10_000_001)
                if len(body) > 10_000_000:
                    raise AnalyticsConnectorError("OpenPodcast returned an analytics response that is too large.")
                payload = json.loads(body)
        except HTTPError as exc:
            if exc.code in {401, 403}:
                raise AnalyticsConnectorError("OpenPodcast rejected the configured analytics credential.") from exc
            raise AnalyticsConnectorError("OpenPodcast analytics could not be synchronized.") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise AnalyticsConnectorError("OpenPodcast analytics could not be synchronized.") from exc
        # OpenPodcast reports server-side query failures as HTTP 200 with a null data list.
        if isinstance(payload, dict) and (
            payload.get("data") is None
            or (isinstance(payload.get("meta"), dict) and payload["meta"].get("result") == "error")
        ):
            raise OpenPodcastQueryError("OpenPodcast could not run this analytics query for the podcast.")
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise AnalyticsConnectorError("OpenPodcast returned an unexpected analytics response.")
        return payload

    @staticmethod
    def _request_json(url: str, token: str, *, data: bytes | None = None) -> dict[str, Any]:
        request = Request(url, data=data, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=25) as response:  # noqa: S310 - fixed Google API endpoints
                return json.loads(response.read(1_000_000))
        except HTTPError as exc:
            if exc.code == 401:
                raise AnalyticsConnectorError("Google authorization was revoked or expired; reconnect the account.") from exc
            raise AnalyticsConnectorError("A configured Google analytics source could not be synchronized.") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise AnalyticsConnectorError("A configured Google analytics source could not be synchronized.") from exc
