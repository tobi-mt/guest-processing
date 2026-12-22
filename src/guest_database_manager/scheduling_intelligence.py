"""Shared, confidence-aware scheduling intelligence for social clips.

The model deliberately stays conservative while evidence is thin:
- published audience-hour priors are used until a platform/weekday/hour has at
  least three independent measured posts;
- averaged post scores are shrunk toward the 0.2 baseline, so one viral post
  cannot dominate the schedule;
- a platform-wide fallback is used when weekday cells are still sparse;
- every recommendation returns its source, sample size, and confidence.
"""

from __future__ import annotations

import math
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

AUDIENCE_TZ_ENV = "MIRROR_TALK_AUDIENCE_TZ"
DEFAULT_AUDIENCE_TZ = "Europe/Berlin"
BASELINE_SOCIAL_SCORE = 0.2
MIN_SLOT_SAMPLES = 3
PRIOR_SAMPLES = 5.0
MIN_SLOT_LIFT = 0.03

# Local audience hours, highest weight first, used until real metrics exist.
BEST_TIME_PRIORS = {
    "instagram": [(11, 1.0), (12, 0.9), (19, 1.05), (20, 1.1), (21, 0.95)],
    "tiktok": [(11, 0.95), (12, 0.9), (18, 1.0), (19, 1.1), (20, 1.05), (21, 0.95)],
    "youtube": [(15, 1.0), (16, 1.05), (17, 1.0), (18, 0.9)],
    "facebook": [(9, 1.0), (10, 1.05), (11, 0.95), (19, 0.9)],
    "threads": [(9, 1.0), (10, 1.0), (12, 1.05), (13, 1.0), (15, 0.95)],
    "bluesky": [(9, 1.0), (10, 1.05), (11, 0.95), (13, 0.9)],
    "linkedin": [(8, 1.0), (9, 1.1), (10, 1.0)],
    "x": [(9, 1.0), (12, 1.05), (17, 0.95)],
    "pinterest": [(20, 1.05), (21, 1.0), (22, 0.9)],
}

# Deliberately small, explicit map for the markets that can be identified from
# connected analytics. Unknown countries are ignored rather than guessed.
COUNTRY_TIMEZONES = {
    "us": "America/New_York", "ca": "America/Toronto", "gb": "Europe/London",
    "au": "Australia/Sydney", "de": "Europe/Berlin", "fr": "Europe/Paris",
    "es": "Europe/Madrid", "it": "Europe/Rome", "nl": "Europe/Amsterdam",
    "ie": "Europe/Dublin", "br": "America/Sao_Paulo", "mx": "America/Mexico_City",
    "in": "Asia/Kolkata", "ng": "Africa/Lagos", "za": "Africa/Johannesburg",
    "jp": "Asia/Tokyo", "kr": "Asia/Seoul", "sg": "Asia/Singapore",
    "ph": "Asia/Manila", "id": "Asia/Jakarta", "pk": "Asia/Karachi",
    "nz": "Pacific/Auckland", "se": "Europe/Stockholm", "no": "Europe/Oslo",
    "dk": "Europe/Copenhagen", "fi": "Europe/Helsinki", "ch": "Europe/Zurich",
    "at": "Europe/Vienna", "be": "Europe/Brussels", "pt": "Europe/Lisbon",
    "pl": "Europe/Warsaw", "ar": "America/Argentina/Buenos_Aires",
    "cl": "America/Santiago", "co": "America/Bogota", "pe": "America/Lima",
    "ae": "Asia/Dubai", "sa": "Asia/Riyadh", "il": "Asia/Jerusalem",
    "tr": "Europe/Istanbul", "ru": "Europe/Moscow", "ua": "Europe/Kyiv",
    "cz": "Europe/Prague", "hu": "Europe/Budapest", "ro": "Europe/Bucharest",
    "gr": "Europe/Athens",
}
COUNTRY_ALIASES = {
    "united_states": "us", "united_states_of_america": "us", "usa": "us",
    "united_kingdom": "gb", "uk": "gb", "great_britain": "gb",
    "south_africa": "za", "new_zealand": "nz", "south_korea": "kr",
    "republic_of_korea": "kr", "czechia": "cz", "czech_republic": "cz",
    "united_arab_emirates": "ae", "saudi_arabia": "sa", "argentina": "ar",
    "australia": "au", "austria": "at", "belgium": "be", "brazil": "br",
    "canada": "ca", "chile": "cl", "colombia": "co", "denmark": "dk",
    "finland": "fi", "france": "fr", "germany": "de", "greece": "gr",
    "hungary": "hu", "india": "in", "indonesia": "id", "ireland": "ie",
    "israel": "il", "italy": "it", "japan": "jp", "mexico": "mx",
    "netherlands": "nl", "nigeria": "ng", "norway": "no", "pakistan": "pk",
    "peru": "pe", "philippines": "ph", "poland": "pl", "portugal": "pt",
    "romania": "ro", "russia": "ru", "singapore": "sg", "spain": "es",
    "sweden": "se", "switzerland": "ch", "turkey": "tr", "ukraine": "ua",
}

