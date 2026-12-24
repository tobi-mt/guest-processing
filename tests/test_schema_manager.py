"""Migration ledger and schema evolution tests."""

import sqlite3

import pytest

from guest_database_manager.schema_manager import SchemaManager


def _versions(path):
    with sqlite3.connect(path) as conn:
        return [row[0] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


def test_migrations_apply_to_empty_database_and_are_idempotent(tmp_path):
    db_path = tmp_path / "empty.db"

    SchemaManager.create_tables(str(db_path))
    SchemaManager.create_tables(str(db_path))

    assert _versions(db_path) == list(range(1, 82))
    with sqlite3.connect(db_path) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        guest_columns = {row[1] for row in conn.execute("PRAGMA table_info(guests)")}
        episode_columns = {row[1] for row in conn.execute("PRAGMA table_info(episodes)")}
        interview_columns = {row[1] for row in conn.execute("PRAGMA table_info(interviews)")}
        availability_columns = {row[1] for row in conn.execute("PRAGMA table_info(booking_availability)")}
        platform_columns = {row[1] for row in conn.execute("PRAGMA table_info(podcast_platform_registry)")}
        platform_count = conn.execute("SELECT COUNT(*) FROM podcast_platform_registry").fetchone()[0]
    assert {
        "guest_applications",
        "audit_events",
        "schema_migrations",
        "calendar_reconciliation_proposals",
        "recommendation_feedback",
        "guest_ai_analyses",
        "recommendation_policies",
        "recommendation_observations",
        "recommendation_outcomes",
        "recommendation_evaluations",
        "recommendation_deployments",
        "recommendation_learning_settings",
        "recommendation_learning_runs",
        "interview_reschedule_proposals",
        "growth_metric_observations",
        "growth_experiments",
        "governance_policy_versions",
        "episode_readiness_checks",
        "governance_exceptions",
        "analytics_oauth_connections",
        "analytics_oauth_states",
        "dashboard_accounts",
        "dashboard_account_recovery_tokens",
        "dashboard_account_events",
        "guest_ai_artifacts",
        "guest_communication_contacts",
        "podcast_platform_registry",
        "analytics_job_leases",
        "social_audience_snapshots",
        "social_post_engagement",
        "youtube_video_attribution",
        "social_clips",
        "social_clip_posts",
        "social_accounts",
        "social_ingest_events",
        "social_time_slots",
        "social_provider_apps",
        "growth_loops",
        "growth_signals",
        "growth_loop_runs",
        "growth_decisions",
        "newsletter_suppressions",
        "newsletter_imports",
        "newsletter_campaigns",
        "newsletter_campaign_recipients",
        "newsletter_automation_settings",
        "newsletter_issues",
        "newsletter_email_events",
        "newsletter_webhook_events",
        "newsletter_automation_locks",
        "newsletter_delivery_events",
        "amplification_post_deliveries",
        "social_clip_post_deliveries",
        "social_clip_delivery_metrics",
    } <= tables
    assert {"distribution_mode", "analytics_mode", "directory_source"} <= platform_columns
    assert platform_count == 37
    assert {"normalized_name", "normalized_email", "row_version", "identity_status", "owner", "marketing_opt_in"} <= guest_columns
    assert {
        "working_title",
        "published_title",
        "transcript_source_id",
        "transcript_synced_at",
        "transcript_match_method",
        "transcript_match_score",
        "transcript_content_hash",
        "transcript_source_version",
        "transcript_source_approved_at",
        "content_class",
        "format_type",
        "primary_pillar",
        "secondary_pillar",
        "governance_version",
        "governance_exception_reason",
        "published_description",
        "public_episode_url",
        "audio_enclosure_url",
        "rss_duration_seconds",
        "rss_artwork_url",
        "rss_season_number",
        "rss_episode_number",
        "rss_feed_position",
        "rss_metadata_synced_at",
    } <= episode_columns
    assert "content_class" not in interview_columns
    assert "guest_timezone" in interview_columns
    assert "conflict_buffer_minutes" in availability_columns


def test_account_event_repair_migration_restores_missing_table(tmp_path):
    db_path = tmp_path / "account-events-repair.db"
    SchemaManager.create_tables(str(db_path))
    with sqlite3.connect(db_path) as conn:
        conn.execute("DROP TABLE dashboard_account_events")
        for column in (
            "mfa_last_counter",
            "mfa_pending_secret_ciphertext",
            "mfa_secret_ciphertext",
            "mfa_enabled",
            "password_changed_at",
            "must_set_password",
        ):
            conn.execute(f"ALTER TABLE dashboard_accounts DROP COLUMN {column}")
        conn.execute("DELETE FROM schema_migrations WHERE version = 36")

    SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        account_columns = {row[1] for row in conn.execute("PRAGMA table_info(dashboard_accounts)")}
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'dashboard_account_events'"
        ).fetchone()
        index = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_dashboard_account_events'"
        ).fetchone()
    assert table == ("dashboard_account_events",)
    assert index == ("idx_dashboard_account_events",)
    assert {
        "must_set_password",
        "password_changed_at",
        "mfa_enabled",
        "mfa_secret_ciphertext",
        "mfa_pending_secret_ciphertext",
        "mfa_last_counter",
    } <= account_columns
    assert 36 in _versions(db_path)


