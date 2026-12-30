"""Source-backed growth intelligence for Mirror Talk."""

from __future__ import annotations

import hashlib
import csv
import json
import math
import re
from calendar import monthrange
from datetime import date, datetime, timezone
from io import StringIO
from pathlib import Path
from typing import Any, Iterable

from guest_database_manager.db_connection import connect_database
from guest_database_manager.episode_planner import EDITORIAL_PILLARS, build_editorial_fit


CANONICAL_METRICS = {
    "organic_reach": "count",
    "paid_reach": "count",
    "consumption_depth_pct": "percent",
    "conversion_rate_pct": "percent",
    "return_rate_pct": "percent",
    "downloads_7d": "count",
    "youtube_ctr_pct": "percent",
    "youtube_retention_30s_pct": "percent",
    "average_view_duration_seconds": "seconds",
    "spotify_home_impressions": "count",
    "spotify_search_impressions": "count",
    "guest_shares": "count",
    "guest_newsletter_inclusions": "count",
    "email_subscribers_gained": "count",
    "site_to_podcast_conversion_pct": "percent",
    "newsletter_emails_sent": "count",
    "newsletter_delivered": "count",
    "newsletter_open_rate_pct": "percent",
    "newsletter_click_rate_pct": "percent",
    "newsletter_click_to_open_rate_pct": "percent",
    "newsletter_bounce_rate_pct": "percent",
    "newsletter_complaint_rate_pct": "percent",
    "newsletter_unsubscribed_30d": "count",
    "downloads": "count",
    "plays": "count",
    "streams": "count",
    "unique_listeners": "count",
    "new_listeners": "count",
    "returning_listeners": "count",
    "unique_viewers": "count",
    "listeners": "count",
    "followers": "count",
    "followers_gained": "count",
    "followers_lost": "count",
    "engaged_listeners": "count",
    "subscribers": "count",
    "watch_time_hours": "count",
    "lifetime_plays": "count",
    "lifetime_watch_time_hours": "count",
    "average_view_percentage": "percent",
    "viewer_percentage": "percent",
    "app_share_pct": "percent",
    "traffic_source_views": "count",
    "video_views": "count",
    "video_lifetime_views": "count",
    "video_watch_time_hours": "count",
    "video_lifetime_watch_time_hours": "count",
    "video_average_view_duration_seconds": "seconds",
    "video_lifetime_average_view_duration_seconds": "seconds",
    "plays_downloads": "count",
    "web_player_play_starts": "count",
    "web_player_unique_users": "count",
    "web_player_pauses": "count",
    "web_player_progress_25": "count",
    "web_player_progress_50": "count",
    "web_player_progress_75": "count",
    "web_player_completions": "count",
    "web_player_referral_users": "count",
    "device_mobile": "count",
    "device_desktop": "count",
    "device_tablet": "count",
    "device_tv": "count",
    "device_smart_speaker": "count",
    "device_other": "count",
    "rating_average": "rating",
    "rating_count": "count",
}
# Rows stored under the former "apple_native_consumption_depth_pct" group hold Apple's raw
# ratio (1.76 = 176%); a new group keeps correctly scaled percentages from mixing with them.
APPLE_AVERAGE_CONSUMPTION_GROUP = "apple_native_average_consumption_pct"
MFS_COMPONENTS = ("organic_reach", "consumption_depth_pct", "conversion_rate_pct", "return_rate_pct")

CSV_FIELD_ALIASES = {
    "episode_id": ("episode_id", "episode id", "episode database id"),
    "episode_title": ("episode_title", "episode title", "title", "content title"),
    "guest_name": ("guest_name", "guest name", "guest", "speaker"),
    "provider": ("provider", "platform", "source platform", "channel"),
    "metric_name": ("metric_name", "metric name", "metric", "measure"),
    "metric_value": ("metric_value", "metric value", "value", "result"),
    "traffic_scope": ("traffic_scope", "traffic scope", "scope", "traffic type"),
    "period_start": ("period_start", "period start", "start date", "start", "from", "date"),
    "period_end": ("period_end", "period end", "end date", "end", "to", "date"),
    "source_reference": ("source_reference", "source reference", "source file", "reference"),
    "source_class": ("source_class", "source class", "evidence class"),
    "overlap_group": ("overlap_group", "overlap group", "deduplication group"),
    "country_code": ("country_code", "country code", "country/region code"),
    "city": ("city", "city name"),
    "device_type": ("device_type", "device type", "device"),
    "app_name": ("app_name", "app name", "application", "listening app", "user agent app"),
    "age_group": ("age_group", "age group"),
    "gender": ("gender",),
    "traffic_source": ("traffic_source", "traffic source", "discovery source"),
    "platform_content_id": ("platform_content_id", "platform content id", "video id", "provider episode id"),
    "platform_content_title": ("platform_content_title", "platform content title", "video title"),
}

EXPORTED_METRIC_ALIASES = {
    "plays": ("plays", "play starts"),
    "downloads": ("downloads", "downloaded"),
    "streams": ("streams",),
    "unique_listeners": ("audience", "unique audience", "unique listeners"),
    "listeners": ("listeners",),
    "followers": ("followers",),
    "consumption_depth_pct": ("average consumption", "average consumption percentage", "avg consumption"),
}


class GrowthIntelligenceError(ValueError):
    """Raised when growth evidence is unsafe or ambiguous."""


def _text(value: Any) -> str:
    return str(value or "").strip()


def _iso_date(value: Any, field: str) -> str:
    text = _text(value)
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        for date_format in ("%m/%d/%Y", "%Y/%m/%d", "%Y%m%d", "%b %d, %Y", "%B %d, %Y"):
            try:
                return datetime.strptime(text, date_format).date().isoformat()
            except ValueError:
                continue
    raise GrowthIntelligenceError(
        f"{field} must be an ISO date, US date (MM/DD/YYYY), or named-month date."
    )


