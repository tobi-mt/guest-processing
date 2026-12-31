"""Database integrity, backup verification, and backup-retention utilities."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from time import monotonic
from pathlib import Path
from typing import Any

from guest_database_manager.db_connection import connect_database


ALLOWED_GUEST_EMAIL_STATUSES = {"", "accepted", "declined", "rejected", "skipped", "pending"}
ALLOWED_INTERVIEW_STATUSES = {"scheduled", "completed", "cancelled", "no_show"}
ALLOWED_CONFIRMATION_STATUSES = {"pending", "confirmed", "declined", "reschedule_requested"}
ALLOWED_RELEASE_STATUSES = {"unplanned", "scheduled", "released", "archived"}
ALLOWED_PRODUCTION_STATUSES = {"idea", "recorded", "editing", "ready", "released", "archived"}
ALLOWED_PROMOTION_STATUSES = {"unknown", "needs_assets", "ready", "released", "archived"}


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
    return row is not None


def _count(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> int:
    return int(conn.execute(sql, params).fetchone()[0])


def build_integrity_report(db_path: str | Path) -> dict[str, Any]:
    """Profile integrity risks without changing the database."""
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(path)

    with connect_database(path) as conn:
        sqlite_integrity = [row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()]
        foreign_key_violations = len(conn.execute("PRAGMA foreign_key_check").fetchall())

        findings: dict[str, int] = {
            "foreign_key_violations": foreign_key_violations,
            "duplicate_guest_emails": 0,
            "duplicate_guest_names": 0,
            "missing_guest_identity": 0,
            "invalid_guest_email_status": 0,
            "orphan_interviews": 0,
            "invalid_interview_status": 0,
            "invalid_confirmation_status": 0,
            "orphan_episode_guests": 0,
            "orphan_episode_interviews": 0,
            "invalid_release_status": 0,
            "invalid_production_status": 0,
            "invalid_promotion_status": 0,
            "conflicting_episode_dates": 0,
        }
        counts: dict[str, int] = {}

        if _table_exists(conn, "guests"):
            counts["guests"] = _count(conn, "SELECT COUNT(*) FROM guests")
            shared_contact_filter = ""
            if _table_exists(conn, "shared_contact_emails"):
                counts["shared_contact_emails"] = _count(conn, "SELECT COUNT(*) FROM shared_contact_emails")
                shared_contact_filter = (
                    " AND LOWER(TRIM(email)) NOT IN "
                    "(SELECT normalized_email FROM shared_contact_emails)"
                )
            findings["duplicate_guest_emails"] = _count(
                conn,
                "SELECT COUNT(*) FROM (SELECT LOWER(TRIM(email)) FROM guests "
                "WHERE TRIM(COALESCE(email, '')) <> '' "
                "AND COALESCE(identity_status, 'active') IN ('active', 'review')"
                + shared_contact_filter
                + " GROUP BY LOWER(TRIM(email)) HAVING COUNT(*) > 1)",
            )
            findings["duplicate_guest_names"] = _count(
                conn,
                "SELECT COUNT(*) FROM (SELECT LOWER(TRIM(COALESCE(full_name, name))) FROM guests "
                "WHERE TRIM(COALESCE(full_name, name, '')) <> '' "
                "AND COALESCE(identity_status, 'active') IN ('active', 'review') "
                "GROUP BY LOWER(TRIM(COALESCE(full_name, name))) HAVING COUNT(*) > 1)",
            )
            findings["missing_guest_identity"] = _count(
                conn, "SELECT COUNT(*) FROM guests WHERE TRIM(COALESCE(full_name, name, '')) = ''"
            )
            placeholders = ",".join("?" for _ in ALLOWED_GUEST_EMAIL_STATUSES)
            findings["invalid_guest_email_status"] = _count(
                conn,
                f"SELECT COUNT(*) FROM guests WHERE LOWER(TRIM(COALESCE(email_status, ''))) NOT IN ({placeholders})",
                tuple(sorted(ALLOWED_GUEST_EMAIL_STATUSES)),
            )

        if _table_exists(conn, "interviews"):
            counts["interviews"] = _count(conn, "SELECT COUNT(*) FROM interviews")
            if _table_exists(conn, "guests"):
                findings["orphan_interviews"] = _count(
                    conn,
                    "SELECT COUNT(*) FROM interviews i LEFT JOIN guests g ON g.id = i.guest_id "
                    "WHERE i.guest_id IS NOT NULL AND g.id IS NULL",
                )
            placeholders = ",".join("?" for _ in ALLOWED_INTERVIEW_STATUSES)
            findings["invalid_interview_status"] = _count(
                conn,
                f"SELECT COUNT(*) FROM interviews WHERE LOWER(TRIM(COALESCE(status, ''))) NOT IN ({placeholders})",
                tuple(sorted(ALLOWED_INTERVIEW_STATUSES)),
            )
            placeholders = ",".join("?" for _ in ALLOWED_CONFIRMATION_STATUSES)
            findings["invalid_confirmation_status"] = _count(
                conn,
                f"SELECT COUNT(*) FROM interviews WHERE LOWER(TRIM(COALESCE(confirmation_status, ''))) NOT IN ({placeholders})",
                tuple(sorted(ALLOWED_CONFIRMATION_STATUSES)),
            )

        if _table_exists(conn, "episodes"):
            counts["episodes"] = _count(conn, "SELECT COUNT(*) FROM episodes")
            if _table_exists(conn, "guests"):
                findings["orphan_episode_guests"] = _count(
                    conn,
                    "SELECT COUNT(*) FROM episodes e LEFT JOIN guests g ON g.id = e.guest_id "
                    "WHERE e.guest_id IS NOT NULL AND g.id IS NULL",
                )
            if _table_exists(conn, "interviews"):
                findings["orphan_episode_interviews"] = _count(
                    conn,
                    "SELECT COUNT(*) FROM episodes e LEFT JOIN interviews i ON i.id = e.interview_id "
                    "WHERE e.interview_id IS NOT NULL AND i.id IS NULL",
                )
            for key, column, allowed in (
                ("invalid_release_status", "release_status", ALLOWED_RELEASE_STATUSES),
                ("invalid_production_status", "production_status", ALLOWED_PRODUCTION_STATUSES),
                ("invalid_promotion_status", "promotion_status", ALLOWED_PROMOTION_STATUSES),
            ):
                placeholders = ",".join("?" for _ in allowed)
                findings[key] = _count(
                    conn,
                    f"SELECT COUNT(*) FROM episodes WHERE LOWER(TRIM(COALESCE({column}, ''))) NOT IN ({placeholders})",
                    tuple(sorted(allowed)),
                )
            findings["conflicting_episode_dates"] = _count(
                conn,
                "SELECT COUNT(*) FROM episodes WHERE "
                "(LOWER(TRIM(COALESCE(release_status, ''))) = 'scheduled' AND TRIM(COALESCE(release_date, '')) = '') "
                "OR (LOWER(TRIM(COALESCE(release_status, ''))) = 'released' AND TRIM(COALESCE(release_date, '')) = '')",
            )

    issue_count = sum(findings.values()) + (0 if sqlite_integrity == ["ok"] else len(sqlite_integrity))
    return {
        "database": str(path),
        "status": "ok" if issue_count == 0 else "issues_found",
        "sqlite_integrity": sqlite_integrity,
        "counts": counts,
        "findings": findings,
        "issue_count": issue_count,
    }


def is_database_ready(report: dict[str, Any]) -> bool:
    """Treat review queues as warnings while blocking corrupt or invalid state."""
    blocking_findings = {
        "foreign_key_violations",
        "missing_guest_identity",
        "invalid_guest_email_status",
        "orphan_interviews",
        "invalid_interview_status",
        "invalid_confirmation_status",
        "orphan_episode_guests",
        "orphan_episode_interviews",
        "invalid_release_status",
        "invalid_production_status",
        "invalid_promotion_status",
        "conflicting_episode_dates",
    }
    return report.get("sqlite_integrity") == ["ok"] and not any(
        int(report.get("findings", {}).get(key, 0)) for key in blocking_findings
    )


def verify_backup_restore(db_path: str | Path) -> dict[str, Any]:
    """Create a temporary SQLite backup, restore it, and compare table counts."""
    source_path = Path(db_path)
    if not source_path.exists():
        raise FileNotFoundError(source_path)

    with tempfile.TemporaryDirectory(prefix="guest-db-restore-check-") as temp_dir:
        backup_path = Path(temp_dir) / "backup.db"
        restored_path = Path(temp_dir) / "restored.db"
        with connect_database(source_path) as source, connect_database(backup_path) as backup:
            source.backup(backup)
        with connect_database(backup_path) as backup, connect_database(restored_path) as restored:
            backup.backup(restored)

        source_report = build_integrity_report(source_path)
        restored_report = build_integrity_report(restored_path)
        counts_match = source_report["counts"] == restored_report["counts"]
        restored_ok = restored_report["sqlite_integrity"] == ["ok"]
        return {
            "status": "ok" if counts_match and restored_ok else "failed",
            "counts_match": counts_match,
            "source_counts": source_report["counts"],
            "restored_counts": restored_report["counts"],
            "restored_integrity": restored_report["sqlite_integrity"],
        }


PRE_DEPLOY_BACKUP_PATTERN = "guest_database.pre-deploy-*.db"


def prune_pre_deploy_backups(backups_dir: str | Path, *, keep: int = 3) -> dict[str, Any]:
    """Delete older pre-deploy snapshots, keeping the newest ``keep`` files.

    Backup names embed a UTC timestamp (``...pre-deploy-YYYYMMDDTHHMMSSZ.db``),
    so a reverse name sort is chronological. Other backup types are untouched.
    """
    if keep < 1:
        raise ValueError("keep must be at least 1")
    directory = Path(backups_dir)
    if not directory.is_dir():
        return {
            "status": "no_backup_directory",
            "directory": str(directory),
            "keep": keep,
            "kept": [],
            "deleted": [],
            "failed": [],
        }
    candidates = sorted(
        (path for path in directory.glob(PRE_DEPLOY_BACKUP_PATTERN) if path.is_file()),
        key=lambda path: path.name,
        reverse=True,
    )
    kept = [path.name for path in candidates[:keep]]
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    for path in candidates[keep:]:
        try:
            path.unlink()
            deleted.append(path.name)
        except OSError as exc:
            failed.append({"file": path.name, "error": str(exc)})
    return {
        "status": "ok" if not failed else "partial",
        "directory": str(directory),
        "keep": keep,
        "kept": kept,
        "deleted": deleted,
        "failed": failed,
    }


def build_sqlite_scale_report(db_path: str | Path) -> dict[str, Any]:
    """Measure observable SQLite exit signals without changing the source."""
    source_path = Path(db_path)
    if not source_path.exists():
        raise FileNotFoundError(source_path)
    started = monotonic()
    with tempfile.TemporaryDirectory(prefix="guest-db-scale-") as temp_dir:
        backup_path = Path(temp_dir) / "scale-check.db"
        with connect_database(source_path) as source, connect_database(backup_path) as backup:
            source.backup(backup)
    backup_seconds = monotonic() - started
    database_bytes = source_path.stat().st_size
    thresholds = {"database_bytes": 5 * 1024**3, "backup_seconds": 5 * 60}
    breached = [
        name
        for name, value in {"database_bytes": database_bytes, "backup_seconds": backup_seconds}.items()
        if value > thresholds[name]
    ]
    return {
        "database": str(source_path),
        "database_bytes": database_bytes,
        "backup_seconds": round(backup_seconds, 4),
        "thresholds": thresholds,
        "breached_observable_signals": breached,
        "postgres_rehearsal_authorized": False,
        "note": "Authorize a PostgreSQL rehearsal only after the full operational gate in SCALE_AND_POSTGRES.md is met.",
    }

def compact_rss_metadata_sync_audit(
    db_path: str | Path, *, apply: bool = False, batch_size: int = 200
) -> dict[str, Any]:
    """Trim routine RSS metadata sync audit rows to changed fields only.

    Routine feed reconciliation used to store full before/after episode copies on
    every run. The event metadata stays intact while repetitive snapshot payloads
    are reduced to the fields that actually changed. Other audit event types are
    never touched.
    """
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(path)
    size = max(1, int(batch_size))
    stats: dict[str, Any] = {
        "status": "ok",
        "applied": bool(apply),
        "scanned": 0,
        "compactable": 0,
        "already_compact": 0,
        "skipped_invalid": 0,
        "bytes_before": 0,
        "bytes_after": 0,
        "saved_bytes": 0,
    }
    with connect_database(path) as conn:
        conn.row_factory = sqlite3.Row
        last_id = 0
        while True:
            rows = conn.execute(
                "SELECT id, before_json, after_json FROM audit_events "
                "WHERE event_type = 'rss_metadata_synced' AND id > ? ORDER BY id LIMIT ?",
                (last_id, size),
            ).fetchall()
            if not rows:
                break
            last_id = int(rows[-1]["id"])
            for row in rows:
                stats["scanned"] += 1
                original_before = str(row["before_json"] or "")
                original_after = str(row["after_json"] or "")
                stats["bytes_before"] += len(original_before.encode("utf-8"))
                stats["bytes_before"] += len(original_after.encode("utf-8"))
                try:
                    before = json.loads(original_before) if original_before else {}
                    after = json.loads(original_after) if original_after else {}
                except (TypeError, ValueError):
                    before, after = None, None
                if not isinstance(before, dict) or not isinstance(after, dict):
                    stats["skipped_invalid"] += 1
                    stats["bytes_after"] += len(original_before.encode("utf-8"))
                    stats["bytes_after"] += len(original_after.encode("utf-8"))
                    continue
                changed = sorted(
                    key for key in set(before) | set(after)
                    if before.get(key) != after.get(key)
                )
                compact_before = json.dumps(
                    {key: before.get(key) for key in changed},
                    ensure_ascii=False, default=str, sort_keys=True,
                )
                compact_after = json.dumps(
                    {key: after.get(key) for key in changed},
                    ensure_ascii=False, default=str, sort_keys=True,
                )
                original_size = len(original_before.encode("utf-8")) + len(original_after.encode("utf-8"))
                compact_size = len(compact_before.encode("utf-8")) + len(compact_after.encode("utf-8"))
                if compact_size >= original_size:
                    stats["already_compact"] += 1
                    stats["bytes_after"] += original_size
                    continue
                stats["compactable"] += 1
                stats["bytes_after"] += compact_size
                stats["saved_bytes"] += original_size - compact_size
                if apply:
                    conn.execute(
                        "UPDATE audit_events SET before_json = ?, after_json = ? WHERE id = ?",
                        (compact_before, compact_after, int(row["id"])),
                    )
            if apply:
                conn.commit()
    return stats


def prune_automation_runs(
    db_path: str | Path,
    *,
    retention_days: int = 7,
    stale_hours: int = 24,
    apply: bool = False,
) -> dict[str, Any]:
    """Recover stale running jobs and prune noisy completed email-outbox runs.

    Only high-frequency ``email_outbox`` history is pruned. Other automation types
    are retained. Runs left in ``running`` past the stale threshold are marked
    failed so they no longer look active.
    """
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")
    if stale_hours < 1:
        raise ValueError("stale_hours must be at least 1")
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(path)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    stale_cutoff = (now - timedelta(hours=int(stale_hours))).strftime("%Y-%m-%d %H:%M:%S")
    retention_cutoff = (now - timedelta(days=int(retention_days))).strftime("%Y-%m-%d %H:%M:%S")
    prunable_statuses = ("completed", "completed_with_failures", "skipped", "failed")
    placeholders = ",".join("?" for _ in prunable_statuses)
    detail = json.dumps(
        {
            "reason": "Stale running automation recovered during maintenance.",
            "recovered_at": now.isoformat().replace("+00:00", "Z"),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    with connect_database(path) as conn:
        before = {
            str(row[0]): int(row[1])
            for row in conn.execute(
                "SELECT status, COUNT(*) FROM automation_runs GROUP BY status"
            ).fetchall()
        }
        stale_running = int(conn.execute(
            "SELECT COUNT(*) FROM automation_runs "
            "WHERE status = 'running' AND started_at < ?",
            (stale_cutoff,),
        ).fetchone()[0])
        prunable = int(conn.execute(
            f"""SELECT COUNT(*) FROM automation_runs
                WHERE automation_type = 'email_outbox'
                  AND status IN ({placeholders})
                  AND started_at < ?""",
            (*prunable_statuses, retention_cutoff),
        ).fetchone()[0])
        recovered = 0
        deleted = 0
        if apply:
            cursor = conn.execute(
                "UPDATE automation_runs SET status = 'failed', finished_at = CURRENT_TIMESTAMP, "
                "details_json = COALESCE(details_json, ?) "
                "WHERE status = 'running' AND started_at < ?",
                (detail, stale_cutoff),
            )
            recovered = max(0, int(cursor.rowcount or 0))
            cursor = conn.execute(
                f"""DELETE FROM automation_runs
                    WHERE automation_type = 'email_outbox'
                      AND status IN ({placeholders})
                      AND started_at < ?""",
                (*prunable_statuses, retention_cutoff),
            )
            deleted = max(0, int(cursor.rowcount or 0))
            conn.commit()
        after = {
            str(row[0]): int(row[1])
            for row in conn.execute(
                "SELECT status, COUNT(*) FROM automation_runs GROUP BY status"
            ).fetchall()
        }
    return {
        "status": "ok",
        "applied": bool(apply),
        "retention_days": int(retention_days),
        "stale_hours": int(stale_hours),
        "stale_running_found": stale_running,
        "stale_running_recovered": recovered,
        "prunable_rows": prunable,
        "deleted_rows": deleted,
        "before_counts": before,
        "after_counts": after,
    }


def vacuum_database(db_path: str | Path, *, timeout_seconds: float = 120.0) -> dict[str, Any]:
    """Rebuild the SQLite file in place to reclaim freed pages."""
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(path)
    before = path.stat().st_size
    conn = sqlite3.connect(str(path), timeout=float(timeout_seconds), isolation_level=None)
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(float(timeout_seconds) * 1000)}")
        conn.execute("VACUUM")
        integrity = [row[0] for row in conn.execute("PRAGMA quick_check").fetchall()]
    finally:
        conn.close()
    after = path.stat().st_size
    return {
        "status": "ok" if integrity == ["ok"] else "failed",
        "bytes_before": before,
        "bytes_after": after,
        "saved_bytes": max(0, before - after),
        "quick_check": integrity,
    }


def enable_wal_mode(db_path: str | Path, *, timeout_seconds: float = 60.0) -> dict[str, Any]:
    """Switch the database journal to WAL for concurrent readers and writers."""
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(path)
    conn = sqlite3.connect(str(path), timeout=float(timeout_seconds), isolation_level=None)
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(float(timeout_seconds) * 1000)}")
        mode = str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower()
    finally:
        conn.close()
    return {"status": "ok" if mode == "wal" else "failed", "journal_mode": mode}