def test_shadow_learning_migration_rolls_back_ddl_on_failure(monkeypatch, tmp_path):
    db_path = tmp_path / "shadow-rollback.db"
    original = SchemaManager._migration_028_shadow_learning_operations

    def fail_after_ddl(conn):
        original(conn)
        raise RuntimeError("stop after shadow learning DDL")

    monkeypatch.setattr(SchemaManager, "_migration_028_shadow_learning_operations", fail_after_ddl)
    with pytest.raises(RuntimeError, match="shadow learning DDL"):
        SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert "recommendation_learning_runs" not in tables
    assert 28 not in versions


def test_transcript_automation_migration_rolls_back_on_failure(monkeypatch, tmp_path):
    db_path = tmp_path / "transcript-automation-rollback.db"
    SchemaManager.create_tables(str(db_path))
    with sqlite3.connect(db_path) as conn:
        conn.execute("DROP INDEX IF EXISTS idx_episodes_transcript_source")
        for column in (
            "transcript_source_approved_at",
            "transcript_source_version",
            "transcript_content_hash",
        ):
            conn.execute(f"ALTER TABLE episodes DROP COLUMN {column}")
        conn.execute("DELETE FROM schema_migrations WHERE version = 40")

    original = SchemaManager._migration_040_transcript_automation_governance

    def fail_after_ddl(conn):
        original(conn)
        raise RuntimeError("stop after transcript automation DDL")

    monkeypatch.setattr(SchemaManager, "_migration_040_transcript_automation_governance", fail_after_ddl)
    with pytest.raises(RuntimeError, match="transcript automation DDL"):
        SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(episodes)")}
        index = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_episodes_transcript_source'"
        ).fetchone()
    assert "transcript_content_hash" not in columns
    assert index is None
    assert 40 not in _versions(db_path)


def test_migrations_backfill_representative_legacy_guest(tmp_path):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """CREATE TABLE guests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                full_name TEXT,
                email TEXT,
                is_processed BOOLEAN DEFAULT 0,
                date_added TIMESTAMP,
                date_processed TIMESTAMP,
                original_file_name TEXT,
                original_data TEXT
            )"""
        )
        conn.execute(
            "INSERT INTO guests (name, full_name, email, original_file_name, original_data) VALUES (?, ?, ?, ?, ?)",
            ("Legacy Person", "Legacy Person", " Legacy@Example.com ", "legacy.csv", '{"source":"legacy"}'),
        )

    SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        application = conn.execute(
            "SELECT source, payload_json, status FROM guest_applications WHERE guest_id = 1"
        ).fetchone()
        identity = conn.execute("SELECT normalized_name, normalized_email FROM guests WHERE id = 1").fetchone()
    assert application == ("legacy.csv", '{"source":"legacy"}', "submitted")
    assert identity == ("legacy person", "legacy@example.com")


def test_title_provenance_migration_backfills_existing_episode_title(tmp_path):
    db_path = tmp_path / "version-eight.db"
    SchemaManager.create_tables(str(db_path))
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO episodes (guest_name, episode_title) VALUES (?, ?)",
            ("Legacy Guest", "Legacy Editorial Title"),
        )
        conn.execute("UPDATE episodes SET working_title = NULL")
        conn.execute("DELETE FROM schema_migrations WHERE version = 9")

    SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        title = conn.execute(
            "SELECT episode_title, working_title, published_title FROM episodes"
        ).fetchone()
    assert title == ("Legacy Editorial Title", "Legacy Editorial Title", None)
    assert 9 in _versions(db_path)


def test_failed_migration_rolls_back_its_schema_and_ledger(monkeypatch, tmp_path):
    db_path = tmp_path / "rollback.db"

    def fail_after_write(conn):
        conn.execute("CREATE TABLE should_rollback (id INTEGER PRIMARY KEY)")
        raise RuntimeError("migration failed")

    monkeypatch.setattr(SchemaManager, "_migration_002_domain_history", fail_after_write)

    with pytest.raises(RuntimeError, match="migration failed"):
        SchemaManager.create_tables(str(db_path))

    assert _versions(db_path) == [1]
    with sqlite3.connect(db_path) as conn:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'should_rollback'"
        ).fetchone()
    assert table is None