AMPLIFICATION_CLICKS_PER_SCORE = 3.0


def _country_code_from_metric(metric_name: str) -> str:
    suffix = str(metric_name or "").strip().casefold()
    for prefix in (
        "country_audience_share_pct_", "country_listeners_", "country_engaged_listeners_",
        "country_plays_", "country_listening_seconds_",
    ):
        if suffix.startswith(prefix):
            suffix = suffix[len(prefix):]
            break
    normalized = suffix.replace("-", "_").replace(" ", "_")
    if normalized in COUNTRY_TIMEZONES:
        return normalized
    if normalized in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[normalized]
    return ""


def audience_profile(conn: Any = None) -> dict[str, Any]:
    """Resolve the audience timezone from explicit config or measured geography."""
    configured = os.environ.get(AUDIENCE_TZ_ENV, "").strip()
    if configured:
        try:
            return {
                "timezone": configured,
                "source": "environment",
                "confidence": "configured",
                "country": "",
                "country_code": "",
                "value": None,
                "period_end": "",
                "note": f"Configured explicitly with {AUDIENCE_TZ_ENV}.",
            }
        except Exception:
            pass
    if conn is not None:
        for metric_family, label in (
            ("country_audience_share_pct_%", "audience share"),
            ("country_listeners_%", "listeners"),
            ("country_plays_%", "plays"),
        ):
            try:
                rows = conn.execute(
                    """WITH latest AS (
                           SELECT metric_name, metric_value, period_end,
                                  ROW_NUMBER() OVER (
                                    PARTITION BY metric_name ORDER BY period_end DESC, id DESC
                                  ) AS rn
                           FROM current_growth_metric_observations
                           WHERE metric_name LIKE ? AND metric_value > 0
                       )
                       SELECT metric_name, metric_value, period_end FROM latest WHERE rn = 1""",
                    (metric_family,),
                ).fetchall()
            except Exception:
                rows = []
            totals: dict[str, float] = {}
            examples: dict[str, tuple[str, float, str]] = {}
            for row in rows:
                metric_name = str(row[0] or "")
                code = _country_code_from_metric(metric_name)
                if not code:
                    continue
                try:
                    value = float(row[1] or 0)
                except (TypeError, ValueError):
                    continue
                if value <= 0:
                    continue
                totals[code] = totals.get(code, 0.0) + value
                if code not in examples or value > examples[code][1]:
                    examples[code] = (metric_name, value, str(row[2] or ""))
            if not totals:
                continue
            top_code = max(totals, key=lambda code: totals[code])
            timezone_name = COUNTRY_TIMEZONES[top_code]
            metric_name, value, period_end = examples[top_code]
            confidence = "high" if value >= 40 or metric_family.startswith("country_audience_share") else "medium"
            return {
                "timezone": timezone_name,
                "source": "audience_evidence",
                "confidence": confidence,
                "country": top_code.upper(),
                "country_code": top_code.upper(),
                "value": round(value, 2),
                "period_end": period_end,
                "metric": metric_name,
                "note": (
                    f"Selected {timezone_name} from the latest measured {label} geography "
                    f"({top_code.upper()}, {value:g})."
                ),
            }
    fallback = DEFAULT_AUDIENCE_TZ
    return {
        "timezone": fallback,
        "source": "default",
        "confidence": "fallback",
        "country": "",
        "country_code": "",
        "value": None,
        "period_end": "",
        "note": f"No audience geography evidence or env override; using {fallback}.",
    }


