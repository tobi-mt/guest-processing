"""Unified experiment registry for social and growth loops."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable

from guest_database_manager.db_connection import connect_database

MIN_ARM_SAMPLES = 5


class ExperimentRegistry:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def assign(self, experiment_key: str, unit_type: str, unit_id: Any, arms: Iterable[str], *, conn: Any = None) -> Dict[str, Any]:
        arm_list = [str(arm) for arm in arms if str(arm or "").strip()]
        if not experiment_key or not unit_type or not arm_list:
            raise ValueError("experiment_key, unit_type and at least one arm are required.")
        digest = int(hashlib.sha256(f"{experiment_key}:{unit_type}:{unit_id}".encode()).hexdigest()[:8], 16)
        arm = arm_list[digest % len(arm_list)]

        def _assign(connection: Any) -> Dict[str, Any]:
            connection.execute(
                """INSERT OR IGNORE INTO experiment_assignments
                   (experiment_key, unit_type, unit_id, arm) VALUES (?, ?, ?, ?)""",
                (experiment_key, unit_type, str(unit_id), arm),
            )
            row = dict(connection.execute(
                "SELECT * FROM experiment_assignments WHERE experiment_key=? AND unit_type=? AND unit_id=?",
                (experiment_key, unit_type, str(unit_id)),
            ).fetchone())
            return row

        if conn is not None:
            previous_factory = conn.row_factory
            conn.row_factory = __import__("sqlite3").Row
            try:
                return _assign(conn)
            finally:
                conn.row_factory = previous_factory
        with connect_database(self.db_path) as connection:
            connection.row_factory = __import__("sqlite3").Row
            row = _assign(connection)
            connection.commit()
        return row

    def record_exposure(self, experiment_key: str, unit_type: str, unit_id: Any, arm: str, metadata: Dict[str, Any] | None = None) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute(
                """INSERT INTO experiment_exposures
                   (experiment_key, unit_type, unit_id, arm, metadata_json) VALUES (?, ?, ?, ?, ?)""",
                (experiment_key, unit_type, str(unit_id), str(arm), json.dumps(metadata or {}, ensure_ascii=False)),
            )
            conn.commit()

    def evaluate_window(
        self, experiment_key: str, *, window: str, platform: str, observations: Iterable[Dict[str, Any]],
        metric_name: str = "engagement_score",
    ) -> Dict[str, Any]:
        """Compare arms within one platform and window (d1/d7/d28)."""
        if window not in {"d1", "d7", "d28"}:
            raise ValueError("window must be d1, d7 or d28")
        grouped: Dict[str, list[float]] = {}
        for item in observations or []:
            if str(item.get("platform") or "").casefold() != str(platform or "").casefold():
                continue
            arm = str(item.get("arm") or "").strip()
            if not arm:
                continue
            try:
                grouped.setdefault(arm, []).append(float(item.get("score")))
            except (TypeError, ValueError):
                continue
        if len(grouped) < 2:
            result = {
                "experiment_key": experiment_key, "platform": platform, "window": window,
                "metric_name": metric_name, "decision": "collect_more", "sample_size": sum(len(v) for v in grouped.values()),
                "candidate_arm": "", "baseline_arm": "", "candidate_mean": None, "baseline_mean": None,
                "uplift_pct": None, "confidence_low": None, "confidence_high": None, "evidence": {"arms": grouped},
            }
            return self._store(result)
        ranked = sorted(grouped.items(), key=lambda pair: (sum(pair[1]) / len(pair[1]), len(pair[1])), reverse=True)
        (candidate, candidate_values), (baseline, baseline_values) = ranked[0], ranked[1]
        n_c, n_b = len(candidate_values), len(baseline_values)
        mean_c = sum(candidate_values) / n_c
        mean_b = sum(baseline_values) / n_b
        uplift = ((mean_c - mean_b) / mean_b * 100.0) if mean_b else None
        low = high = None
        if n_c >= 2 and n_b >= 2:
            var_c = sum((x - mean_c) ** 2 for x in candidate_values) / (n_c - 1)
            var_b = sum((x - mean_b) ** 2 for x in baseline_values) / (n_b - 1)
            se = math.sqrt(var_c / n_c + var_b / n_b)
            low = (mean_c - mean_b) - 1.96 * se
            high = (mean_c - mean_b) + 1.96 * se
        if n_c < MIN_ARM_SAMPLES or n_b < MIN_ARM_SAMPLES or low is None:
            decision = "collect_more"
        elif low > 0:
            decision = "promote"
        elif high is not None and high < 0:
            decision = "keep_baseline"
        else:
            decision = "collect_more"
        result = {
            "experiment_key": experiment_key, "platform": platform, "window": window,
            "metric_name": metric_name, "decision": decision, "sample_size": n_c + n_b,
            "candidate_arm": candidate, "baseline_arm": baseline,
            "candidate_mean": round(mean_c, 4), "baseline_mean": round(mean_b, 4),
            "uplift_pct": round(uplift, 2) if uplift is not None else None,
            "confidence_low": round(low, 4) if low is not None else None,
            "confidence_high": round(high, 4) if high is not None else None,
            "evidence": {"arms": grouped, "minimum_arm_samples": MIN_ARM_SAMPLES},
        }
        return self._store(result)

    def _store(self, result: Dict[str, Any]) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            cursor = conn.execute(
                """INSERT INTO experiment_evaluations
                   (experiment_key, platform, window, candidate_arm, baseline_arm, metric_name,
                    candidate_mean, baseline_mean, sample_size, uplift_pct, confidence_low,
                    confidence_high, decision, evidence_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    result["experiment_key"], result["platform"], result["window"],
                    result["candidate_arm"], result["baseline_arm"], result["metric_name"],
                    result["candidate_mean"], result["baseline_mean"], result["sample_size"],
                    result["uplift_pct"], result["confidence_low"], result["confidence_high"],
                    result["decision"], json.dumps(result["evidence"], ensure_ascii=False),
                ),
            )
            conn.commit()
            result["id"] = int(cursor.lastrowid)
        result["evaluated_at"] = datetime.now(timezone.utc).isoformat()
        return result

    def latest_evaluations(self, experiment_key: str | None = None, *, limit: int = 50) -> list[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            if experiment_key:
                rows = conn.execute(
                    "SELECT * FROM experiment_evaluations WHERE experiment_key=? ORDER BY id DESC LIMIT ?",
                    (experiment_key, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM experiment_evaluations ORDER BY id DESC LIMIT ?", (int(limit),)
                ).fetchall()
        return [dict(row) for row in rows]
