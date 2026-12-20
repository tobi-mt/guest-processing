"""Tests for read-only integrity and recovery verification."""

import sqlite3

from guest_database_manager.maintenance import (
    build_integrity_report,
    build_sqlite_scale_report,
    compact_rss_metadata_sync_audit,
    enable_wal_mode,
    is_database_ready,
    prune_automation_runs,
    prune_pre_deploy_backups,
    vacuum_database,
    verify_backup_restore,
)


def test_integrity_report_is_read_only_and_detects_duplicates(temp_db):
    temp_db.insert_guest({"full_name": "Duplicate Person", "email": "one@example.com"})
    temp_db.insert_guest({"full_name": "duplicate person", "email": "two@example.com"})

    report = build_integrity_report(temp_db.db_path)

    assert report["status"] == "issues_found"
    assert report["findings"]["duplicate_guest_names"] == 1
    assert report["counts"]["guests"] == 2
    assert len(temp_db.get_all_guests()) == 2


def test_integrity_report_detects_orphan_when_foreign_keys_were_bypassed(temp_db):
    with sqlite3.connect(str(temp_db.db_path)) as conn:
        conn.execute(
            "INSERT INTO interviews (guest_id, guest_name, scheduled_for) VALUES (999999, 'Orphan', '2026-08-10')"
        )

    report = build_integrity_report(temp_db.db_path)

    assert report["findings"]["orphan_interviews"] == 1
    assert report["findings"]["foreign_key_violations"] == 1


def test_backup_restore_verification_preserves_counts(temp_db):
    temp_db.insert_guest({"full_name": "Backup Person", "email": "backup@example.com"})

    result = verify_backup_restore(temp_db.db_path)

    assert result["status"] == "ok"
    assert result["counts_match"] is True
    assert result["source_counts"] == result["restored_counts"]


def test_scale_report_measures_observable_exit_signals(temp_db):
    report = build_sqlite_scale_report(temp_db.db_path)

    assert report["database_bytes"] > 0
    assert report["backup_seconds"] >= 0
    assert report["breached_observable_signals"] == []
    assert report["postgres_rehearsal_authorized"] is False


def test_duplicate_review_findings_do_not_make_service_unready():
    report = {"sqlite_integrity": ["ok"], "findings": {"duplicate_guest_emails": 2}}
    assert is_database_ready(report)


def test_invalid_lifecycle_state_makes_service_unready():
    report = {"sqlite_integrity": ["ok"], "findings": {"invalid_release_status": 1}}
    assert not is_database_ready(report)


def test_prune_pre_deploy_backups_keeps_newest_three(tmp_path):
    stamps = [
        "20261212T100000Z",
        "20261212T110000Z",
        "20261212T120000Z",
        "20261212T130000Z",
        "20261212T140000Z",
    ]
    for stamp in stamps:
        (tmp_path / f"guest_database.pre-deploy-{stamp}.db").write_bytes(b"snapshot")
    (tmp_path / "guest_database.pre-analytics-oauth-20260925T112827Z.db").write_bytes(b"other")
    (tmp_path / "guest_database.db").write_bytes(b"live")

    result = prune_pre_deploy_backups(tmp_path, keep=3)

    assert result["status"] == "ok"
    assert result["kept"] == [
        "guest_database.pre-deploy-20261212T140000Z.db",
        "guest_database.pre-deploy-20261212T130000Z.db",
        "guest_database.pre-deploy-20261212T120000Z.db",
    ]
    assert result["deleted"] == [
        "guest_database.pre-deploy-20261212T110000Z.db",
        "guest_database.pre-deploy-20261212T100000Z.db",
    ]
    remaining = sorted(path.name for path in tmp_path.iterdir())
    assert "guest_database.pre-analytics-oauth-20260925T112827Z.db" in remaining
    assert "guest_database.db" in remaining
    assert len([name for name in remaining if "pre-deploy" in name]) == 3


def test_prune_pre_deploy_backups_handles_missing_directory(tmp_path):
    result = prune_pre_deploy_backups(tmp_path / "absent", keep=3)

    assert result["status"] == "no_backup_directory"
    assert result["deleted"] == []