def _metric_value(metric: str, value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise GrowthIntelligenceError("metric_value must be numeric.") from exc
    if not math.isfinite(number) or number < 0:
        raise GrowthIntelligenceError("metric_value must be a finite non-negative number.")
    if metric == "consumption_depth_pct":
        # Apple measures consumption per device, so replays legitimately exceed 100%.
        if number > 10_000:
            raise GrowthIntelligenceError("Consumption percentage is implausibly large.")
    elif CANONICAL_METRICS.get(metric) == "percent" and number > 100:
        raise GrowthIntelligenceError("Percentage metrics cannot exceed 100.")
    if CANONICAL_METRICS.get(metric) == "rating" and number > 5:
        raise GrowthIntelligenceError("Rating averages cannot exceed 5.")
    return number


class GrowthIntelligence:
    """Persist immutable observations and derive recalculable summaries."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)

    @staticmethod
    def _header_key(value: Any) -> str:
        return re.sub(r"[^a-z0-9]+", " ", _text(value).casefold()).strip()

    @staticmethod
    def _identity_key(value: Any) -> str:
        return re.sub(r"[^a-z0-9]+", " ", _text(value).casefold()).strip()

    @classmethod
    def _metric_slug(cls, value: Any) -> str:
        return re.sub(r"[^a-z0-9]+", "_", _text(value).casefold()).strip("_")[:64]

    @classmethod
    def _provider_export_candidates(
        cls, headers: list[str], raw_rows: list[dict[str, Any]], provider: str
    ) -> list[tuple[int, dict[str, Any]]] | None:
        """Recognize provider-owned exports without asking users to reinterpret their columns."""
        header_set = set(headers)
        provider_key = _text(provider).casefold()
        candidates: list[tuple[int, dict[str, Any]]] = []
        snapshot_headers = {"Snapshot Date", "Followers", "Listeners"}
        if provider_key in {"spotify", "apple_podcasts"} and snapshot_headers.issubset(header_set):
            for row_number, raw in enumerate(raw_rows, 2):
                for metric, column in (("followers", "Followers"), ("listeners", "Listeners")):
                    value = _text(raw.get(column))
                    if value:
                        candidates.append((row_number, {
                            "metric_name": metric,
                            "metric_value": value,
                            "period_start": raw.get("Snapshot Date"),
                            "period_end": raw.get("Snapshot Date"),
                            "source_class": "provider_native",
                            "overlap_group": f"{provider_key}_{metric}_snapshot",
                        }))
            return candidates
        if provider_key == "spotify" and {
            "Date", "Plays & downloads", "Plays (on Spotify)",
            "Downloads (everywhere else)", "Audience",
        }.issubset(header_set):
            metric_columns = {
                "plays": "Plays (on Spotify)",
                "downloads": "Downloads (everywhere else)",
                "unique_listeners": "Audience",
            }
            for row_number, raw in enumerate(raw_rows, 2):
                for metric, column in metric_columns.items():
                    if _text(raw.get(column)):
                        source_class = {
                            "downloads": "host_rss_delivery",
                            "plays": "provider_native",
                            "unique_listeners": "host_cross_platform_aggregate",
                        }[metric]
                        overlap_group = {
                            "downloads": "open_rss_downloads",
                            "plays": "spotify_native_plays",
                            "unique_listeners": "spotify_host_audience",
                        }[metric]
                        candidates.append((row_number, {
                            "metric_name": metric,
                            "metric_value": raw.get(column),
                            "period_start": raw.get("Date"),
                            "period_end": raw.get("Date"),
                            "source_class": source_class,
                            "overlap_group": overlap_group,
                        }))
            return candidates
        if provider_key == "spotify" and {
            "Episode name", "Publish date", "Plays & downloads",
            "Analytics Period Start", "Analytics Period End",
        }.issubset(header_set):
            for row_number, raw in enumerate(raw_rows, 2):
                value = _text(raw.get("Plays & downloads"))
                title = _text(raw.get("Episode name"))
                if value in {"", "-"} or not title:
                    continue
                candidates.append((row_number, {
                    "episode_title": title,
                    "episode_publish_date": _text(raw.get("Publish date")),
                    "platform_content_id": f"title:{cls._identity_key(title)}",
                    "platform_content_title": title,
                    "metric_name": "plays_downloads",
                    "metric_value": value,
                    "period_start": raw.get("Analytics Period Start"),
                    "period_end": raw.get("Analytics Period End"),
                    "source_class": "host_cross_platform_aggregate",
                    "overlap_group": "spotify_episode_combined_activity",
                }))
            return candidates
        if provider_key == "spotify" and {
            "Date", "Total", "Returning", "New",
        }.issubset(header_set):
            metric_columns = {
                "unique_listeners": "Total",
                "returning_listeners": "Returning",
                "new_listeners": "New",
            }
            for row_number, raw in enumerate(raw_rows, 2):
                for metric, column in metric_columns.items():
                    if _text(raw.get(column)):
                        candidates.append((row_number, {
                            "metric_name": metric,
                            "metric_value": raw.get(column),
                            "period_start": raw.get("Date"),
                            "period_end": raw.get("Date"),
                            "source_class": "provider_native",
                            "overlap_group": f"spotify_native_{metric}",
                        }))
            return candidates
        spotify_window = {"Analytics Period Start", "Analytics Period End"}
        if provider_key == "spotify" and {"Gender", "Percentage", *spotify_window}.issubset(header_set):
            for row_number, raw in enumerate(raw_rows, 2):
                if _text(raw.get("Gender")) and _text(raw.get("Percentage")):
                    candidates.append((row_number, {
                        "metric_name": "viewer_percentage",
                        "metric_value": raw.get("Percentage"),
                        "period_start": raw.get("Analytics Period Start"),
                        "period_end": raw.get("Analytics Period End"),
                        "gender": raw.get("Gender"),
                        "source_class": "provider_native",
                        "overlap_group": "spotify_audience_gender",
                    }))
            return candidates
        if provider_key == "spotify" and {
            "Age", "Total percentage", *spotify_window,
        }.issubset(header_set):
            for row_number, raw in enumerate(raw_rows, 2):
                if _text(raw.get("Age")) and _text(raw.get("Total percentage")):
                    candidates.append((row_number, {
                        "metric_name": "viewer_percentage",
                        "metric_value": raw.get("Total percentage"),
                        "period_start": raw.get("Analytics Period Start"),
                        "period_end": raw.get("Analytics Period End"),
                        "age_group": raw.get("Age"),
                        "source_class": "provider_native",
                        "overlap_group": "spotify_audience_age",
                    }))
            return candidates
        if provider_key == "spotify" and {"Geo", "Percentage", *spotify_window}.issubset(header_set):
            for row_number, raw in enumerate(raw_rows, 2):
                slug = cls._metric_slug(raw.get("Geo"))
                if slug and _text(raw.get("Percentage")):
                    candidates.append((row_number, {
                        "metric_name": f"country_audience_share_pct_{slug}",
                        "metric_value": raw.get("Percentage"),
                        "period_start": raw.get("Analytics Period Start"),
                        "period_end": raw.get("Analytics Period End"),
                        "source_class": "provider_native",
                        "overlap_group": "spotify_audience_geography",
                    }))
            return candidates
        if provider_key == "spotify" and {"App", "Percentage", *spotify_window}.issubset(header_set):
            for row_number, raw in enumerate(raw_rows, 2):
                if _text(raw.get("App")) and _text(raw.get("Percentage")):
                    candidates.append((row_number, {
                        "metric_name": "app_share_pct",
                        "metric_value": raw.get("Percentage"),
                        "period_start": raw.get("Analytics Period Start"),
                        "period_end": raw.get("Analytics Period End"),
                        "app_name": raw.get("App"),
                        "source_class": "host_rss_delivery",
                        "overlap_group": "spotify_host_app_share",
                    }))
            return candidates

        apple_base = {"Show ID", "Date"}
        apple_episode_export = {
            "Show Name", "Episode ID", "Episode Title", "Release Date",
            "Unique Listeners", "Unique Engaged Listeners", "Plays",
            "Average Consumption", "Analytics Period Start", "Analytics Period End",
        }
        if provider_key == "apple_podcasts" and apple_episode_export.issubset(header_set):
            metric_columns = {
                "plays": "Plays",
                "unique_listeners": "Unique Listeners",
                "engaged_listeners": "Unique Engaged Listeners",
                "consumption_depth_pct": "Average Consumption",
            }
            for row_number, raw in enumerate(raw_rows, 2):
                for metric, column in metric_columns.items():
                    value = _text(raw.get(column))
                    if value in {"", "-", "0", "0.0", "0%", "0.0%"}:
                        continue
                    overlap_group = f"apple_native_{metric}"
                    if metric == "consumption_depth_pct":
                        overlap_group = APPLE_AVERAGE_CONSUMPTION_GROUP
                        if value.endswith("%"):
                            value = value.removesuffix("%").strip()
                        else:
                            # Apple exports a ratio: 1.7616 is the 176% shown in Podcasts Connect.
                            try:
                                value = str(round(float(value) * 100, 4))
                            except ValueError:
                                pass
                    candidates.append((row_number, {
                        "episode_title": raw.get("Episode Title"),
                        "platform_content_id": raw.get("Episode ID"),
                        "platform_content_title": raw.get("Episode Title"),
                        "metric_name": metric,
                        "metric_value": value,
                        "period_start": raw.get("Analytics Period Start"),
                        "period_end": raw.get("Analytics Period End"),
                        "source_class": "provider_native",
                        "overlap_group": overlap_group,
                    }))
            return candidates
        if provider_key == "apple_podcasts" and apple_base.issubset(header_set):
            def month_bounds(raw_date: Any) -> tuple[str, str]:
                parsed = datetime.strptime(_text(raw_date), "%Y%m%d").date()
                return parsed.replace(day=1).isoformat(), parsed.replace(
                    day=monthrange(parsed.year, parsed.month)[1]
                ).isoformat()

            if {"Episode ID", "Episode Title", "Total Time Listened", "Plays",
                    "Unique Listeners", "Unique Engaged Listeners"}.issubset(header_set):
                metric_columns = {
                    "plays": "Plays",
                    "unique_listeners": "Unique Listeners",
                    "engaged_listeners": "Unique Engaged Listeners",
                }
                for row_number, raw in enumerate(raw_rows, 2):
                    start, end = month_bounds(raw.get("Date"))
                    for metric, column in metric_columns.items():
                        if _text(raw.get(column)):
                            candidates.append((row_number, {
                                "episode_title": raw.get("Episode Title"),
                                "_require_episode_link": True,
                                "metric_name": metric,
                                "metric_value": raw.get(column),
                                "period_start": start,
                                "period_end": end,
                                "source_class": "provider_native",
                                "overlap_group": f"apple_native_{metric}",
                            }))
                return candidates
            for dimension, code_column, name_column in (
                ("country", "Country/Region Code", "Country/Region"),
                ("city", "City Code", "City"),
            ):
                dimension_columns = {
                    "plays": "Plays",
                    "listening_seconds": "Total Time Listened",
                    "listeners": "Unique Listeners",
                    "engaged_listeners": "Unique Engaged Listeners",
                }
                if {code_column, name_column, *dimension_columns.values()}.issubset(header_set):
                    for row_number, raw in enumerate(raw_rows, 2):
                        start, end = month_bounds(raw.get("Date"))
                        slug = cls._metric_slug(f"{raw.get(name_column)} {raw.get(code_column)}")
                        for measure, column in dimension_columns.items():
                            if slug and _text(raw.get(column)):
                                candidates.append((row_number, {
                                    "metric_name": f"{dimension}_{measure}_{slug}",
                                    "metric_value": raw.get(column),
                                    "period_start": start,
                                    "period_end": end,
                                }))
                    return candidates
        if provider_key == "apple_podcasts" and {
            "Date", "Net Followers", "Gross Followers", "Gross Unfollowers"
        }.issubset(header_set):
            metric_columns = {"followers": "Net Followers"}
            for row_number, raw in enumerate(raw_rows, 2):
                parsed = datetime.strptime(_text(raw.get("Date")), "%Y%m%d").date()
                start = parsed.replace(day=1).isoformat()
                end = parsed.replace(day=monthrange(parsed.year, parsed.month)[1]).isoformat()
                for metric, column in metric_columns.items():
                    if _text(raw.get(column)):
                        candidates.append((row_number, {
                            "metric_name": metric,
                            "metric_value": raw.get(column),
                            "period_start": start,
                            "period_end": end,
                        }))
            return candidates
        return None

    @classmethod
    def _resolve_csv_mapping(cls, headers: list[str], supplied: Any) -> dict[str, str]:
        normalized_headers = {cls._header_key(header): header for header in headers if _text(header)}
        mapping: dict[str, str] = {}
        if isinstance(supplied, dict):
            for field, header in supplied.items():
                if field in CSV_FIELD_ALIASES and header in headers:
                    mapping[field] = header
        for field, aliases in CSV_FIELD_ALIASES.items():
            if field in mapping:
                continue
            for alias in aliases:
                matched = normalized_headers.get(cls._header_key(alias))
                if matched:
                    mapping[field] = matched
                    break
        return mapping

    @staticmethod
    def _episode_indexes(conn: Any) -> tuple[
        set[int],
        dict[tuple[str, str], list[int]],
        dict[str, list[int]],
        dict[str, list[int]],
    ]:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute(
            "SELECT id, guest_name, episode_title, published_title, release_date FROM episodes"
        ).fetchall()
        valid_ids = {int(row["id"]) for row in rows}
        by_title_guest: dict[tuple[str, str], list[int]] = {}
        by_title: dict[str, list[int]] = {}
        by_release_date: dict[str, list[int]] = {}
        for row in rows:
            guest_key = GrowthIntelligence._identity_key(row["guest_name"])
            titles = {
                GrowthIntelligence._identity_key(row["episode_title"]),
                GrowthIntelligence._identity_key(row["published_title"]),
            } - {""}
            for title_key in titles:
                by_title.setdefault(title_key, []).append(int(row["id"]))
                if guest_key:
                    by_title_guest.setdefault((title_key, guest_key), []).append(int(row["id"]))
            release_key = GrowthIntelligence._release_date_key(row["release_date"])
            if release_key:
                by_release_date.setdefault(release_key, []).append(int(row["id"]))
        return valid_ids, by_title_guest, by_title, by_release_date

    @staticmethod
    def _release_date_key(value: Any) -> str:
        text = _text(value)
        if not text:
            return ""
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y"):
            try:
                return datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                continue
        return ""

    @staticmethod
    def _normalize_observation(
        row: dict[str, Any],
        *,
        valid_episode_ids: set[int],
    ) -> tuple[dict[str, Any], tuple[Any, ...], str]:
        metric = _text(row.get("metric_name"))
        dimensional = bool(re.fullmatch(r"(?:device|country|city)_[a-z0-9_]{2,64}", metric))
        if metric not in CANONICAL_METRICS and not dimensional:
            raise GrowthIntelligenceError(f"Unsupported metric_name: {metric or 'missing'}.")
        episode_id = row.get("episode_id")
        try:
            episode_id = int(episode_id) if episode_id not in (None, "") else None
        except (TypeError, ValueError) as exc:
            raise GrowthIntelligenceError("episode_id must be a numeric database id.") from exc
        if episode_id is not None and episode_id not in valid_episode_ids:
            raise GrowthIntelligenceError("episode_id does not identify an existing episode.")
        provider = _text(row.get("provider")).lower()
        source_reference = _text(row.get("source_reference"))
        if not provider or not source_reference:
            raise GrowthIntelligenceError("provider and source_reference are required.")
        scope = _text(row.get("traffic_scope") or "all").lower()
        if scope not in {"organic", "paid", "all", "unknown"}:
            raise GrowthIntelligenceError("traffic_scope must be organic, paid, all, or unknown.")
        if metric == "organic_reach" and scope != "organic":
            raise GrowthIntelligenceError("organic_reach must use organic traffic_scope.")
        if metric == "paid_reach" and scope != "paid":
            raise GrowthIntelligenceError("paid_reach must use paid traffic_scope.")
        start = _iso_date(row.get("period_start"), "period_start")
        end = _iso_date(row.get("period_end"), "period_end")
        if end < start:
            raise GrowthIntelligenceError("period_end cannot be before period_start.")
        value = _metric_value(metric, row.get("metric_value"))
        source_class = _text(row.get("source_class")) or (
            "host_rss_delivery" if provider in {"podcast_host", "spotify_for_creators", "anchor"}
            else "video_platform_consumption" if provider.startswith("youtube")
            else "website" if provider in {"website", "google_analytics", "ga4"}
            else "provider_native"
        )
        overlap_group = _text(row.get("overlap_group"))[:120]
        dimensions = {
            "country_code": _text(row.get("country_code")).upper()[:3],
            "city": _text(row.get("city"))[:120],
            "device_type": GrowthIntelligence._metric_slug(row.get("device_type")),
            "app_name": _text(row.get("app_name"))[:120],
            "age_group": GrowthIntelligence._metric_slug(row.get("age_group")),
            "gender": GrowthIntelligence._metric_slug(row.get("gender")),
            "traffic_source": GrowthIntelligence._metric_slug(row.get("traffic_source")),
            "platform_content_id": _text(row.get("platform_content_id"))[:160],
            "platform_content_title": _text(row.get("platform_content_title"))[:300],
        }
        if dimensions["country_code"] and not re.fullmatch(r"[A-Z0-9]{2,3}", dimensions["country_code"]):
            raise GrowthIntelligenceError("country_code must be a two- or three-character code.")
        fingerprint_values: list[Any] = [episode_id, provider, metric, scope, start, end]
        if overlap_group:
            fingerprint_values.extend([source_class, overlap_group])
        identity_dimensions = {
            key: value for key, value in dimensions.items() if key != "platform_content_title"
        }
        if any(identity_dimensions.values()):
            fingerprint_values.append(identity_dimensions)
        fingerprint = json.dumps(fingerprint_values, separators=(",", ":"), sort_keys=True)
        observation_key = hashlib.sha256(fingerprint.encode()).hexdigest()
        key = _text(row.get("idempotency_key")) or hashlib.sha256(
            json.dumps([observation_key, value], separators=(",", ":")).encode()
        ).hexdigest()
        source_hash = hashlib.sha256(json.dumps(
            {"source_reference": source_reference, "observation": fingerprint_values, "value": value},
            separators=(",", ":"), sort_keys=True,
        ).encode()).hexdigest()
        normalized = {
            "episode_id": episode_id,
            "provider": provider,
            "metric_name": metric,
            "metric_value": value,
            "traffic_scope": scope,
            "period_start": start,
            "period_end": end,
            "source_reference": source_reference,
            "source_class": source_class,
            "overlap_group": overlap_group,
            **dimensions,
        }
        prepared = (
            episode_id, provider, metric, value, CANONICAL_METRICS.get(metric, "count"), scope, start, end,
            source_reference, source_hash, observation_key, key, source_class, overlap_group,
            dimensions["country_code"], dimensions["city"], dimensions["device_type"],
            dimensions["app_name"], dimensions["age_group"], dimensions["gender"],
            dimensions["traffic_source"], dimensions["platform_content_id"],
            dimensions["platform_content_title"],
        )
        return normalized, prepared, observation_key

    def preview_csv(
        self,
        csv_text: str,
        *,
        provider: str = "",
        source_reference: str = "",
        mapping: Any = None,
    ) -> dict[str, Any]:
        """Parse and validate an analytics CSV without mutating the database."""
        if not isinstance(csv_text, str) or not csv_text.strip():
            raise GrowthIntelligenceError("Choose a non-empty CSV file to preview.")
        if len(csv_text.encode("utf-8")) > 2_000_000:
            raise GrowthIntelligenceError("Analytics CSV files are limited to 2 MB.")
        try:
            reader = csv.DictReader(StringIO(csv_text.lstrip("\ufeff")))
            headers = [str(item or "").strip() for item in (reader.fieldnames or [])]
            raw_rows = list(reader)
        except csv.Error as exc:
            raise GrowthIntelligenceError("The analytics file is not valid CSV.") from exc
        if not headers:
            raise GrowthIntelligenceError("The analytics CSV needs a header row.")
        if not raw_rows or len(raw_rows) > 10_000:
            raise GrowthIntelligenceError("Provide between 1 and 10,000 analytics rows.")
        adapted_candidates = self._provider_export_candidates(headers, raw_rows, provider)
        resolved_mapping = self._resolve_csv_mapping(headers, mapping)
        aliases_by_metric = {
            metric: {self._header_key(metric), self._header_key(metric.replace("_", " "))}
            | {self._header_key(alias) for alias in EXPORTED_METRIC_ALIASES.get(metric, ())}
            for metric in CANONICAL_METRICS
        }
        wide_metric_headers = {
            metric: header
            for metric, aliases in aliases_by_metric.items()
            for header in headers
            if self._header_key(header) in aliases
        }
        long_format = "metric_name" in resolved_mapping and "metric_value" in resolved_mapping
        missing = [field for field in ("period_start", "period_end") if field not in resolved_mapping]
        if adapted_candidates is None and not long_format and not wide_metric_headers:
            missing.extend(("metric_name", "metric_value"))
        if adapted_candidates is None and missing:
            raise GrowthIntelligenceError(
                "Map the required CSV columns before previewing: " + ", ".join(missing) + "."
            )

        default_provider = _text(provider).lower()
        default_reference = _text(source_reference)
        preview_rows: list[dict[str, Any]] = []
        ready: list[dict[str, Any]] = []
        warnings: list[str] = []
        with connect_database(self.db_path) as conn:
            valid_ids, by_title_guest, by_title, by_release_date = self._episode_indexes(conn)
            existing = {
                str(row[0]): float(row[1])
                for row in conn.execute(
                    "SELECT observation_key, metric_value FROM current_growth_metric_observations"
                ).fetchall()
            }
            seen: dict[str, float] = {}

            def process_candidate(candidate: dict[str, Any], row_number: int) -> None:
                require_episode_link = bool(candidate.pop("_require_episode_link", False))
                candidate["provider"] = _text(candidate.get("provider")) or default_provider
                candidate["source_reference"] = _text(candidate.get("source_reference")) or default_reference
                metric = _text(candidate.get("metric_name"))
                if not _text(candidate.get("traffic_scope")):
                    candidate["traffic_scope"] = "organic" if metric == "organic_reach" else "paid" if metric == "paid_reach" else "all"

                row_warnings: list[str] = []
                if candidate.get("episode_id") in (None, ""):
                    title_key = self._identity_key(candidate.get("episode_title"))
                    guest_key = self._identity_key(candidate.get("guest_name"))
                    matches = by_title_guest.get((title_key, guest_key), []) if title_key and guest_key else []
                    if not matches and title_key:
                        matches = by_title.get(title_key, [])
                    unique_matches = sorted(set(matches))
                    if len(unique_matches) == 1:
                        candidate["episode_id"] = unique_matches[0]
                    elif len(unique_matches) > 1:
                        row_warnings.append("Episode title is ambiguous; this metric will remain unlinked.")
                    elif title_key and candidate.get("episode_publish_date"):
                        # Provider exports sometimes use a different title than the internal
                        # editorial title. A unique release-date match keeps per-episode
                        # reach measurable instead of leaving the row unlinked.
                        release_key = self._release_date_key(candidate.get("episode_publish_date"))
                        date_matches = sorted(set(by_release_date.get(release_key, [])))
                        if len(date_matches) == 1:
                            candidate["episode_id"] = date_matches[0]
                        elif title_key or guest_key:
                            row_warnings.append("No unique episode match; this metric will remain unlinked.")
                    elif title_key or guest_key:
                        row_warnings.append("No unique episode match; this metric will remain unlinked.")

                if require_episode_link and candidate.get("episode_id") in (None, ""):
                    preview_rows.append({
                        "row": row_number,
                        "status": "invalid",
                        "observation": candidate,
                        "warnings": row_warnings,
                        "errors": ["Apple episode analytics require a unique internal episode-title match."],
                    })
                    return

                try:
                    normalized, _prepared, observation_key = self._normalize_observation(
                        candidate, valid_episode_ids=valid_ids
                    )
                    current_value = existing.get(observation_key, seen.get(observation_key))
                    duplicate = current_value is not None and current_value == normalized["metric_value"]
                    revision = current_value is not None and current_value != normalized["metric_value"]
                    seen[observation_key] = normalized["metric_value"]
                    status = "duplicate" if duplicate else "revision" if revision else "ready"
                    if duplicate:
                        row_warnings.append("This observation already exists or is repeated in the file.")
                    elif revision:
                        row_warnings.append("This value revises an existing immutable observation.")
                    preview_rows.append({
                        "row": row_number,
                        "status": status,
                        "observation": normalized,
                        "warnings": row_warnings,
                        "errors": [],
                    })
                    if not duplicate:
                        ready.append(normalized)
                    warnings.extend(row_warnings)
                except GrowthIntelligenceError as exc:
                    preview_rows.append({
                        "row": row_number,
                        "status": "invalid",
                        "observation": candidate,
                        "warnings": row_warnings,
                        "errors": [str(exc)],
                    })

            if adapted_candidates is not None:
                for row_number, candidate in adapted_candidates:
                    process_candidate(candidate, row_number)
            else:
                for row_number, raw in enumerate(raw_rows, 2):
                    base_candidate = {
                        field: raw.get(header, "")
                        for field, header in resolved_mapping.items()
                        if field not in {"metric_name", "metric_value"}
                    }
                    if long_format:
                        process_candidate({
                            **base_candidate,
                            "metric_name": raw.get(resolved_mapping["metric_name"], ""),
                            "metric_value": raw.get(resolved_mapping["metric_value"], ""),
                        }, row_number)
                    else:
                        for metric, header in wide_metric_headers.items():
                            if _text(raw.get(header)):
                                process_candidate({
                                    **base_candidate,
                                    "metric_name": metric,
                                    "metric_value": raw.get(header, ""),
                                }, row_number)

        if len(preview_rows) > 25_000:
            raise GrowthIntelligenceError(
                "This CSV expands to more than 25,000 observations. Split it into smaller files before importing."
            )

        invalid_count = sum(item["status"] == "invalid" for item in preview_rows)
        duplicate_count = sum(item["status"] == "duplicate" for item in preview_rows)
        revision_count = sum(item["status"] == "revision" for item in preview_rows)
        linked_count = sum(item.get("observation", {}).get("episode_id") is not None for item in preview_rows if item["status"] != "invalid")
        metrics = sorted({item["metric_name"] for item in ready})
        missing_mfs = [metric for metric in MFS_COMPONENTS if metric not in metrics]
        summary = {
            "submitted": len(preview_rows),
            "ready": len(ready),
            "invalid": invalid_count,
            "duplicates": duplicate_count,
            "linked_to_episode": linked_count,
            "unlinked": max(len(preview_rows) - invalid_count - linked_count, 0),
        }
        if revision_count:
            summary["revisions"] = revision_count
        return {
            "headers": headers,
            "mapping": resolved_mapping,
            "format": "provider" if adapted_candidates is not None else "long" if long_format else "wide",
            "summary": summary,
            "quality": {
                "metrics_present": metrics,
                "missing_mfs_metrics": missing_mfs,
                "providers": sorted({item["provider"] for item in ready}),
                "period_start": min((item["period_start"] for item in ready), default=None),
                "period_end": max((item["period_end"] for item in ready), default=None),
                "warnings": sorted(set(warnings)),
            },
            "rows": preview_rows,
            "observations": ready,
        }

    def record_observations(self, rows: Iterable[dict[str, Any]], *, actor: str, correlation_id: str = "") -> dict[str, Any]:
        rows = list(rows)
        if not rows or len(rows) > 25_000:
            raise GrowthIntelligenceError("Provide between 1 and 25,000 observations.")
        with connect_database(self.db_path) as conn:
            valid_episode_ids = {int(row[0]) for row in conn.execute("SELECT id FROM episodes").fetchall()}
            inserted = 0
            revised = 0
            duplicates = 0
            for row in rows:
                normalized, values, observation_key = self._normalize_observation(
                    row, valid_episode_ids=valid_episode_ids
                )
                current = conn.execute(
                    """SELECT id, revision, metric_value FROM growth_metric_observations
                       WHERE observation_key=? ORDER BY revision DESC LIMIT 1""",
                    (observation_key,),
                ).fetchone()
                if current and float(current[2]) == float(normalized["metric_value"]):
                    duplicates += 1
                    continue
                revision = int(current[1]) + 1 if current else 1
                supersedes_id = int(current[0]) if current else None
                try:
                    conn.execute(
                        """INSERT INTO growth_metric_observations
                           (episode_id, provider, metric_name, metric_value, unit, traffic_scope,
                            period_start, period_end, source_reference, source_hash, observation_key,
                            idempotency_key, source_class, overlap_group, country_code, city,
                            device_type, app_name, age_group, gender, traffic_source,
                            platform_content_id,
                            platform_content_title,
                            revision, supersedes_id, actor, correlation_id)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (*values, revision, supersedes_id, actor, correlation_id),
                    )
                except __import__("sqlite3").IntegrityError as exc:
                    if "idempotency_key" not in str(exc):
                        raise
                    duplicates += 1
                    continue
                inserted += 1
                revised += int(current is not None)
            conn.commit()
        result = {"submitted": len(rows), "inserted": inserted, "duplicates": duplicates}
        if revised:
            result["revised"] = revised
        return result

    @staticmethod
    def _episode_mfs(rows: list[dict[str, Any]]) -> dict[str, Any]:
        latest_period_end = max((row["period_end"] for row in rows), default=None)
        latest_period_start = max(
            (row["period_start"] for row in rows if row["period_end"] == latest_period_end),
            default=None,
        )
        period_rows = [
            row for row in rows
            if row["period_end"] == latest_period_end and row["period_start"] == latest_period_start
        ]
        latest: dict[str, dict[str, Any]] = {}
        for row in period_rows:
            metric = row["metric_name"]
            if metric in MFS_COMPONENTS and metric not in latest:
                latest[metric] = row
        missing = [metric for metric in MFS_COMPONENTS if metric not in latest]
        if missing:
            return {"status": "incomplete", "score": None, "period_start": latest_period_start, "period_end": latest_period_end, "missing_metrics": missing, "components": {key: latest[key]["metric_value"] for key in latest}}
        # Reach is normalized to the current 5k organic-breakout operating target.
        normalized = [min(100.0, latest["organic_reach"]["metric_value"] / 50.0)]
        normalized.extend(float(latest[key]["metric_value"]) for key in MFS_COMPONENTS[1:])
        score = math.prod(max(value, 0.01) for value in normalized) ** (1 / 4)
        return {"status": "ready", "score": round(score, 1), "period_start": latest_period_start, "period_end": latest_period_end, "missing_metrics": [], "components": {key: latest[key]["metric_value"] for key in MFS_COMPONENTS}, "method": "Geometric mean; organic reach normalized to the 5,000-view breakout target."}

    def dashboard(self) -> dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute("SELECT * FROM current_growth_metric_observations ORDER BY period_end DESC, id DESC").fetchall()]
            episodes = [dict(row) for row in conn.execute("SELECT * FROM episodes ORDER BY release_date DESC, id DESC").fetchall()]
            experiments = [dict(row) for row in conn.execute("SELECT * FROM growth_experiments ORDER BY updated_at DESC, id DESC").fetchall()]
            import_history = [dict(row) for row in conn.execute(
                """SELECT COALESCE(NULLIF(correlation_id, ''), source_hash) AS batch_key,
                          MAX(source_reference) AS source_reference, MAX(provider) AS provider,
                          MAX(actor) AS actor, MAX(imported_at) AS imported_at,
                          COUNT(*) AS observation_count,
                          COUNT(DISTINCT episode_id) AS episode_count,
                          MIN(period_start) AS period_start, MAX(period_end) AS period_end
                   FROM current_growth_metric_observations
                   GROUP BY COALESCE(NULLIF(correlation_id, ''), source_hash)
                   ORDER BY MAX(imported_at) DESC LIMIT 12"""
            ).fetchall()]
        by_episode: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            if row["episode_id"] is not None:
                by_episode.setdefault(int(row["episode_id"]), []).append(row)
        episode_scores = []
        episode_map = {int(item["id"]): item for item in episodes}
        for episode_id, metrics in by_episode.items():
            episode = episode_map.get(episode_id, {})
            episode_scores.append({"episode_id": episode_id, "episode_title": episode.get("published_title") or episode.get("episode_title") or "Untitled episode", "mfs": self._episode_mfs(metrics)})
        released = [episode for episode in episodes if _text(episode.get("release_status")).lower() == "released"][:12]
        pillar_counts = {name: 0 for name in EDITORIAL_PILLARS}
        unclassified = 0
        for episode in released:
            pillar = build_editorial_fit(episode)["pillar"]
            if pillar in pillar_counts:
                pillar_counts[pillar] += 1
            else:
                unclassified += 1
        denominator = len(released) or 1
        guardrails = {
            "Heal": "Heal + Become: 5–7 of 12",
            "Become": "Heal + Become: 5–7 of 12",
            "Love": "Love + Purpose: 3–5 of 12",
            "Purpose": "Love + Purpose: 3–5 of 12",
            "Lead": "1–2 of 12; human story required",
        }
        editorial_mix = [
            {
                "pillar": name,
                "count": pillar_counts[name],
                "actual_share_pct": round(pillar_counts[name] * 100 / denominator, 1),
                "twelve_release_guardrail": guardrails[name],
            }
            for name in EDITORIAL_PILLARS
        ]
        # Growth KPIs have different reporting cadences. A daily Apple ratings
        # snapshot must never become the "latest period" for reach, discovery or
        # newsletter metrics. Resolve the newest period per metric family, and
        # exclude observational/public-listing rows from KPI recency entirely.
        kpi_rows = [
            row for row in rows
            if _text(row.get("source_class")).lower() != "public_listing"
            and not _text(row.get("metric_name")).startswith("rating_")
        ]
        latest_by_metric: dict[str, float] = {}
        latest_period_by_metric: dict[str, str] = {}
        for row in sorted(kpi_rows, key=lambda item: (str(item.get("period_end") or ""), int(item.get("id") or 0))):
            metric = _text(row.get("metric_name"))
            if not metric:
                continue
            latest_by_metric[metric] = float(row.get("metric_value") or 0.0)
            latest_period_by_metric[metric] = str(row.get("period_end") or "")

        def latest_metric(metric: str) -> float:
            return latest_by_metric.get(metric, 0.0)

        latest_period = max(latest_period_by_metric.values(), default=None)
        paid = latest_metric("paid_reach")
        organic = latest_metric("organic_reach")
        newsletter_metrics = {
            metric: latest_by_metric.get(metric)
            for metric in (
                "newsletter_emails_sent", "newsletter_delivered",
                "newsletter_open_rate_pct", "newsletter_click_rate_pct",
                "newsletter_click_to_open_rate_pct", "newsletter_bounce_rate_pct",
                "newsletter_complaint_rate_pct", "newsletter_unsubscribed_30d",
            )
        }
        business_freshness: dict[str, str] = {}
        today = datetime.now(timezone.utc).date()
        for family, metrics in (
            ("reach", ("organic_reach", "paid_reach")),
            ("discovery", ("downloads_7d", "spotify_home_impressions", "spotify_search_impressions")),
            ("distribution", ("guest_shares", "guest_newsletter_inclusions")),
            ("owned_audience", ("email_subscribers_gained", "site_to_podcast_conversion_pct", *newsletter_metrics)),
        ):
            family_periods = [latest_period_by_metric[metric] for metric in metrics if latest_period_by_metric.get(metric)]
            if not family_periods:
                business_freshness[family] = "no_data"
            else:
                newest = max(family_periods)
                try:
                    age_days = (today - datetime.fromisoformat(newest[:10]).date()).days
                except ValueError:
                    age_days = 999
                business_freshness[family] = "current" if age_days <= 14 else "stale"
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "freshness": "no_data" if not latest_period else "current" if (datetime.now(timezone.utc).date() - datetime.fromisoformat(latest_period).date()).days <= 14 else "stale",
            "latest_period_end": latest_period,
            "family_freshness": business_freshness,
            "quality": {"observation_count": len(rows), "episodes_with_evidence": len(by_episode), "mfs_ready": sum(item["mfs"]["status"] == "ready" for item in episode_scores), "unclassified_released_episodes": unclassified, "editorial_window_count": len(released)},
            "reach": {"organic": organic, "paid": paid, "paid_share_pct": round(paid * 100 / (paid + organic), 1) if paid + organic else None},
            "discovery": {"downloads_7d": latest_metric("downloads_7d"), "spotify_home_impressions": latest_metric("spotify_home_impressions"), "spotify_search_impressions": latest_metric("spotify_search_impressions")},
            "distribution": {"guest_shares": latest_metric("guest_shares"), "guest_newsletter_inclusions": latest_metric("guest_newsletter_inclusions")},
            "owned_audience": {
                "email_subscribers_gained": latest_metric("email_subscribers_gained"),
                "site_to_podcast_conversion_pct": latest_by_metric.get("site_to_podcast_conversion_pct"),
                "newsletter": newsletter_metrics,
            },
            "episode_scores": sorted(episode_scores, key=lambda item: (item["mfs"]["score"] is None, -(item["mfs"]["score"] or 0))),
            "editorial_mix": editorial_mix,
            "experiments": experiments,
            "import_history": import_history,
            "metric_definitions": CANONICAL_METRICS,
        }

    def create_experiment(self, payload: dict[str, Any], *, actor: str, correlation_id: str = "") -> dict[str, Any]:
        if payload.get("id") not in (None, ""):
            experiment_id = int(payload["id"])
            status = _text(payload.get("status") or "draft").lower()
            if status not in {"draft", "running", "paused", "completed", "cancelled"}:
                raise GrowthIntelligenceError("Experiment status is invalid.")
            decision = _text(payload.get("decision"))
            with connect_database(self.db_path) as conn:
                row = conn.execute("SELECT id FROM growth_experiments WHERE id = ?", (experiment_id,)).fetchone()
                if not row:
                    raise GrowthIntelligenceError("Experiment not found.")
                conn.execute(
                    """UPDATE growth_experiments
                       SET status = ?, decision = CASE WHEN ? != '' THEN ? ELSE decision END,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (status, decision, decision, experiment_id),
                )
                conn.commit()
                cursor = conn.execute("SELECT * FROM growth_experiments WHERE id = ?", (experiment_id,))
                columns = [description[0] for description in cursor.description]
                saved = cursor.fetchone()
            return dict(zip(columns, saved))
        required = {key: _text(payload.get(key)) for key in ("name", "hypothesis", "primary_metric", "control_label", "treatment_label")}
        if not all(required.values()):
            raise GrowthIntelligenceError("Experiment name, hypothesis, primary metric, control, and treatment are required.")
        if required["primary_metric"] not in CANONICAL_METRICS:
            raise GrowthIntelligenceError("Experiment primary_metric must be canonical.")
        starts_on = _iso_date(payload["starts_on"], "starts_on") if payload.get("starts_on") else None
        ends_on = _iso_date(payload["ends_on"], "ends_on") if payload.get("ends_on") else None
        if starts_on and ends_on and ends_on < starts_on:
            raise GrowthIntelligenceError("Experiment ends_on cannot be before starts_on.")
        if starts_on and ends_on:
            runway = (date.fromisoformat(ends_on) - date.fromisoformat(starts_on)).days
            if runway < 7:
                raise GrowthIntelligenceError("Controlled experiments need at least a 7-day window.")
        with connect_database(self.db_path) as conn:
            cursor = conn.execute("""INSERT INTO growth_experiments
                (name, hypothesis, primary_metric, control_label, treatment_label, status, starts_on, ends_on, actor, correlation_id)
                VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)""", (*required.values(), starts_on, ends_on, actor, correlation_id))
            experiment_id = int(cursor.lastrowid)
            conn.commit()
        return {"id": experiment_id, "status": "draft", **required, "starts_on": starts_on, "ends_on": ends_on}
