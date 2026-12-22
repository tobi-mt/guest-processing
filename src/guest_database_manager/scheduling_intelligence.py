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


def audience_timezone() -> ZoneInfo:
    name = os.environ.get(AUDIENCE_TZ_ENV, "").strip() or DEFAULT_AUDIENCE_TZ
    try:
        return ZoneInfo(name)
    except Exception:  # pragma: no cover - invalid configuration falls back
        return ZoneInfo(DEFAULT_AUDIENCE_TZ)


def release_window(release_day: date) -> list[date]:
    """Release day through the following Monday, inclusive."""
    ahead = (7 - release_day.weekday()) % 7 or 7
    return [release_day + timedelta(days=offset) for offset in range(ahead + 1)]


def to_utc(day: date, hour: int, *, offset_minutes: int = 0) -> datetime:
    """Convert a local audience hour to an aware UTC datetime."""
    local = datetime(
        day.year, day.month, day.day, hour % 24, offset_minutes % 60,
        tzinfo=audience_timezone(),
    )
    return local.astimezone(timezone.utc)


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
        (platform, max(6, MIN_SLOT_SAMPLES)),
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
    tz = audience_timezone()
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