def test_recommendation_learning_migration_rolls_back_all_ddl(monkeypatch, tmp_path):
    db_path = tmp_path / "migration-seventeen.db"
    SchemaManager.create_tables(str(db_path))
    learning_tables = (
        "recommendation_policies",
        "recommendation_observations",
        "recommendation_outcomes",
        "recommendation_evaluations",
        "recommendation_deployments",
        "recommendation_learning_settings",
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version = 17")
        for table in learning_tables:
            conn.execute(f"DROP TABLE {table}")

    original = SchemaManager._migration_017_recommendation_learning

    def fail_after_all_ddl(conn):
        original(conn)
        raise RuntimeError("migration 17 failed")

    monkeypatch.setattr(SchemaManager, "_migration_017_recommendation_learning", fail_after_all_ddl)
    with pytest.raises(RuntimeError, match="migration 17 failed"):
        SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not set(learning_tables) & tables
    assert 17 not in _versions(db_path)


def test_growth_intelligence_migration_rolls_back_all_ddl(monkeypatch, tmp_path):
    db_path = tmp_path / "migration-twenty-three.db"
    SchemaManager.create_tables(str(db_path))
    growth_tables = ("growth_metric_observations", "growth_experiments")
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version = 23")
        for table in growth_tables:
            conn.execute(f"DROP TABLE {table}")

    original = SchemaManager._migration_023_growth_intelligence

    def fail_after_all_ddl(conn):
        original(conn)
        raise RuntimeError("migration 23 failed")

    monkeypatch.setattr(SchemaManager, "_migration_023_growth_intelligence", fail_after_all_ddl)
    with pytest.raises(RuntimeError, match="migration 23 failed"):
        SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not set(growth_tables) & tables
    assert 23 not in _versions(db_path)


def test_growth_evidence_integrity_migration_rolls_back_rebuild(monkeypatch, tmp_path):
    db_path = tmp_path / "migration-twenty-four.db"
    SchemaManager.create_tables(str(db_path))
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version = 24")
        before_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'growth_metric_observations'"
        ).fetchone()[0]

    original = SchemaManager._migration_024_growth_evidence_integrity

    def fail_after_rebuild(conn):
        original(conn)
        raise RuntimeError("migration 24 failed")

    monkeypatch.setattr(SchemaManager, "_migration_024_growth_evidence_integrity", fail_after_rebuild)
    with pytest.raises(RuntimeError, match="migration 24 failed"):
        SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        after_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'growth_metric_observations'"
        ).fetchone()[0]
        temporary_table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'growth_metric_observations_v24'"
        ).fetchone()
    assert after_sql == before_sql
    assert temporary_table is None
    assert 24 not in _versions(db_path)


def test_legacy_orphan_repair_preserves_records_and_clears_foreign_key_violations(monkeypatch, tmp_path):
    db_path = tmp_path / "migration-twenty-five.db"
    original = SchemaManager._migration_025_repair_legacy_orphan_references
    monkeypatch.setattr(SchemaManager, "_migration_025_repair_legacy_orphan_references", lambda conn: None)
    SchemaManager.create_tables(str(db_path))
    monkeypatch.setattr(SchemaManager, "_migration_025_repair_legacy_orphan_references", original)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DELETE FROM schema_migrations WHERE version = 25")
        conn.execute(
            "INSERT INTO interviews (id, guest_id, guest_name, scheduled_for) VALUES (18, 999, 'Legacy Guest', '2026-05-21')"
        )
        conn.execute(
            "INSERT INTO episodes (id, interview_id, guest_name) VALUES (531, '', 'Legacy Episode Guest')"
        )
        conn.execute(
            """INSERT INTO reminder_log
               (id, interview_id, reminder_type, sent_to, status)
               VALUES (2, 777, 'weekly_confirmation', 'legacy@example.test', 'sent')"""
        )

    SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT guest_id FROM interviews WHERE id = 18").fetchone()[0] is None
        assert conn.execute("SELECT interview_id FROM episodes WHERE id = 531").fetchone()[0] is None
        assert conn.execute(
            "SELECT interview_id, orphaned_interview_id, status FROM reminder_log WHERE id = 2"
        ).fetchone() == (None, 777, "sent")
        event = conn.execute(
            "SELECT event_type, source FROM audit_events WHERE entity_id = 'migration-25'"
        ).fetchone()
    assert event == ("legacy_orphan_references_repaired", "schema_migration")
    assert 25 in _versions(db_path)


def test_validation_triggers_reject_invalid_external_statuses(tmp_path):
    db_path = tmp_path / "validated.db"
    SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn, pytest.raises(sqlite3.IntegrityError, match="invalid interviews.status"):
        conn.execute(
            "INSERT INTO interviews (guest_name, scheduled_for, status) VALUES ('Invalid', '2026-08-10', 'maybe')"
        )


def test_identity_trigger_normalizes_writes_outside_repository(tmp_path):
    db_path = tmp_path / "identity.db"
    SchemaManager.create_tables(str(db_path))

    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO guests (name, full_name, email) VALUES (' Name ', ' Full Name ', ' EMAIL@Example.com ')")
        identity = conn.execute("SELECT normalized_name, normalized_email FROM guests").fetchone()

    assert identity == ("full name", "email@example.com")