def audience_timezone(conn: Any = None) -> ZoneInfo:
    profile = audience_profile(conn)
    try:
        return ZoneInfo(profile["timezone"])
    except Exception:  # pragma: no cover - invalid configuration falls back
        return ZoneInfo(DEFAULT_AUDIENCE_TZ)


def release_window(release_day: date) -> list[date]:
    """Release day through the following Monday, inclusive."""
    ahead = (7 - release_day.weekday()) % 7 or 7
    return [release_day + timedelta(days=offset) for offset in range(ahead + 1)]


def to_utc(day: date, hour: int, *, offset_minutes: int = 0, tz: Optional[ZoneInfo] = None) -> datetime:
    """Convert a local audience hour to an aware UTC datetime."""
    local = datetime(
        day.year, day.month, day.day, hour % 24, offset_minutes % 60,
        tzinfo=tz or audience_timezone(),
    )
    return local.astimezone(timezone.utc)


def parse_observation_time(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def social_post_timing_observations(conn: Any, tz: ZoneInfo) -> list[dict[str, Any]]:
    """Independent timing observations from measured Social Studio posts."""
    try:
        rows = conn.execute(
            """SELECT id, platform, sent_at, metric_score
               FROM social_clip_posts
               WHERE status='posted' AND metrics_at IS NOT NULL
                 AND sent_at IS NOT NULL AND metric_score IS NOT NULL
               ORDER BY sent_at, id"""
        ).fetchall()
    except Exception:
        rows = []
    observations = []
    for row in rows:
        platform = str(row[1] or "").strip().casefold()
        posted_at = parse_observation_time(row[2])
        if not platform or not posted_at:
            continue
        try:
            score = float(row[3] or 0.0)
        except (TypeError, ValueError):
            continue
        local = posted_at.astimezone(tz)
        observations.append({
            "entity_type": "social_post",
            "entity_id": int(row[0]),
            "platform": platform,
            "posted_at": posted_at,
            "score": max(0.0, min(2.0, score)),
            "source": "social_clip_post",
            "weekday": int(local.weekday()),
            "hour": int(local.hour),
        })
    return observations


def amplification_timing_observations(conn: Any, tz: ZoneInfo) -> list[dict[str, Any]]:
    """Independent timing observations from sent amplification posts and tracked clicks.

    Campaigns with more than one sent post are skipped so clicks cannot be
    attributed to the wrong send time. Zero-click sent posts still count as
    evidence at the baseline score.
    """
    try:
        rows = conn.execute(
            """WITH single AS (
                   SELECT platform, campaign, MIN(id) AS id
                   FROM amplification_posts
                   WHERE status='sent' AND sent_at IS NOT NULL
                   GROUP BY platform, campaign HAVING COUNT(*) = 1
               ), clicks AS (
                   SELECT episode_id, platform, campaign,
                          SUM(CASE WHEN is_unique=1 AND is_bot=0 THEN 1 ELSE 0 END) AS unique_clicks
                   FROM amplification_clicks
                   GROUP BY episode_id, platform, campaign
               )
               SELECT a.id, a.platform, a.sent_at, a.episode_id, a.campaign,
                      COALESCE(cl.unique_clicks, 0) AS unique_clicks
               FROM single s
               JOIN amplification_posts a ON a.id = s.id
               LEFT JOIN clicks cl ON cl.episode_id = a.episode_id
                 AND cl.platform = a.platform AND cl.campaign = a.campaign
               WHERE a.sent_at IS NOT NULL
               ORDER BY a.sent_at, a.id"""
        ).fetchall()
    except Exception:
        rows = []
    observations = []
    for row in rows:
        platform = str(row[1] or "").strip().casefold()
        posted_at = parse_observation_time(row[2])
        if not platform or not posted_at:
            continue
        try:
            clicks = max(0, int(row[5] or 0))
        except (TypeError, ValueError):
            clicks = 0
        score = min(2.0, BASELINE_SOCIAL_SCORE + clicks / AMPLIFICATION_CLICKS_PER_SCORE)
        local = posted_at.astimezone(tz)
        observations.append({
            "entity_type": "amplification_post",
            "entity_id": int(row[0]),
            "platform": platform,
            "posted_at": posted_at,
            "score": round(score, 4),
            "source": "amplification_clicks",
            "clicks": clicks,
            "episode_id": int(row[3] or 0),
            "campaign": str(row[4] or ""),
            "weekday": int(local.weekday()),
            "hour": int(local.hour),
        })
    return observations


def timing_observations(conn: Any, tz: Optional[ZoneInfo] = None) -> list[dict[str, Any]]:
    tz = tz or audience_timezone(conn)
    return [
        *social_post_timing_observations(conn, tz),
        *amplification_timing_observations(conn, tz),
    ]


def rebuild_slot_model(conn: Any, *, tz: Optional[ZoneInfo] = None) -> dict[str, Any]:
    """Rebuild learned slots from every independent timing observation."""
    tz = tz or audience_timezone(conn)
    observations = timing_observations(conn, tz=tz)
    grouped: dict[tuple[str, int, int], list[float]] = {}
    for item in observations:
        key = (item["platform"], int(item["weekday"]), int(item["hour"]))
        grouped.setdefault(key, []).append(float(item["score"]))
    conn.execute("DELETE FROM social_time_slots")
    for (platform, weekday, hour), values in grouped.items():
        learned = round(min(2.0, max(0.0, sum(values) / len(values))), 4)
        conn.execute(
            """INSERT INTO social_time_slots
               (platform, weekday, hour, prior, learned, samples, updated_at)
               VALUES (?, ?, ?, 1.0, ?, ?, CURRENT_TIMESTAMP)""",
            (platform, weekday, hour, learned, len(values)),
        )
    conn.commit()
    return {
        "observations": len(observations),
        "social_posts": sum(1 for item in observations if item["source"] == "social_clip_post"),
        "amplification_posts": sum(1 for item in observations if item["source"] == "amplification_clicks"),
        "slot_cells": len(grouped),
        "timezone": str(tz),
    }


def _confidence(samples: int) -> str:
    if samples >= 12:
        return "high"
    if samples >= 6:
        return "medium"
    return "low"


def _rank_slot(hour: int, learned: float, samples: int) -> dict[str, Any]:
    lift = max(0.0, float(learned) - BASELINE_SOCIAL_SCORE)
    reliability = samples / (samples + PRIOR_SAMPLES)
    smoothed = BASELINE_SOCIAL_SCORE + lift * reliability
    # Small deterministic exploration bonus rewards evidence without letting
    # a tiny sample outrank a well-established slot.
    exploration = 0.03 * math.sqrt(math.log(samples + 2) / (samples + 1))
    return {
        "hour": int(hour) % 24,
        "learned_score": round(float(learned), 4),
        "smoothed_score": round(smoothed, 4),
        "rank_score": round(smoothed + exploration, 4),
        "samples": int(samples),
        "confidence": _confidence(int(samples)),
    }


def choose_best_slot(conn: Any, platform: str, day: date) -> dict[str, Any]:
    """Choose the best local audience hour with explicit evidence provenance."""
    platform = str(platform or "").strip().casefold()
    weekday = int(day.weekday())
    weekday_rows = conn.execute(
        """SELECT hour, learned, samples FROM social_time_slots
           WHERE platform=? AND weekday=? AND samples >= ?""",
        (platform, weekday, MIN_SLOT_SAMPLES),
    ).fetchall()
    candidates = []
    for row in weekday_rows:
        try:
            hour = int(row[0])
            learned = float(row[1])
            samples = int(row[2] or 0)
        except (TypeError, ValueError):
            continue
        if learned - BASELINE_SOCIAL_SCORE < MIN_SLOT_LIFT:
            continue
        candidates.append(_rank_slot(hour, learned, samples))
    if candidates:
        best = max(candidates, key=lambda item: (item["rank_score"], -item["hour"]))
        result = dict(best)
        result.update({
            "platform": platform,
            "weekday": weekday,
            "source": "weekday_learned",
            "reason": (
                f"Learning from {best['samples']} measured {platform} post"
                f"{'s' if best['samples'] != 1 else ''} on this weekday; "
                f"smoothed score {best['smoothed_score']:.3f}."
            ),
        })
        return result

    pooled_rows = conn.execute(
        """SELECT hour, SUM(samples) AS total_samples,
                  SUM(learned * samples) / SUM(samples) AS learned
           FROM social_time_slots
           WHERE platform=? AND samples > 0
           GROUP BY hour HAVING SUM(samples) >= ?""",
        (platform, MIN_SLOT_SAMPLES),
    ).fetchall()
    pooled_candidates = []
    for row in pooled_rows:
        try:
            hour = int(row[0])
            samples = int(row[1] or 0)
            learned = float(row[2] or 0)
        except (TypeError, ValueError):
            continue
        if learned - BASELINE_SOCIAL_SCORE < MIN_SLOT_LIFT:
            continue
        pooled_candidates.append(_rank_slot(hour, learned, samples))
    if pooled_candidates:
        best = max(pooled_candidates, key=lambda item: (item["rank_score"], -item["hour"]))
        result = dict(best)
        result.update({
            "platform": platform,
            "weekday": weekday,
            "source": "platform_learned",
            "reason": (
                f"Pooled {platform} evidence across weekdays ({best['samples']} measured posts); "
                "weekday-specific evidence is still thin."
            ),
        })
        return result

    priors = BEST_TIME_PRIORS.get(platform) or [(19, 1.0)]
    hour, weight = max(priors, key=lambda item: (float(item[1]), -int(item[0])))
    return {
        "hour": int(hour) % 24,
        "weekday": weekday,
        "platform": platform,
        "source": "prior",
        "learned_score": None,
        "smoothed_score": None,
        "rank_score": float(weight),
        "samples": 0,
        "confidence": "prior",
        "prior_weight": float(weight),
        "reason": (
            f"Audience prior for {platform}; fewer than {MIN_SLOT_SAMPLES} independent "
            "measured posts exist for this slot yet."
        ),
    }


def local_time_label(hour: int) -> str:
    return f"{int(hour) % 24:02d}:00"


def timing_insights(
    conn: Any,
    *,
    platforms: Optional[Iterable[str]] = None,
    day: Optional[date] = None,
) -> dict[str, Any]:
    """Return a transparent snapshot of the learned and prior slot model."""
    profile = audience_profile(conn)
    tz = audience_timezone(conn)
    target = day or datetime.now(tz).date()
    selected = [str(item).strip().casefold() for item in (platforms or []) if str(item).strip()]
    if not selected:
        selected = list(BEST_TIME_PRIORS)
    try:
        model_rows = int(conn.execute("SELECT COUNT(*) FROM social_time_slots").fetchone()[0])
        measured_slots = int(conn.execute(
            "SELECT COUNT(*) FROM social_time_slots WHERE samples >= ?", (MIN_SLOT_SAMPLES,)
        ).fetchone()[0])
    except Exception:
        model_rows = measured_slots = 0
    result_platforms = []
    for platform in selected:
        choice = choose_best_slot(conn, platform, target)
        week = []
        for offset in range(7):
            moment = target + timedelta(days=offset)
            picked = choose_best_slot(conn, platform, moment)
            week.append({
                "date": moment.isoformat(),
                "weekday": int(moment.weekday()),
                "hour": picked["hour"],
                "local_time": local_time_label(picked["hour"]),
                "source": picked["source"],
                "confidence": picked["confidence"],
                "samples": picked["samples"],
            })
        result_platforms.append({
            **choice,
            "local_time": local_time_label(choice["hour"]),
            "date": target.isoformat(),
            "week_ahead": week,
        })
    return {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "timezone": str(tz),
        "audience_profile": profile,
        "date": target.isoformat(),
        "baseline_score": BASELINE_SOCIAL_SCORE,
        "min_independent_samples": MIN_SLOT_SAMPLES,
        "model_rows": model_rows,
        "learned_slots": measured_slots,
        "evidence_note": (
            "Learned slots require at least three independent measured posts with a lift "
            "above the baseline; prior hours are used everywhere else."
        ),
        "platforms": result_platforms,
    }
