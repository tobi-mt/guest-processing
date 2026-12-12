"""Tests for read-only integrity and recovery verification."""

import sqlite3

from guest_database_manager.maintenance import (
    build_integrity_report,
    build_sqlite_scale_report,
    is_database_ready,
    prune_pre_deploy_backups,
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