def test_prune_pre_deploy_backups_rejects_non_positive_keep(tmp_path):
    try:
        prune_pre_deploy_backups(tmp_path, keep=0)
    except ValueError as exc:
        assert "at least 1" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def _insert_audit_event(db_path, *, event_type, before, after):
    with sqlite3.connect(str(db_path)) as conn:
        cursor = conn.execute(
            """INSERT INTO audit_events
               (entity_type, entity_id, event_type, actor, source, before_json, after_json)
               VALUES ('episode', '1', ?, 'tester', 'test', ?, ?)""",
            (
                event_type,
                __import__("json").dumps(before, sort_keys=True),
                __import__("json").dumps(after, sort_keys=True),
            ),
        )
        conn.commit()
        return int(cursor.lastrowid)


def test_compact_rss_metadata_audit_only_touches_rss_sync_snapshots(temp_db):
    import json

    before = {"published_description": "old", "large_unchanged": "x" * 5000}
    after = {"published_description": "new", "large_unchanged": "x" * 5000}
    rss_id = _insert_audit_event(
        temp_db.db_path, event_type="rss_metadata_synced", before=before, after=after
    )
    other_id = _insert_audit_event(
        temp_db.db_path, event_type="status_changed", before=before, after=after
    )

    preview = compact_rss_metadata_sync_audit(temp_db.db_path, apply=False)
    assert preview["compactable"] == 1
    assert preview["saved_bytes"] > 0
    with sqlite3.connect(str(temp_db.db_path)) as conn:
        unchanged = conn.execute(
            "SELECT length(before_json) FROM audit_events WHERE id = ?", (rss_id,)
        ).fetchone()[0]
    assert unchanged > 1000

    applied = compact_rss_metadata_sync_audit(temp_db.db_path, apply=True)
    assert applied["compactable"] == 1
    with sqlite3.connect(str(temp_db.db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rss = dict(conn.execute("SELECT * FROM audit_events WHERE id = ?", (rss_id,)).fetchone())
        other = dict(conn.execute("SELECT * FROM audit_events WHERE id = ?", (other_id,)).fetchone())
    assert json.loads(rss["before_json"]) == {"published_description": "old"}
    assert json.loads(rss["after_json"]) == {"published_description": "new"}
    assert "large_unchanged" not in rss["before_json"]
    assert len(other["before_json"]) > 1000
    assert compact_rss_metadata_sync_audit(temp_db.db_path, apply=True)["compactable"] == 0


def test_prune_automation_runs_recovers_stale_and_prunes_noisy_email_history(temp_db):
    import json
    from datetime import datetime, timedelta, timezone

    old = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    stale = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
    recent = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(str(temp_db.db_path)) as conn:
        conn.execute(
            "INSERT INTO automation_runs (automation_type, status, started_at) VALUES ('email_outbox', 'completed', ?)",
            (old,),
        )
        conn.execute(
            "INSERT INTO automation_runs (automation_type, status, started_at) VALUES ('email_outbox', 'completed', ?)",
            (recent,),
        )
        conn.execute(
            "INSERT INTO automation_runs (automation_type, status, started_at) VALUES ('email_outbox', 'running', ?)",
            (stale,),
        )
        conn.execute(
            "INSERT INTO automation_runs (automation_type, status, started_at) VALUES ('partner_engine', 'completed', ?)",
            (old,),
        )
        conn.commit()

    preview = prune_automation_runs(
        temp_db.db_path, retention_days=7, stale_hours=24, apply=False
    )
    assert preview["prunable_rows"] == 1
    assert preview["stale_running_found"] == 1
    assert preview["deleted_rows"] == 0

    applied = prune_automation_runs(
        temp_db.db_path, retention_days=7, stale_hours=24, apply=True
    )
    assert applied["deleted_rows"] == 1
    assert applied["stale_running_recovered"] == 1
    with sqlite3.connect(str(temp_db.db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute("SELECT * FROM automation_runs ORDER BY id")]
    assert len(rows) == 3
    stale = next(row for row in rows if row["status"] == "failed")
    assert "Stale running automation" in json.loads(stale["details_json"])["reason"]
    assert any(row["automation_type"] == "partner_engine" for row in rows)


def test_vacuum_and_wal_keep_database_healthy(temp_db):
    temp_db.insert_guest({"full_name": "Maintenance Person", "email": "maintenance@example.com"})

    vacuum = vacuum_database(temp_db.db_path)
    assert vacuum["status"] == "ok"
    assert vacuum["quick_check"] == ["ok"]
    wal = enable_wal_mode(temp_db.db_path)
    assert wal["status"] == "ok"
    with sqlite3.connect(str(temp_db.db_path)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
