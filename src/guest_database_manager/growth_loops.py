"""Unified self-learning growth loops.

One observation feed, one decision log, explicit guardrails: loops learn from
measured outcomes, only change a setting when evidence is sufficient, record
why they changed it, and can be paused or reverted individually.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from guest_database_manager.db_connection import connect_database
from guest_database_manager.experiment_registry import ExperimentRegistry
from guest_database_manager.scheduling_intelligence import (
    amplification_timing_observations,
    parse_observation_time,
    recency_weight,
)

DEFAULT_LOOPS = (
    {
        "name": "social_timing",
        "title": "Social timing and format",
        "domain": "social",
        "min_samples": 3,
        "exploration_rate": 0.15,
    },
    {
        "name": "recommendations",
        "title": "Guest and episode recommendations",
        "domain": "recommendation",
        "min_samples": 20,
        "exploration_rate": 0.2,
    },
    {
        "name": "episode_planning",
        "title": "Episode planning and release windows",
        "domain": "planning",
        "min_samples": 10,
        "exploration_rate": 0.15,
    },
    {
        "name": "podcast_reach",
        "title": "Podcast reach and promotion",
        "domain": "reach",
        "min_samples": 10,
        "exploration_rate": 0.15,
    },
    {
        "name": "amplification",
        "title": "Content amplification drafts",
        "domain": "amplification",
        "min_samples": 10,
        "exploration_rate": 0.15,
    },
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class GrowthLoops:
    """Observe, learn, decide, verify — with guardrails and an audit trail."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    # ----------------------------------------------------------------- setup
    def ensure_defaults(self) -> None:
        with connect_database(self.db_path) as conn:
            for loop in DEFAULT_LOOPS:
                conn.execute(
                    """INSERT OR IGNORE INTO growth_loops
                       (name, title, domain, exploration_rate, min_samples)
                       VALUES (?, ?, ?, ?, ?)""",
                    (
                        loop["name"],
                        loop["title"],
                        loop["domain"],
                        float(loop["exploration_rate"]),
                        int(loop["min_samples"]),
                    ),
                )
            conn.commit()

    # ------------------------------------------------------------ observation
    def record_signal(
        self,
        *,
        domain: str,
        entity_type: str,
        metric: str,
        value: float,
        entity_id: Optional[int] = None,
        arm: str = "",
        source: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> bool:
        payload = dict(meta or {})
        dedupe_key = str(payload.get("dedupe_key") or "").strip()[:240]
        with connect_database(self.db_path) as conn:
            if dedupe_key and conn.execute(
                "SELECT 1 FROM growth_signals WHERE json_extract(meta_json, '$.dedupe_key') = ? LIMIT 1",
                (dedupe_key,),
            ).fetchone():
                return False
            if dedupe_key:
                payload["dedupe_key"] = dedupe_key
            conn.execute(
                """INSERT INTO growth_signals
                   (domain, entity_type, entity_id, metric, value, arm, source, meta_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(domain),
                    str(entity_type),
                    int(entity_id) if entity_id is not None else None,
                    str(metric),
                    max(0.0, float(value)),
                    str(arm)[:120],
                    str(source)[:80],
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            conn.commit()
        return True

    # ---------------------------------------------------------------- control
    def set_status(self, name: str, status: str, *, actor: str = "dashboard") -> Dict[str, Any]:
        if status not in {"active", "paused"}:
            raise ValueError("Status must be active or paused.")
        self.ensure_defaults()
        with connect_database(self.db_path) as conn:
            cursor = conn.execute(
                "UPDATE growth_loops SET status=?, updated_at=CURRENT_TIMESTAMP WHERE name=?",
                (status, name),
            )
            if not cursor.rowcount:
                raise ValueError("Growth loop not found.")
            conn.commit()
        self.log_decision(
            loop_name=name,
            subject="loop",
            action="paused" if status == "paused" else "resumed",
            after={"status": status},
            actor=actor,
        )
        return {"name": name, "status": status}

    def log_decision(
        self,
        *,
        loop_name: str,
        subject: str,
        action: str,
        before: Optional[Dict[str, Any]] = None,
        after: Optional[Dict[str, Any]] = None,
        evidence: Optional[Dict[str, Any]] = None,
        confidence: float = 0.0,
        actor: str = "growth_loop",
    ) -> int:
        with connect_database(self.db_path) as conn:
            cursor = conn.execute(
                """INSERT INTO growth_decisions
                   (loop_name, subject, action, before_json, after_json, evidence_json,
                    confidence, actor)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    loop_name,
                    subject[:200],
                    action[:80],
                    json.dumps(before or {}, ensure_ascii=False),
                    json.dumps(after or {}, ensure_ascii=False),
                    json.dumps(evidence or {}, ensure_ascii=False),
                    round(float(confidence), 4),
                    actor[:80],
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    # ------------------------------------------------------------------ cycle
    def run_if_due(self, *, every_hours: float = 6.0) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            row = conn.execute("SELECT MAX(last_run_at) FROM growth_loops").fetchone()
        last = row[0] if row else None
        if last:
            try:
                elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(str(last)).replace(tzinfo=timezone.utc)
                if elapsed < timedelta(hours=every_hours):
                    return {"status": "skipped", "reason": "recently_run"}
            except ValueError:
                pass
        return self.run_cycle()

    def run_cycle(self) -> Dict[str, Any]:
        self.ensure_defaults()
        started = _now()
        results = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            loops = [dict(row) for row in conn.execute("SELECT * FROM growth_loops ORDER BY name").fetchall()]
        for loop in loops:
            name = loop["name"]
            if loop["status"] == "paused":
                results.append({"loop": name, "status": "skipped", "reason": "paused"})
                continue
            try:
                runner = {
                    "social_timing": self._run_social_timing,
                    "recommendations": self._run_recommendations,
                    "episode_planning": self._run_planning,
                    "podcast_reach": self._run_reach,
                    "amplification": self._run_amplification,
                }.get(name, self._freshness_check)
                summary = runner(loop)
            except Exception as exc:  # noqa: BLE001 - one loop must not stop others
                with connect_database(self.db_path) as conn:
                    conn.execute(
                        """INSERT INTO growth_loop_runs (loop_name, status, error, started_at, finished_at)
                           VALUES (?, 'error', ?, ?, ?)""",
                        (name, str(exc)[:400], started, _now()),
                    )
                    conn.execute(
                        "UPDATE growth_loops SET last_run_at=?, last_error=? WHERE name=?",
                        (_now(), str(exc)[:400], name),
                    )
                    conn.commit()
                results.append({"loop": name, "status": "error", "error": str(exc)[:200]})
                continue
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO growth_loop_runs (loop_name, status, summary_json, started_at, finished_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (name, summary.get("status", "ok"), json.dumps(summary), started, _now()),
                )
                conn.execute(
                    "UPDATE growth_loops SET last_run_at=?, last_error='' WHERE name=?",
                    (_now(), name),
                )
                conn.commit()
            results.append({"loop": name, **summary})
        return {"status": "ok", "started_at": started, "results": results}

    def _freshness_check(self, loop: Dict[str, Any]) -> Dict[str, Any]:
        """Loops without their own policy engine report whether signals are fresh."""
        since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        with connect_database(self.db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM growth_signals WHERE domain=? AND created_at >= ?",
                (loop["domain"], since),
            ).fetchone()[0]
        if not count:
            return {
                "status": "skipped",
                "reason": "no_signals",
                "hint": "Waiting for measured outcomes in this domain.",
            }
        return {"status": "ok", "signals_30d": int(count)}

    def _run_social_timing(self, loop: Dict[str, Any]) -> Dict[str, Any]:
        """Refresh recency-weighted slots from observed post scores and log changes."""
        measured = "json_extract(meta_json, '$.measured') = 1"
        now = datetime.now(timezone.utc)
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""WITH latest AS (
                       SELECT arm, value, created_at,
                              ROW_NUMBER() OVER (
                                PARTITION BY entity_type,
                                  COALESCE(CAST(entity_id AS TEXT), 'row:' || id)
                                ORDER BY created_at DESC, id DESC
                              ) AS rn
                       FROM growth_signals
                       WHERE domain='social' AND metric='score' AND arm != ''
                         AND {measured}
                   )
                   SELECT arm, value, created_at FROM latest WHERE rn=1"""
            ).fetchall()
            amplification_rows = amplification_timing_observations(conn)
        arm_totals: Dict[str, list[float]] = {}
        for row in rows:
            arm = str(row["arm"] or "")
            if not arm:
                continue
            weight = recency_weight(parse_observation_time(row["created_at"]), now)
            entry = arm_totals.setdefault(arm, [0.0, 0.0, 0.0])
            entry[0] += 1.0
            entry[1] += float(row["value"] or 0.0) * weight
            entry[2] += weight
        for observation in amplification_rows:
            arm = f"{observation['platform']}|{observation['weekday']}|{observation['hour']}"
            weight = recency_weight(observation.get("posted_at"), now)
            entry = arm_totals.setdefault(arm, [0.0, 0.0, 0.0])
            entry[0] += 1.0
            entry[1] += float(observation["score"]) * weight
            entry[2] += weight
        min_samples = int(loop["min_samples"] or 3)
        updated = 0
        decisions = 0
        for arm, (count, weighted_total, weight_sum) in arm_totals.items():
            parts = arm.split("|")
            if len(parts) != 3:
                continue
            platform, weekday_text, hour_text = parts
            samples = int(count)
            if samples < min_samples or weight_sum <= 0:
                continue
            try:
                weekday = int(weekday_text)
                hour = int(hour_text)
            except ValueError:
                continue
            learned = round(min(2.0, max(0.0, weighted_total / weight_sum)), 4)
            effective = round(max(0.01, weight_sum), 4)
            with connect_database(self.db_path) as conn:
                previous = conn.execute(
                    "SELECT learned FROM social_time_slots WHERE platform=? AND weekday=? AND hour=?",
                    (platform, weekday, hour),
                ).fetchone()
                conn.execute(
                    """INSERT INTO social_time_slots
                       (platform, weekday, hour, prior, learned, samples, effective_samples, updated_at)
                       VALUES (?, ?, ?, 1.0, ?, ?, ?, CURRENT_TIMESTAMP)
                       ON CONFLICT(platform, weekday, hour) DO UPDATE SET
                         learned=excluded.learned,
                         samples=excluded.samples,
                         effective_samples=excluded.effective_samples,
                         updated_at=CURRENT_TIMESTAMP""",
                    (platform, weekday, hour, learned, int(samples), effective),
                )
                conn.commit()
            updated += 1
            before = float(previous[0]) if previous else None
            if before is None or abs(before - learned) >= 0.05:
                self.log_decision(
                    loop_name="social_timing",
                    subject=f"{platform} {weekday} {hour:02d}:00",
                    action="slot_score_updated",
                    before={"learned": before},
                    after={"learned": learned, "effective_samples": effective},
                    evidence={
                        "samples": int(samples),
                        "effective_samples": effective,
                        "mean_score": learned,
                        "recency_half_life_days": 60,
                    },
                    confidence=min(1.0, int(samples) / (min_samples * 3)),
                )
                decisions += 1
        style_summary: Dict[str, float] = {}
        arm_samples: Dict[str, Dict[str, int]] = {}
        preferred_arms: Dict[str, str] = {}
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    f"""WITH latest AS (
                           SELECT arm, json_extract(meta_json, '$.style') AS style, value,
                                  ROW_NUMBER() OVER (
                                    PARTITION BY COALESCE(CAST(entity_id AS TEXT), 'row:' || id)
                                    ORDER BY created_at DESC, id DESC
                                  ) AS rn
                           FROM growth_signals
                           WHERE domain='social' AND metric='score'
                             AND json_extract(meta_json, '$.style') IS NOT NULL
                             AND {measured}
                       )
                       SELECT arm, style, COUNT(*) AS n, AVG(value) AS score
                       FROM latest WHERE rn=1 GROUP BY arm, style HAVING n >= 3"""
                ).fetchall()
            except sqlite3.Error:
                rows = []
            by_style: Dict[tuple, list] = {}
            for row in rows:
                style = str(row["style"])
                by_style.setdefault((row["arm"], style), []).append(float(row["score"]))
            for row in rows:
                style = str(row["style"])
                style_summary[f"{row['arm']}:{style}"] = round(float(row["score"]), 3)
            if len(by_style) > 1:
                means: Dict[tuple, float] = {}
                for row in rows:
                    means[(row["arm"], str(row["style"]))] = float(row["score"])
                labels = {key[1] for key in means}
                if len(labels) > 1:
                    for arm_key in {key[0] for key in means}:
                        arm_means = {k[1]: v for k, v in means.items() if k[0] == arm_key}
                        if len(arm_means) > 1:
                            best = max(arm_means, key=arm_means.get)
                            worst = min(arm_means, key=arm_means.get)
                            if arm_means[best] >= arm_means[worst] * 1.2:
                                self.log_decision(
                                    loop_name="social_timing",
                                    subject=f"{arm_key} copy style",
                                    action="style_preference",
                                    after={"preferred": best, "scores": arm_means},
                                    evidence={"rule": "at least 20% higher mean score with 3+ samples each"},
                                    confidence=0.5,
                                )
                                decisions += 1
            try:
                experiment_rows = conn.execute(
                    f"""WITH latest AS (
                           SELECT json_extract(meta_json, '$.copy_arm') AS copy_arm,
                                  json_extract(meta_json, '$.art_arm') AS art_arm,
                                  json_extract(meta_json, '$.timing_arm') AS timing_arm,
                                  value,
                                  ROW_NUMBER() OVER (
                                    PARTITION BY COALESCE(CAST(entity_id AS TEXT), 'row:' || id)
                                    ORDER BY created_at DESC, id DESC
                                  ) AS rn
                           FROM growth_signals
                           WHERE domain='social' AND metric='score'
                             AND {measured}
                             AND created_at >= datetime('now', '-30 days')
                       )
                       SELECT copy_arm, art_arm, timing_arm, value
                       FROM latest WHERE rn=1"""
                ).fetchall()
            except sqlite3.Error:
                experiment_rows = []
            loop_settings_row = conn.execute(
                "SELECT settings_json FROM growth_loops WHERE name='social_timing'"
            ).fetchone()
            try:
                loop_settings = json.loads(str(loop_settings_row[0] or "{}")) if loop_settings_row else {}
            except ValueError:
                loop_settings = {}
            existing_preferred = dict(loop_settings.get("preferred_arms") or {})
            valid_arms = {
                "copy_arm": {"editorial", "curiosity"},
                "art_arm": {"framed", "immersive"},
                "timing_arm": {"evening", "morning"},
            }
            grouped: Dict[str, Dict[str, list[float]]] = {name: {} for name in valid_arms}
            for row in experiment_rows:
                for name, allowed in valid_arms.items():
                    value = str(row[name] or "")
                    if value in allowed:
                        grouped[name].setdefault(value, []).append(float(row["value"] or 0))
            arm_minimum = max(3, int(min_samples))
            for name, groups in grouped.items():
                arm_samples[name] = {arm: len(values) for arm, values in groups.items()}
                if len(groups) < 2:
                    continue
                means = {arm: sum(values) / len(values) for arm, values in groups.items()}
                if any(len(values) < arm_minimum for values in groups.values()):
                    continue
                best = max(means, key=means.get)
                worst = min(means, key=means.get)
                if means[best] < means[worst] * 1.15 or (means[best] - means[worst]) < 0.05:
                    continue
                if existing_preferred.get(name) == best:
                    continue
                before = existing_preferred.get(name, "")
                existing_preferred[name] = best
                preferred_arms[name] = best
                confidence = min(1.0, min(len(groups[best]), len(groups[worst])) / (arm_minimum * 3))
                self.log_decision(
                    loop_name="social_timing",
                    subject=f"{name} experiment",
                    action=(
                        "experiment_arm_preference_reverted"
                        if before else "experiment_arm_preference"
                    ),
                    before={"preferred": before},
                    after={"preferred": best, "means": {k: round(v, 4) for k, v in means.items()}},
                    evidence={
                        "rule": "at least 15% higher mean measured score and 0.05 absolute lift",
                        "samples": {k: len(v) for k, v in groups.items()},
                        "minimum_samples_per_arm": arm_minimum,
                    },
                    confidence=round(confidence, 4),
                )
                decisions += 1
            reverted: list[str] = []
            for name, groups in grouped.items():
                preferred = existing_preferred.get(name)
                if not preferred or preferred not in groups:
                    continue
                pref_values = groups[preferred]
                if len(pref_values) < arm_minimum:
                    continue
                pref_mean = sum(pref_values) / len(pref_values)
                for other, values in groups.items():
                    if other == preferred or len(values) < arm_minimum:
                        continue
                    other_mean = sum(values) / len(values)
                    if other_mean >= pref_mean * 1.15 and (other_mean - pref_mean) >= 0.05:
                        existing_preferred[name] = other
                        preferred_arms[name] = other
                        reverted.append(name)
                        self.log_decision(
                            loop_name="social_timing",
                            subject=f"{name} experiment",
                            action="experiment_arm_preference_reverted",
                            before={"preferred": preferred},
                            after={"preferred": other, "means": {k: round(sum(v) / len(v), 4) for k, v in groups.items()}},
                            evidence={
                                "rule": "guard: revert when another arm beats the preferred arm by 15% and 0.05 absolute lift",
                                "samples": {k: len(v) for k, v in groups.items()},
                                "minimum_samples_per_arm": arm_minimum,
                            },
                            confidence=round(min(1.0, min(len(pref_values), len(values)) / (arm_minimum * 3)), 4),
                        )
                        decisions += 1
                        break
            cta_experiment: Dict[str, Any] = {
                "signups": {}, "exposures": {}, "signup_rate_pct": {},
            }
            try:
                signup_rows = conn.execute(
                    """SELECT arm, COUNT(*) AS n FROM growth_signals
                       WHERE domain='social' AND metric='email_subscribers_gained'
                         AND arm IN ('listen_only', 'subscribe_alerts')
                         AND created_at >= datetime('now', '-30 days')
                       GROUP BY arm"""
                ).fetchall()
                funnel_signup_rows = conn.execute(
                    """SELECT json_extract(metadata_json, '$.cta_arm') AS arm,
                              COUNT(*) AS n
                       FROM funnel_events
                       WHERE event_type='email_signup'
                         AND json_extract(metadata_json, '$.cta_arm') IN ('listen_only', 'subscribe_alerts')
                         AND COALESCE(json_extract(metadata_json, '$.subscriber_new'), 1) = 1
                         AND created_at >= datetime('now', '-30 days')
                       GROUP BY json_extract(metadata_json, '$.cta_arm')"""
                ).fetchall()
                exposure_rows = conn.execute(
                    """SELECT cta_arm, COUNT(*) AS n FROM amplification_posts
                       WHERE status='sent' AND cta_arm IN ('listen_only', 'subscribe_alerts')
                         AND sent_at >= datetime('now', '-30 days')
                       GROUP BY cta_arm"""
                ).fetchall()
            except sqlite3.Error:
                signup_rows, funnel_signup_rows, exposure_rows = [], [], []
            signups = {str(row["arm"]): int(row["n"] or 0) for row in signup_rows}
            for row in funnel_signup_rows:
                arm = str(row["arm"] or "")
                if arm:
                    signups[arm] = max(signups.get(arm, 0), int(row["n"] or 0))
            exposures = {str(row["cta_arm"]): int(row["n"] or 0) for row in exposure_rows}
            if exposures:
                cta_experiment = {
                    "signups": signups,
                    "exposures": exposures,
                    "signup_rate_pct": {
                        arm: round(signups.get(arm, 0) * 100.0 / count, 2)
                        for arm, count in exposures.items() if count > 0
                    },
                }
            if (
                exposures.get("listen_only", 0) >= arm_minimum
                and exposures.get("subscribe_alerts", 0) >= arm_minimum
            ):
                rates = {
                    arm: signups.get(arm, 0) / float(exposures[arm])
                    for arm in ("listen_only", "subscribe_alerts")
                }
                best = max(rates, key=rates.get)
                worst = min(rates, key=rates.get)
                if (
                    rates[best] >= rates[worst] * 1.15
                    and (rates[best] - rates[worst]) >= 0.01
                    and existing_preferred.get("cta_arm") != best
                ):
                    before = existing_preferred.get("cta_arm", "")
                    existing_preferred["cta_arm"] = best
                    preferred_arms["cta_arm"] = best
                    confidence = min(
                        1.0,
                        min(exposures[best], exposures[worst]) / float(arm_minimum * 3),
                    )
                    self.log_decision(
                        loop_name="social_timing",
                        subject="cta_arm experiment",
                        action="experiment_arm_preference",
                        before={"preferred": before},
                        after={
                            "preferred": best,
                            "signup_rate_pct": cta_experiment["signup_rate_pct"],
                        },
                        evidence={
                            "rule": "at least 15% higher signup rate per sent post and 1 percentage point lift",
                            "signups": signups,
                            "exposures": exposures,
                            "minimum_exposures_per_arm": arm_minimum,
                        },
                        confidence=round(confidence, 4),
                    )
                    decisions += 1
            if preferred_arms or reverted:
                loop_settings["preferred_arms"] = existing_preferred
                conn.execute(
                    "UPDATE growth_loops SET settings_json=?, updated_at=CURRENT_TIMESTAMP WHERE name='social_timing'",
                    (json.dumps(loop_settings, ensure_ascii=False),),
                )
                conn.commit()
            preferred_arms = existing_preferred
        try:
            registry_summary = self._evaluate_social_experiment_registry()
            decisions += int(registry_summary.get("promotions") or 0)
        except Exception:
            registry_summary = {"status": "error"}
        return {
            "status": "ok",
            "slots_updated": updated,
            "decisions": decisions,
            "style_scores": style_summary,
            "experiment_samples": arm_samples,
            "cta_experiment": cta_experiment,
            "preferred_arms": preferred_arms,
            "reverted_preferences": reverted,
            "registry_evaluation": registry_summary,
        }

    def _evaluate_social_experiment_registry(self) -> Dict[str, Any]:
        """Evaluate per-platform D1/D7/D28 outcomes and promote clear D7/D28 winners."""
        from datetime import date
        registry = ExperimentRegistry(self.db_path)
        observations: Dict[str, list[Dict[str, Any]]] = {}
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT s.amplification_post_id AS post_id, s.platform, s.captured_date,
                          s.impressions, s.views, s.likes, s.comments, s.shares, s.saves,
                          p.sent_at, p.copy_arm, p.art_arm, p.timing_arm, p.cta_arm
                   FROM social_post_engagement s
                   JOIN amplification_posts p ON p.id = s.amplification_post_id
                   WHERE s.error_code = '' AND p.sent_at IS NOT NULL
                     AND s.captured_date >= date('now', '-45 day')"""
            ).fetchall()
        # One observation per post per maturity window (the latest snapshot in
        # that window), never one row per daily snapshot. This prevents pseudo-
        # replication when a post has several daily captures in D7/D28.
        best_by_post_window: Dict[tuple[Any, str], tuple[date, Dict[str, Any]]] = {}
        for row in rows:
            try:
                sent_day = date.fromisoformat(str(row["sent_at"])[:10])
                captured_day = date.fromisoformat(str(row["captured_date"])[:10])
            except ValueError:
                continue
            age = (captured_day - sent_day).days
            if age < 0 or age > 35:
                continue
            window = "d1" if age <= 2 else ("d7" if age <= 10 else "d28")
            key = (row["post_id"], window)
            current = best_by_post_window.get(key)
            if current is None or captured_day > current[0]:
                best_by_post_window[key] = (captured_day, dict(row))
        for (_post_id, window), (_captured_day, row) in best_by_post_window.items():
            metrics = {key: int(row[key]) for key in ("impressions", "views", "likes", "comments", "shares", "saves") if row[key] is not None}
            if not metrics:
                continue
            reach = max([metrics.get("impressions") or 0, metrics.get("views") or 0], default=0)
            engagement = (metrics.get("likes", 0) * 3 + metrics.get("comments", 0) * 4
                          + metrics.get("shares", 0) * 5 + metrics.get("saves", 0) * 4)
            score = min(2.0, 0.2 + (engagement / reach) * 20.0) if reach > 0 else min(2.0, 0.2 + engagement / 25.0)
            for lever in ("copy_arm", "art_arm", "timing_arm", "cta_arm"):
                arm = str(row[lever] or "").strip()
                if arm and arm != "immediate":
                    observations.setdefault(f"social:{lever}", []).append({
                        "platform": str(row["platform"] or ""), "arm": arm, "score": score,
                        "window": window, "unit_id": f"{row['platform']}:{row['post_id']}:{window}",
                    })
        promotions = 0
        results = []
        settings_updates: Dict[str, str] = {}
        with connect_database(self.db_path) as conn:
            settings_row = conn.execute("SELECT settings_json FROM growth_loops WHERE name='social_timing'").fetchone()
            try:
                settings = json.loads(str(settings_row[0] or "{}")) if settings_row else {}
            except ValueError:
                settings = {}
            preferred = dict(settings.get("preferred_arms") or {})
        for experiment_key, items in observations.items():
            platforms = sorted({item["platform"] for item in items})
            for platform in platforms:
                for window in ("d1", "d7", "d28"):
                    window_items = [item for item in items if item["platform"] == platform and item["window"] == window]
                    if len(window_items) < 2:
                        continue
                    result = registry.evaluate_window(
                        experiment_key, window=window, platform=platform, observations=window_items,
                    )
                    results.append({key: result.get(key) for key in (
                        "experiment_key", "platform", "window", "decision", "candidate_arm", "baseline_arm", "uplift_pct", "sample_size"
                    )})
                    lever = experiment_key.split(":", 1)[1]
                    if result.get("decision") == "promote" and window in {"d7", "d28"}:
                        if preferred.get(lever) != result.get("candidate_arm"):
                            before = preferred.get(lever, "")
                            preferred[lever] = result["candidate_arm"]
                            promotions += 1
                            settings_updates[lever] = result["candidate_arm"]
                            self.log_decision(
                                loop_name="social_timing", subject=f"{experiment_key} {platform} {window}",
                                action="registry_arm_promoted", before={"preferred": before},
                                after={"preferred": preferred[lever]},
                                evidence={"evaluation_id": result.get("id"), "uplift_pct": result.get("uplift_pct"),
                                          "sample_size": result.get("sample_size")},
                                confidence=min(1.0, float(result.get("sample_size") or 0) / 30.0),
                            )
        if settings_updates:
            settings["preferred_arms"] = preferred
            with connect_database(self.db_path) as conn:
                conn.execute(
                    "UPDATE growth_loops SET settings_json=?, updated_at=CURRENT_TIMESTAMP WHERE name='social_timing'",
                    (json.dumps(settings, ensure_ascii=False),),
                )
                conn.commit()
        return {"status": "ok", "evaluations": len(results), "promotions": promotions,
                "latest": results[-12:]}

    # ---------------------------------------------------------- domain runners
    def _record_domain_signals(self, loop: Dict[str, Any], items: list[Dict[str, Any]]) -> int:
        count = 0
        for item in items:
            try:
                inserted = self.record_signal(
                    domain=loop["domain"],
                    entity_type=item.get("entity_type", "summary"),
                    entity_id=item.get("entity_id"),
                    metric=item["metric"],
                    value=float(item["value"]),
                    arm=str(item.get("arm", "")),
                    source=str(item.get("source", "")),
                    meta=item.get("meta"),
                )
                if inserted:
                    count += 1
            except Exception:
                continue
        return count

    def _run_recommendations(self, loop: Dict[str, Any]) -> Dict[str, Any]:
        """Turn recorded recommendation outcomes into learning signals."""
        since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT outcome_type, COUNT(*) AS n, AVG(value) AS avg_value
                   FROM recommendation_outcomes WHERE created_at >= ?
                   GROUP BY outcome_type""",
                (since,),
            ).fetchall()
            policy = conn.execute(
                "SELECT version FROM recommendation_policies WHERE status='active' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        arm = str(policy["version"]) if policy else "no_policy"
        items = [
            {
                "entity_type": "outcome",
                "metric": f"outcome_{row['outcome_type']}",
                "value": float(row["n"]),
                "arm": arm,
                "source": "recommendation_outcomes",
            }
            for row in rows
        ]
        recorded = self._record_domain_signals(loop, items)
        return {
            "status": "ok" if recorded else "skipped",
            "reason": "" if recorded else "no_outcomes",
            "signals_recorded": recorded,
            "active_policy": arm if policy else "",
            "outcomes": {row["outcome_type"]: int(row["n"]) for row in rows},
        }

    def _run_planning(self, loop: Dict[str, Any]) -> Dict[str, Any]:
        """Episode planning learns from experiments and booked episodes."""
        since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        with connect_database(self.db_path) as conn:
            running = conn.execute(
                "SELECT COUNT(*) FROM growth_experiments WHERE status='running'"
            ).fetchone()[0]
            booked = conn.execute(
                "SELECT COUNT(*) FROM recommendation_outcomes WHERE outcome_type='booked' AND created_at >= ?",
                (since,),
            ).fetchone()[0]
        items = [
            {"entity_type": "experiment", "metric": "experiments_running", "value": float(running), "source": "growth_experiments"},
            {"entity_type": "episode", "metric": "episodes_booked_30d", "value": float(booked), "source": "recommendation_outcomes"},
        ]
        recorded = self._record_domain_signals(loop, items)
        return {"status": "ok", "signals_recorded": recorded, "experiments_running": int(running), "episodes_booked": int(booked)}

    def _run_reach(self, loop: Dict[str, Any]) -> Dict[str, Any]:
        """Podcast reach learns from connector observations, audiences and clicks."""
        since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        items: list[Dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            non_additive = {
                "unique_listeners", "new_listeners", "returning_listeners",
                "unique_viewers", "listeners", "followers", "subscribers",
                "rating_average", "rating_count", "consumption_depth_pct",
                "average_view_percentage", "average_view_duration_seconds",
            }
            try:
                # Learning consumes one canonical show-level fact per provider/metric:
                # latest current revision, no dimensions, no overlap copies and no
                # non-additive percentages/audience counters. Never sum a revision
                # history or overlapping reporting windows.
                ranked = conn.execute(
                    """WITH canonical AS (
                           SELECT provider, metric_name, metric_value, period_end, id,
                                  ROW_NUMBER() OVER (
                                    PARTITION BY provider, metric_name, overlap_group
                                    ORDER BY period_end DESC, id DESC
                                  ) AS grain_rank
                           FROM current_growth_metric_observations
                           WHERE episode_id IS NULL
                             AND COALESCE(country_code, '') = ''
                             AND COALESCE(city, '') = ''
                             AND COALESCE(device_type, '') = ''
                             AND COALESCE(app_name, '') = ''
                             AND COALESCE(age_group, '') = ''
                             AND COALESCE(gender, '') = ''
                             AND COALESCE(traffic_source, '') = ''
                             AND COALESCE(platform_content_id, '') = ''
                             AND COALESCE(period_end, period_start, imported_at) >= ?
                             AND metric_name NOT LIKE '%\\_pct' ESCAPE '\\'
                             AND metric_name NOT LIKE 'rating\\_%' ESCAPE '\\'
                             AND metric_name NOT IN ({placeholders})
                       ), latest AS (
                           SELECT *, ROW_NUMBER() OVER (
                               PARTITION BY provider, metric_name
                               ORDER BY period_end DESC, id DESC
                           ) AS rn
                           FROM canonical WHERE grain_rank = 1
                       )
                       SELECT provider, metric_name, metric_value, period_end
                       FROM latest WHERE rn = 1
                       ORDER BY provider, metric_name LIMIT 60""".format(
                        placeholders=", ".join("?" for _ in non_additive)
                    ),
                    (since, *sorted(non_additive)),
                ).fetchall()
                for row in ranked:
                    metric = f"{row['provider']}:{row['metric_name']}"
                    period_end = str(row["period_end"] or "")
                    value = float(row["metric_value"] or 0)
                    items.append({
                        "entity_type": "provider_metric",
                        "metric": metric,
                        "value": value,
                        "source": "current_growth_metric_observations",
                        "meta": {
                            "measured": True,
                            "period_end": period_end,
                            "grain": "show",
                            "dedupe_key": f"reach:{metric}:{period_end}:{value:.6f}",
                        },
                    })
            except sqlite3.Error:
                pass
            try:
                for row in conn.execute(
                    """SELECT platform, MAX(snapshot_date) AS day, followers
                       FROM social_audience_snapshots
                       WHERE snapshot_date >= date('now', '-30 day')
                       GROUP BY platform"""
                ).fetchall():
                    if row["followers"] is not None:
                        items.append({
                            "entity_type": "audience",
                            "metric": "followers",
                            "value": float(row["followers"]),
                            "arm": str(row["platform"]),
                            "source": "social_audience_snapshots",
                        })
            except sqlite3.Error:
                pass
            try:
                clicks = conn.execute(
                    """SELECT platform, COUNT(*) AS n FROM amplification_clicks
                       WHERE clicked_at >= ? AND is_bot = 0 AND is_unique = 1
                       GROUP BY platform""",
                    (since,),
                ).fetchall()
                for row in clicks:
                    items.append({
                        "entity_type": "click",
                        "metric": "tracked_clicks_30d",
                        "value": float(row["n"]),
                        "arm": str(row["platform"] or "unknown"),
                        "source": "amplification_clicks",
                    })
            except sqlite3.Error:
                pass
        recorded = self._record_domain_signals(loop, items)
        return {
            "status": "ok" if recorded else "skipped",
            "reason": "" if recorded else "no_reach_data",
            "signals_recorded": recorded,
        }

    def _run_amplification(self, loop: Dict[str, Any]) -> Dict[str, Any]:
        """Learn which platforms turn tracked clicks into landing, listen and signup outcomes."""
        items: list[Dict[str, Any]] = []
        decisions = 0
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            try:
                click_rows = conn.execute(
                    """SELECT platform, COUNT(*) AS clicks
                       FROM amplification_clicks
                       WHERE clicked_at >= datetime('now', '-30 days')
                         AND is_bot = 0 AND is_unique = 1
                       GROUP BY platform"""
                ).fetchall()
                funnel_rows = conn.execute(
                    """SELECT platform, event_type,
                              SUM(CASE WHEN is_bot = 0 AND is_unique = 1 THEN 1 ELSE 0 END) AS n
                       FROM funnel_events
                       WHERE created_at >= datetime('now', '-30 days')
                       GROUP BY platform, event_type"""
                ).fetchall()
                settings_row = conn.execute(
                    "SELECT settings_json FROM growth_loops WHERE name='amplification'"
                ).fetchone()
            except sqlite3.Error:
                click_rows, funnel_rows, settings_row = [], [], None
            try:
                settings = json.loads(str(settings_row[0] or "{}")) if settings_row else {}
            except (TypeError, ValueError):
                settings = {}
            funnel: Dict[str, Dict[str, int]] = {}
            for row in funnel_rows:
                platform = str(row["platform"] or "").strip().lower()
                if not platform:
                    continue
                bucket = funnel.setdefault(platform, {})
                bucket[str(row["event_type"] or "")] = int(row["n"] or 0)
            rates: Dict[str, dict[str, float]] = {}
            for row in click_rows:
                platform = str(row["platform"] or "").strip().lower()
                clicks = int(row["clicks"] or 0)
                if not platform or clicks <= 0:
                    continue
                events = funnel.get(platform, {})
                views = int(events.get("landing_view", 0))
                listens = int(events.get("listen_click", 0))
                plays = int(events.get("player_play", 0))
                shares = int(events.get("share_click", 0))
                signups = int(events.get("email_signup", 0))
                rates[platform] = {
                    "clicks": clicks,
                    "landing_views": views,
                    "listen_clicks": listens,
                    "player_plays": plays,
                    "share_clicks": shares,
                    "signups": signups,
                    "landing_rate_pct": round(views * 100.0 / clicks, 2),
                    "listen_rate_pct": round(listens * 100.0 / views, 2) if views else 0.0,
                    "player_rate_pct": round(plays * 100.0 / views, 2) if views else 0.0,
                    "signup_rate_pct": round(signups * 100.0 / views, 2) if views else 0.0,
                }
                items.extend([
                    {"entity_type": "platform", "entity_id": None, "metric": "tracked_clicks_30d",
                     "value": float(clicks), "arm": platform, "source": "amplification_clicks"},
                    {"entity_type": "platform", "entity_id": None, "metric": "landing_view_rate_pct",
                     "value": float(rates[platform]["landing_rate_pct"]), "arm": platform,
                     "source": "funnel_events"},
                    {"entity_type": "platform", "entity_id": None, "metric": "listen_click_rate_pct",
                     "value": float(rates[platform]["listen_rate_pct"]), "arm": platform,
                     "source": "funnel_events"},
                    {"entity_type": "platform", "entity_id": None, "metric": "player_play_rate_pct",
                     "value": float(rates[platform]["player_rate_pct"]), "arm": platform,
                     "source": "funnel_events"},
                    {"entity_type": "platform", "entity_id": None, "metric": "signup_rate_pct",
                     "value": float(rates[platform]["signup_rate_pct"]), "arm": platform,
                     "source": "funnel_events"},
                ])
            recorded = self._record_domain_signals(loop, items)
            minimum = max(3, int(loop.get("min_samples") or 10))
            eligible = {
                platform: metrics for platform, metrics in rates.items()
                if metrics["clicks"] >= minimum and metrics["landing_views"] >= minimum
            }
            changed = False
            if len(eligible) >= 2:
                best = max(eligible, key=lambda name: (eligible[name]["listen_rate_pct"], eligible[name]["landing_rate_pct"]))
                worst = min(eligible, key=lambda name: (eligible[name]["listen_rate_pct"], eligible[name]["landing_rate_pct"]))
                best_rate = eligible[best]["listen_rate_pct"]
                worst_rate = eligible[worst]["listen_rate_pct"]
                previous_best = str(settings.get("best_platform") or "")
                previous_worst = str(settings.get("underperforming_platform") or "")
                if (
                    best_rate >= max(worst_rate * 1.2, worst_rate + 1.0)
                    and (previous_best != best or previous_worst != worst)
                ):
                    settings["best_platform"] = best
                    settings["underperforming_platform"] = worst
                    changed = True
                    self.log_decision(
                        loop_name="amplification",
                        subject="platform conversion preference",
                        action="platform_conversion_preference",
                        before={"preferred": previous_best, "deprioritized": previous_worst},
                        after={"preferred": best, "deprioritized": worst},
                        evidence={
                            "rule": "at least 20% higher listen-click rate and 1 percentage point lift with minimum clicks/views",
                            "minimum_clicks": minimum,
                            "platforms": {
                                platform: {
                                    "clicks": rates[platform]["clicks"],
                                    "landing_views": rates[platform]["landing_views"],
                                    "listen_rate_pct": rates[platform]["listen_rate_pct"],
                                    "signup_rate_pct": rates[platform]["signup_rate_pct"],
                                }
                                for platform in (best, worst)
                            },
                        },
                        confidence=round(min(1.0, min(eligible[best]["clicks"], eligible[worst]["clicks"]) / float(minimum * 3)), 4),
                    )
                    decisions += 1
            for platform, metrics in rates.items():
                if metrics["clicks"] >= minimum and metrics["landing_views"] == 0:
                    leak_key = f"leak:{platform}"
                    if settings.get(leak_key) != metrics["clicks"]:
                        settings[leak_key] = metrics["clicks"]
                        changed = True
                        self.log_decision(
                            loop_name="amplification",
                            subject=f"{platform} landing funnel",
                            action="landing_funnel_leak",
                            after={"platform": platform, "clicks": metrics["clicks"], "landing_views": 0},
                            evidence={"rule": "clicks exist but no landing views were recorded"},
                            confidence=0.5,
                        )
                        decisions += 1
            if changed:
                conn.execute(
                    "UPDATE growth_loops SET settings_json=?, updated_at=CURRENT_TIMESTAMP WHERE name='amplification'",
                    (json.dumps(settings, ensure_ascii=False),),
                )
                conn.commit()
        return {
            "status": "ok" if recorded or decisions else "skipped",
            "reason": "" if recorded or decisions else "no_clicks",
            "signals_recorded": recorded,
            "decisions": decisions,
            "platform_rates": rates,
        }

    def _alerts(self, loops: list[Dict[str, Any]], signal_counts: Dict[str, int]) -> list[Dict[str, Any]]:
        """Surface stale loops, failing integrations and silent data sources."""
        alerts: list[Dict[str, Any]] = []
        now = datetime.now(timezone.utc)
        for loop in loops:
            name = loop["name"]
            if loop["status"] == "paused":
                alerts.append({"level": "info", "type": "loop_paused", "subject": name,
                               "message": f"{loop['title']} is paused."})
                continue
            last_run = loop.get("last_run_at")
            if not last_run:
                alerts.append({"level": "warning", "type": "loop_never_ran", "subject": name,
                               "message": f"{loop['title']} has not run yet."})
            else:
                try:
                    age = now - datetime.fromisoformat(str(last_run)).replace(tzinfo=timezone.utc)
                    if age > timedelta(hours=48):
                        alerts.append({"level": "warning", "type": "loop_stale", "subject": name,
                                       "message": f"{loop['title']} last ran {int(age.total_seconds() // 3600)}h ago."})
                except ValueError:
                    pass
            if loop["status"] != "paused" and signal_counts.get(loop["domain"], 0) == 0:
                alerts.append({"level": "info", "type": "no_signals", "subject": name,
                               "message": f"{loop['title']} is waiting for measured outcomes."})
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            try:
                for row in conn.execute(
                    "SELECT platform, account_label, status FROM social_accounts WHERE status != 'connected'"
                ).fetchall():
                    alerts.append({
                        "level": "warning", "type": "account_needs_attention",
                        "subject": f"{row['platform']}:{row['account_label']}",
                        "message": f"{row['platform']} connection is {row['status']}.",
                    })
            except sqlite3.Error:
                pass
            try:
                for row in conn.execute(
                    """SELECT provider, status, last_success_at FROM analytics_oauth_connections
                       WHERE status IN ('connected', 'degraded')"""
                ).fetchall():
                    last = row["last_success_at"]
                    if last:
                        try:
                            age = now - datetime.fromisoformat(str(last)).replace(tzinfo=timezone.utc)
                            if age > timedelta(hours=72):
                                alerts.append({
                                    "level": "warning", "type": "connector_stale",
                                    "subject": row["provider"],
                                    "message": f"{row['provider']} analytics has not synced for {int(age.total_seconds() // 3600)}h.",
                                })
                        except ValueError:
                            pass
            except sqlite3.Error:
                pass
            try:
                failed_deliveries = int(conn.execute(
                    """SELECT COUNT(*) FROM social_clip_post_deliveries d
                       JOIN social_clip_posts p ON p.id = d.clip_post_id
                       WHERE d.status='failed' AND d.attempts < 3
                         AND d.next_attempt_at IS NOT NULL AND p.status='posted'"""
                ).fetchone()[0] or 0)
                if failed_deliveries:
                    alerts.append({
                        "level": "warning", "type": "delivery_failed",
                        "subject": "social_studio",
                        "message": f"{failed_deliveries} clip account delivery attempt{'s' if failed_deliveries != 1 else ''} failed and need retry.",
                    })
                failed_amp_deliveries = int(conn.execute(
                    "SELECT COUNT(*) FROM amplification_post_deliveries WHERE status='failed'"
                ).fetchone()[0] or 0)
                if failed_amp_deliveries:
                    alerts.append({
                        "level": "warning", "type": "delivery_failed",
                        "subject": "amplification",
                        "message": f"{failed_amp_deliveries} amplification account delivery attempt{'s' if failed_amp_deliveries != 1 else ''} failed.",
                    })
                failed_clips = int(conn.execute(
                    "SELECT COUNT(*) FROM social_clip_posts WHERE status='failed'"
                ).fetchone()[0] or 0)
                if failed_clips:
                    alerts.append({
                        "level": "warning", "type": "queue_failure",
                        "subject": "social_clips",
                        "message": f"{failed_clips} scheduled clip post{'s' if failed_clips != 1 else ''} failed and need review.",
                    })
                failed_amp = int(conn.execute(
                    "SELECT COUNT(*) FROM amplification_posts WHERE status='failed'"
                ).fetchone()[0] or 0)
                if failed_amp:
                    alerts.append({
                        "level": "warning", "type": "queue_failure",
                        "subject": "amplification",
                        "message": f"{failed_amp} amplification post{'s' if failed_amp != 1 else ''} failed (often a provider access or approval blocker).",
                    })
                stale_clips = int(conn.execute(
                    """SELECT COUNT(*) FROM social_clip_posts
                       WHERE (status='sending' AND (next_attempt_at IS NULL OR datetime(next_attempt_at) <= CURRENT_TIMESTAMP))
                          OR (status='scheduled' AND attempts >= 2
                              AND datetime(next_attempt_at) <= CURRENT_TIMESTAMP)"""
                ).fetchone()[0] or 0)
                if stale_clips:
                    alerts.append({
                        "level": "warning", "type": "queue_stale",
                        "subject": "social_clips",
                        "message": f"{stale_clips} clip post{'s' if stale_clips != 1 else ''} appear stalled or overdue for retry.",
                    })
                blocked_rows = conn.execute(
                    """SELECT provider_status, platform, COUNT(*) AS n,
                              MIN(last_error) AS sample_error
                       FROM amplification_posts
                       WHERE status='queued' AND provider_status IN ('HELD', 'STEP_UP')
                       GROUP BY provider_status, platform"""
                ).fetchall()
                for row in blocked_rows:
                    count = int(row["n"] or 0)
                    platform = str(row["platform"] or "unknown")
                    sample_error = str(row["sample_error"] or "")
                    if row["provider_status"] == "STEP_UP":
                        reason = "awaiting an identity step-up"
                    elif platform == "linkedin" and "buffer" in sample_error.lower():
                        reason = (
                            "waiting on the LinkedIn Company Page via Buffer "
                            "(connect it in Buffer or wait for the Buffer rate limit to reset)"
                        )
                    elif platform == "linkedin":
                        reason = "waiting on the LinkedIn Company Page via Buffer"
                    else:
                        reason = "waiting for the account to be connected"
                    alerts.append({
                        "level": "info", "type": "publishing_blocked",
                        "subject": platform,
                        "message": f"{count} {platform} post{'s' if count != 1 else ''} {'are' if count != 1 else 'is'} {reason}.",
                    })
                rate_limited = int(conn.execute(
                    """SELECT
                         (SELECT COUNT(*) FROM amplification_posts
                          WHERE status IN ('queued', 'sending')
                            AND last_error LIKE '%rate limit%'
                            AND created_at >= datetime('now', '-1 day'))
                       + (SELECT COUNT(*) FROM social_clip_posts
                          WHERE status IN ('scheduled', 'sending')
                            AND last_error LIKE '%rate limit%'
                            AND created_at >= datetime('now', '-1 day'))
                       + (SELECT COUNT(*) FROM social_clip_post_deliveries d
                          JOIN social_clip_posts p ON p.id = d.clip_post_id
                          WHERE d.status='failed' AND d.attempts < 3
                            AND d.next_attempt_at IS NOT NULL AND p.status='posted'
                            AND d.error LIKE '%rate limit%'
                            AND d.updated_at >= datetime('now', '-1 day'))
                       + (SELECT COUNT(*) FROM amplification_post_deliveries d
                          JOIN amplification_posts p ON p.id = d.post_id
                          WHERE d.status='failed' AND p.status IN ('queued', 'sending')
                            AND d.error LIKE '%rate limit%'
                            AND d.updated_at >= datetime('now', '-1 day'))"""
                ).fetchone()[0] or 0)
                if rate_limited:
                    alerts.append({
                        "level": "warning", "type": "provider_rate_limited",
                        "subject": "publishing",
                        "message": f"Rate-limit responses were recorded on {rate_limited} post{'s' if rate_limited != 1 else ''} in the last 24 hours.",
                    })
            except sqlite3.Error:
                pass
        return alerts[:40]

    # --------------------------------------------------------------- overview
    def overview(self) -> Dict[str, Any]:
        self.ensure_defaults()
        now = datetime.now(timezone.utc)
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            loops = [dict(row) for row in conn.execute("SELECT * FROM growth_loops ORDER BY name").fetchall()]
            decisions = [dict(row) for row in conn.execute(
                "SELECT * FROM growth_decisions ORDER BY id DESC LIMIT 20"
            ).fetchall()]
            runs = {}
            for row in conn.execute(
                """SELECT loop_name, status, summary_json, started_at
                   FROM growth_loop_runs WHERE id IN (
                     SELECT MAX(id) FROM growth_loop_runs GROUP BY loop_name)"""
            ).fetchall():
                runs[row["loop_name"]] = dict(row)
            signal_counts = {
                row["domain"]: int(row["n"])
                for row in conn.execute(
                    "SELECT domain, COUNT(*) n FROM growth_signals GROUP BY domain"
                ).fetchall()
            }
        items = []
        for loop in loops:
            last_run = loop.get("last_run_at")
            health = "ok"
            if loop["status"] == "paused":
                health = "paused"
            elif not last_run:
                health = "never_ran"
            else:
                try:
                    age = now - datetime.fromisoformat(str(last_run)).replace(tzinfo=timezone.utc)
                    if age > timedelta(hours=48):
                        health = "stale"
                except ValueError:
                    health = "unknown"
            last = runs.get(loop["name"]) or {}
            items.append({
                "name": loop["name"],
                "title": loop["title"],
                "domain": loop["domain"],
                "status": loop["status"],
                "health": health,
                "exploration_rate": loop["exploration_rate"],
                "min_samples": loop["min_samples"],
                "last_run_at": last_run,
                "last_error": loop["last_error"],
                "signals": signal_counts.get(loop["domain"], 0),
                "last_run": {
                    "status": last.get("status", ""),
                    "summary": json.loads(last.get("summary_json") or "{}"),
                    "started_at": last.get("started_at"),
                } if last else None,
            })
        return {
            "loops": items,
            "alerts": self._alerts(items, signal_counts),
            "signals": signal_counts,
            "recent_decisions": [
                {
                    "id": d["id"],
                    "loop": d["loop_name"],
                    "subject": d["subject"],
                    "action": d["action"],
                    "confidence": d["confidence"],
                    "created_at": d["created_at"],
                    "before": json.loads(d.get("before_json") or "{}"),
                    "after": json.loads(d.get("after_json") or "{}"),
                    "evidence": json.loads(d.get("evidence_json") or "{}"),
                }
                for d in decisions
            ],
            "guardrails": {
                "auto_ad_spend": False,
                "auto_reply": False,
                "reversible": True,
                "requires_evidence": True,
            },
        }
