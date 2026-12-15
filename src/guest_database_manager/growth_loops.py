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
    ) -> None:
        with connect_database(self.db_path) as conn:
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
                    json.dumps(meta or {}, ensure_ascii=False),
                ),
            )
            conn.commit()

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
                if name == "social_timing":
                    summary = self._run_social_timing(loop)
                else:
                    summary = self._freshness_check(loop)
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
        """Refresh learned time slots from observed post scores and log changes."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT arm, COUNT(*) AS samples, AVG(value) AS score
                   FROM growth_signals
                   WHERE domain='social' AND metric='score' AND arm != ''
                   GROUP BY arm"""
            ).fetchall()
        min_samples = int(loop["min_samples"] or 3)
        updated = 0
        decisions = 0
        for row in rows:
            parts = str(row["arm"]).split("|")
            if len(parts) != 3:
                continue
            platform, weekday_text, hour_text = parts
            if int(row["samples"]) < min_samples:
                continue
            try:
                weekday = int(weekday_text)
                hour = int(hour_text)
            except ValueError:
                continue
            learned = round(min(2.0, max(0.0, float(row["score"]))), 4)
            with connect_database(self.db_path) as conn:
                previous = conn.execute(
                    "SELECT learned FROM social_time_slots WHERE platform=? AND weekday=? AND hour=?",
                    (platform, weekday, hour),
                ).fetchone()
                conn.execute(
                    """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples, updated_at)
                       VALUES (?, ?, ?, 1.0, ?, ?, CURRENT_TIMESTAMP)
                       ON CONFLICT(platform, weekday, hour) DO UPDATE SET
                         learned=excluded.learned,
                         samples=excluded.samples,
                         updated_at=CURRENT_TIMESTAMP""",
                    (platform, weekday, hour, learned, int(row["samples"])),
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
                    after={"learned": learned},
                    evidence={"samples": int(row["samples"]), "mean_score": learned},
                    confidence=min(1.0, int(row["samples"]) / (min_samples * 3)),
                )
                decisions += 1
        return {"status": "ok", "slots_updated": updated, "decisions": decisions}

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
            "signals": signal_counts,
            "recent_decisions": [
                {
                    "id": d["id"],
                    "loop": d["loop_name"],
                    "subject": d["subject"],
                    "action": d["action"],
                    "confidence": d["confidence"],
                    "created_at": d["created_at"],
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
