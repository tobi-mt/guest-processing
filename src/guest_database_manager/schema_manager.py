"""Database schema management utilities."""

import hashlib
import json
import secrets
import sqlite3
import logging
from typing import Callable, List, Tuple

from guest_database_manager.db_connection import connect_database

logger = logging.getLogger(__name__)


class SchemaManager:
    """Manages database schema creation and migrations."""
    
    # Core table schema
    CREATE_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS guests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            
            -- Basic Info
            name TEXT NOT NULL,
            full_name TEXT,
            email TEXT,
            website TEXT,
            social_media_handles TEXT,
            
            -- Professional Background
            background TEXT,
            profession TEXT,
            motivation TEXT,
            life_experiences TEXT,
            
            -- Values & Philosophy
            core_values TEXT,
            faith_practice TEXT,
            beliefs_align TEXT,
            favorite_quote TEXT,
            
            -- Discussion Topics
            passionate_topics TEXT,
            message_takeaway TEXT,
            podcast_experience TEXT,
            additional_info TEXT,
            
            -- Engagement
            following_us TEXT,
            following_status TEXT,
            marketing_opt_in BOOLEAN NOT NULL DEFAULT 0,
            
            -- System fields
            is_processed BOOLEAN DEFAULT 0,
            email_status TEXT,
            email_sent_at TIMESTAMP,
            skip_reason TEXT,
            date_added TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            date_processed TIMESTAMP,
            updated_at TIMESTAMP,
            
            -- Metadata
            original_file_name TEXT,
            original_data TEXT,
            guest_research TEXT,
            guest_research_updated_at TIMESTAMP,
            booking_token TEXT,
            booking_token_created_at TIMESTAMP,
            booking_override TEXT,
            
            UNIQUE(name, email, full_name)
        )
    """

    CREATE_INTERVIEWS_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS interviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guest_id INTEGER,
            guest_name TEXT NOT NULL,
            guest_email TEXT,
            calendar_event_id TEXT UNIQUE,
            calendar_source TEXT,
            event_updated_at TIMESTAMP,
            last_synced_at TIMESTAMP,
            reschedule_token TEXT,
            reschedule_token_created_at TIMESTAMP,
            title TEXT,
            scheduled_for TIMESTAMP NOT NULL,
            timezone TEXT DEFAULT 'Europe/Berlin',
            guest_timezone TEXT,
            join_url TEXT,
            status TEXT DEFAULT 'scheduled',
            confirmation_status TEXT DEFAULT 'pending',
            reminder_status TEXT DEFAULT 'not_scheduled',
            reminder_sent_at TIMESTAMP,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (guest_id) REFERENCES guests(id) ON DELETE SET NULL
        )
    """

    CREATE_EPISODES_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guest_id INTEGER,
            interview_id INTEGER,
            guest_name TEXT NOT NULL,
            guest_email TEXT,
            website TEXT,
            episode_title TEXT,
            working_title TEXT,
            published_title TEXT,
            topic TEXT,
            category TEXT,
            interview_date TIMESTAMP,
            recording_date TIMESTAMP,
            release_date TIMESTAMP,
            release_status TEXT DEFAULT 'unplanned',
            production_status TEXT DEFAULT 'idea',
            promotion_status TEXT DEFAULT 'unknown',
            priority_score REAL DEFAULT 0,
            recommendation_reason TEXT,
            legacy_episode_number TEXT,
            riverside_status TEXT,
            source_file_name TEXT,
            source_type TEXT,
            show_notes_url TEXT,
            release_files_url TEXT,
            transcript_text TEXT,
            transcript_source_id TEXT,
            transcript_synced_at TIMESTAMP,
            transcript_match_method TEXT,
            transcript_match_score INTEGER,
            transcript_content_hash TEXT,
            transcript_source_version TEXT,
            transcript_source_approved_at TIMESTAMP,
            outreach_plan TEXT,
            ai_monthly_angle_state TEXT,
            ai_monthly_angle_theme TEXT,
            notes TEXT,
            content_class TEXT NOT NULL DEFAULT 'unclassified',
            format_type TEXT,
            primary_pillar TEXT,
            secondary_pillar TEXT,
            governance_version TEXT,
            governance_exception_reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (guest_id) REFERENCES guests(id) ON DELETE SET NULL,
            FOREIGN KEY (interview_id) REFERENCES interviews(id) ON DELETE SET NULL
        )
    """

    CREATE_REMINDER_LOG_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS reminder_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            interview_id INTEGER NOT NULL,
            reminder_type TEXT NOT NULL,
            sent_to TEXT NOT NULL,
            provider TEXT,
            status TEXT NOT NULL,
            sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            notes TEXT,
            FOREIGN KEY (interview_id) REFERENCES interviews(id) ON DELETE CASCADE
        )
    """

    CREATE_EMAIL_OUTBOX_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS email_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            interview_id INTEGER,
            email_type TEXT NOT NULL,
            sent_to TEXT NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            attachments_json TEXT,
            provider TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            next_attempt_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_error TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            sent_at TIMESTAMP,
            FOREIGN KEY (interview_id) REFERENCES interviews(id) ON DELETE CASCADE
        )
    """

    CREATE_RESCHEDULE_PROPOSALS_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS interview_reschedule_proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            interview_id INTEGER NOT NULL,
            mode TEXT NOT NULL CHECK (mode IN ('open_calendar', 'specific', 'alternatives')),
            timezone TEXT NOT NULL,
            options_json TEXT NOT NULL DEFAULT '[]',
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'sent' CHECK (status IN ('sent', 'accepted', 'superseded', 'expired')),
            created_by TEXT NOT NULL DEFAULT 'operator',
            sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (interview_id) REFERENCES interviews(id) ON DELETE CASCADE
        )
    """

    CREATE_MIGRATIONS_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """

    CREATE_APPLICATIONS_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS guest_applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guest_id INTEGER NOT NULL,
            source TEXT NOT NULL DEFAULT 'unknown',
            submitted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'submitted'
                CHECK (status IN ('submitted', 'triage', 'needs_information', 'accepted', 'declined', 'withdrawn')),
            decision_reason TEXT,
            decided_at TIMESTAMP,
            row_version INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (guest_id) REFERENCES guests(id) ON DELETE CASCADE
        )
    """

    CREATE_AUDIT_EVENTS_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL DEFAULT 'system',
            source TEXT NOT NULL DEFAULT 'application',
            reason TEXT,
            correlation_id TEXT,
            before_json TEXT,
            after_json TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """
    
    # Columns that might need to be added to existing databases
    OPTIONAL_COLUMNS: List[Tuple[str, str]] = [
        ("email_status", "TEXT"),
        ("email_sent_at", "TIMESTAMP"),
        ("skip_reason", "TEXT"),
        ("updated_at", "TIMESTAMP"),
        ("following_us", "TEXT"),
        ("social_media_handles", "TEXT"),
        ("passionate_topics", "TEXT"),
        ("message_takeaway", "TEXT"),
        ("podcast_experience", "TEXT"),
        ("additional_info", "TEXT"),
        ("original_file_name", "TEXT"),
        ("original_data", "TEXT"),
        ("guest_research", "TEXT"),
        ("guest_research_updated_at", "TIMESTAMP"),
        ("booking_token", "TEXT"),
        ("booking_token_created_at", "TIMESTAMP"),
        ("booking_override", "TEXT"),
    ]

    INTERVIEW_OPTIONAL_COLUMNS: List[Tuple[str, str]] = [
        ("calendar_source", "TEXT"),
        ("event_updated_at", "TIMESTAMP"),
        ("last_synced_at", "TIMESTAMP"),
        ("reschedule_token", "TEXT"),
        ("reschedule_token_created_at", "TIMESTAMP"),
    ]

    EPISODE_OPTIONAL_COLUMNS: List[Tuple[str, str]] = [
        ("website", "TEXT"),
        ("promotion_status", "TEXT"),
        ("legacy_episode_number", "TEXT"),
        ("riverside_status", "TEXT"),
        ("source_file_name", "TEXT"),
        ("source_type", "TEXT"),
        ("show_notes_url", "TEXT"),
        ("release_files_url", "TEXT"),
        ("transcript_text", "TEXT"),
        ("working_title", "TEXT"),
        ("published_title", "TEXT"),
        ("transcript_source_id", "TEXT"),
        ("transcript_synced_at", "TIMESTAMP"),
        ("transcript_match_method", "TEXT"),
        ("transcript_match_score", "INTEGER"),
        ("transcript_content_hash", "TEXT"),
        ("transcript_source_version", "TEXT"),
        ("transcript_source_approved_at", "TIMESTAMP"),
        ("outreach_plan", "TEXT"),
        ("ai_monthly_angle_state", "TEXT"),
        ("ai_monthly_angle_theme", "TEXT"),
    ]
    
    @staticmethod
    def create_tables(db_path: str) -> None:
        """
        Create tables if they don't exist.
        
        Args:
            db_path: Path to the database file
        """
        with connect_database(db_path) as conn:
            conn.execute(SchemaManager.CREATE_TABLE_SQL)
            conn.execute(SchemaManager.CREATE_INTERVIEWS_TABLE_SQL)
            conn.execute(SchemaManager.CREATE_EPISODES_TABLE_SQL)
            conn.execute(SchemaManager.CREATE_REMINDER_LOG_TABLE_SQL)
            conn.execute(SchemaManager.CREATE_EMAIL_OUTBOX_TABLE_SQL)
            conn.commit()
            SchemaManager._run_migrations(conn)

    @staticmethod
    def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
        return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    @staticmethod
    def _add_column_if_missing(conn: sqlite3.Connection, table: str, name: str, declaration: str) -> None:
        if name in SchemaManager._column_names(conn, table):
            return
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        logger.info("Added %s.%s", table, name)

    @staticmethod
    def _migration_001_optional_columns(conn: sqlite3.Connection) -> None:
        SchemaManager._add_optional_columns(conn)

    @staticmethod
    def _migration_002_domain_history(conn: sqlite3.Connection) -> None:
        conn.execute(SchemaManager.CREATE_APPLICATIONS_TABLE_SQL)
        conn.execute(SchemaManager.CREATE_AUDIT_EVENTS_TABLE_SQL)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_applications_guest_submitted ON guest_applications(guest_id, submitted_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_entity_created ON audit_events(entity_type, entity_id, created_at DESC)")
        conn.execute(
            """
            INSERT INTO guest_applications (guest_id, source, submitted_at, payload_json, status, decision_reason, decided_at)
            SELECT g.id,
                   COALESCE(NULLIF(TRIM(g.original_file_name), ''), 'legacy_guest_record'),
                   COALESCE(g.date_added, CURRENT_TIMESTAMP),
                   COALESCE(NULLIF(TRIM(g.original_data), ''), '{}'),
                   CASE LOWER(TRIM(COALESCE(g.email_status, '')))
                     WHEN 'accepted' THEN 'accepted'
                     WHEN 'declined' THEN 'declined'
                     WHEN 'rejected' THEN 'declined'
                     ELSE 'submitted'
                   END,
                   g.skip_reason,
                   g.date_processed
            FROM guests g
            WHERE NOT EXISTS (SELECT 1 FROM guest_applications a WHERE a.guest_id = g.id)
            """
        )

    @staticmethod
    def _migration_003_identity_and_concurrency(conn: sqlite3.Connection) -> None:
        for table in ("guests", "interviews", "episodes", "email_outbox"):
            SchemaManager._add_column_if_missing(conn, table, "row_version", "INTEGER NOT NULL DEFAULT 1")
        SchemaManager._add_column_if_missing(conn, "guests", "normalized_name", "TEXT NOT NULL DEFAULT ''")
        SchemaManager._add_column_if_missing(conn, "guests", "normalized_email", "TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "UPDATE guests SET normalized_name = LOWER(TRIM(COALESCE(full_name, name, ''))), "
            "normalized_email = LOWER(TRIM(COALESCE(email, '')))"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_guests_normalized_name ON guests(normalized_name)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_guests_normalized_email ON guests(normalized_email) WHERE normalized_email <> ''")

    @staticmethod
    def _migration_004_validation_triggers(conn: sqlite3.Connection) -> None:
        validations = (
            ("interviews", "status", ("scheduled", "completed", "cancelled", "no_show")),
            ("interviews", "confirmation_status", ("pending", "confirmed", "declined", "reschedule_requested")),
            ("episodes", "release_status", ("unplanned", "scheduled", "released", "archived")),
            ("episodes", "production_status", ("idea", "recorded", "editing", "ready", "released", "archived")),
            ("episodes", "promotion_status", ("unknown", "needs_assets", "ready", "released", "archived")),
            ("email_outbox", "status", ("pending", "sending", "retrying", "sent", "failed", "dead_letter", "cancelled")),
        )
        for table, column, values in validations:
            allowed = ", ".join(f"'{value}'" for value in values)
            for operation in ("INSERT", "UPDATE"):
                trigger = f"validate_{table}_{column}_{operation.lower()}"
                conn.execute(
                    f"""CREATE TRIGGER IF NOT EXISTS {trigger}
                        BEFORE {operation} ON {table}
                        WHEN LOWER(TRIM(COALESCE(NEW.{column}, ''))) NOT IN ({allowed})
                        BEGIN SELECT RAISE(ABORT, 'invalid {table}.{column}'); END"""
                )
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS normalize_guest_identity_insert
               AFTER INSERT ON guests
               BEGIN
                 UPDATE guests SET
                   normalized_name = LOWER(TRIM(COALESCE(NEW.full_name, NEW.name, ''))),
                   normalized_email = LOWER(TRIM(COALESCE(NEW.email, '')))
                 WHERE id = NEW.id;
               END"""
        )

    @staticmethod
    def _migration_005_reliable_outbox(conn: sqlite3.Connection) -> None:
        for name, declaration in (
            ("idempotency_key", "TEXT"),
            ("correlation_id", "TEXT"),
            ("lease_owner", "TEXT"),
            ("lease_until", "TIMESTAMP"),
            ("dead_letter_at", "TIMESTAMP"),
        ):
            SchemaManager._add_column_if_missing(conn, "email_outbox", name, declaration)
        conn.execute("UPDATE email_outbox SET idempotency_key = 'legacy:' || id WHERE idempotency_key IS NULL")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_email_outbox_idempotency ON email_outbox(idempotency_key)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_email_outbox_due ON email_outbox(status, next_attempt_at, lease_until)"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS email_outbox_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                outbox_id INTEGER NOT NULL,
                attempt_number INTEGER NOT NULL,
                worker_id TEXT,
                status TEXT NOT NULL,
                provider TEXT,
                error TEXT,
                started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                finished_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (outbox_id) REFERENCES email_outbox(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS automation_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                automation_type TEXT NOT NULL,
                correlation_id TEXT,
                worker_id TEXT,
                status TEXT NOT NULL,
                checked_count INTEGER NOT NULL DEFAULT 0,
                succeeded_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                details_json TEXT,
                started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                finished_at TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS normalize_guest_identity_update
               AFTER UPDATE OF name, full_name, email ON guests
               BEGIN
                 UPDATE guests SET
                   normalized_name = LOWER(TRIM(COALESCE(NEW.full_name, NEW.name, ''))),
                   normalized_email = LOWER(TRIM(COALESCE(NEW.email, '')))
                 WHERE id = NEW.id;
               END"""
        )

    @staticmethod
    def _migration_006_identity_and_calendar_governance(conn: sqlite3.Connection) -> None:
        SchemaManager._add_column_if_missing(conn, "guests", "identity_status", "TEXT NOT NULL DEFAULT 'active'")
        SchemaManager._add_column_if_missing(conn, "guests", "merged_into_guest_id", "INTEGER")
        for table in ("guests", "guest_applications", "interviews", "episodes"):
            SchemaManager._add_column_if_missing(conn, table, "owner", "TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_guests_identity_status ON guests(identity_status, normalized_email, normalized_name)"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS calendar_reconciliation_proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                calendar_event_id TEXT NOT NULL,
                interview_id INTEGER,
                action TEXT NOT NULL CHECK (action IN ('create', 'update', 'cancel', 'unlink', 'no_change')),
                status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'applied', 'dismissed', 'superseded', 'failed')),
                before_json TEXT,
                after_json TEXT NOT NULL,
                reason TEXT,
                correlation_id TEXT NOT NULL,
                row_version INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TIMESTAMP,
                applied_at TIMESTAMP,
                FOREIGN KEY (interview_id) REFERENCES interviews(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_calendar_proposals_status ON calendar_reconciliation_proposals(status, created_at DESC)"
        )
        for operation in ("INSERT", "UPDATE"):
            conn.execute(
                f"""CREATE TRIGGER IF NOT EXISTS validate_guests_identity_status_{operation.lower()}
                    BEFORE {operation} ON guests
                    WHEN LOWER(TRIM(COALESCE(NEW.identity_status, ''))) NOT IN ('active', 'merged', 'review')
                 BEGIN SELECT RAISE(ABORT, 'invalid guests.identity_status'); END"""
            )

    @staticmethod
    def _migration_007_editorial_dispositions(conn: sqlite3.Connection) -> None:
        SchemaManager._add_column_if_missing(
            conn, "episodes", "editorial_disposition", "TEXT NOT NULL DEFAULT 'active'"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodes_disposition ON episodes(editorial_disposition, release_status)"
        )
        for operation in ("INSERT", "UPDATE"):
            conn.execute(
                f"""CREATE TRIGGER IF NOT EXISTS validate_episodes_disposition_{operation.lower()}
                    BEFORE {operation} ON episodes
                    WHEN LOWER(TRIM(COALESCE(NEW.editorial_disposition, ''))) NOT IN ('active', 'hold', 'archive', 'retire')
                    BEGIN SELECT RAISE(ABORT, 'invalid episodes.editorial_disposition'); END"""
            )

    @staticmethod
    def _migration_008_release_baseline(conn: sqlite3.Connection) -> None:
        SchemaManager._add_column_if_missing(conn, "episodes", "original_planned_release_date", "TIMESTAMP")

    @staticmethod
    def _migration_009_episode_title_provenance(conn: sqlite3.Connection) -> None:
        """Preserve editorial and published titles plus transcript match provenance."""
        for name, declaration in (
            ("working_title", "TEXT"),
            ("published_title", "TEXT"),
            ("transcript_source_id", "TEXT"),
            ("transcript_synced_at", "TIMESTAMP"),
            ("transcript_match_method", "TEXT"),
            ("transcript_match_score", "INTEGER"),
        ):
            SchemaManager._add_column_if_missing(conn, "episodes", name, declaration)
        conn.execute(
            "UPDATE episodes SET working_title = episode_title "
            "WHERE TRIM(COALESCE(working_title, '')) = '' AND TRIM(COALESCE(episode_title, '')) <> ''"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodes_release_calendar "
            "ON episodes(release_status, release_date, id)"
        )

    @staticmethod
    def _migration_010_recommendation_feedback(conn: sqlite3.Connection) -> None:
        """Persist reversible human decisions about scheduling recommendations."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS recommendation_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL,
                action TEXT NOT NULL CHECK(action IN ('rejected', 'restored')),
                reason TEXT,
                actor TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'scheduling_intelligence',
                recommendation_version TEXT,
                recommendation_snapshot TEXT,
                correlation_id TEXT,
                idempotency_key TEXT NOT NULL UNIQUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            )"""
        )

    @staticmethod
    def _migration_011_booking_availability(conn: sqlite3.Connection) -> None:
        """Persist operator-controlled default booking availability."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS booking_availability (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                timezone TEXT NOT NULL,
                weekdays_json TEXT NOT NULL,
                slot_times_json TEXT NOT NULL,
                days_ahead INTEGER NOT NULL,
                min_notice_hours INTEGER NOT NULL,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_by TEXT NOT NULL DEFAULT 'system'
            )"""
        )

    @staticmethod
    def _migration_012_booking_blackouts(conn: sqlite3.Connection) -> None:
        SchemaManager._add_column_if_missing(conn, "booking_availability", "blackouts_json", "TEXT NOT NULL DEFAULT '[]'")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_recommendation_feedback_episode_latest "
            "ON recommendation_feedback(episode_id, id DESC)"
        )

    @staticmethod
    def _migration_038_booking_conflict_buffer(conn: sqlite3.Connection) -> None:
        """Persist the operator-controlled calendar conflict buffer."""
        SchemaManager._add_column_if_missing(
            conn, "booking_availability", "conflict_buffer_minutes", "INTEGER NOT NULL DEFAULT 30"
        )

    @staticmethod
    def _migration_039_rss_public_metadata(conn: sqlite3.Connection) -> None:
        """Store public RSS metadata separately from editorial episode fields."""
        feed_columns = (
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("duration_seconds", "INTEGER"),
            ("artwork_url", "TEXT NOT NULL DEFAULT ''"),
            ("season_number", "INTEGER"),
            ("episode_number", "INTEGER"),
            ("feed_position", "INTEGER NOT NULL DEFAULT 0"),
        )
        for name, definition in feed_columns:
            SchemaManager._add_column_if_missing(conn, "rss_feed_items", name, definition)
        episode_columns = (
            ("published_description", "TEXT"),
            ("public_episode_url", "TEXT"),
            ("audio_enclosure_url", "TEXT"),
            ("rss_duration_seconds", "INTEGER"),
            ("rss_artwork_url", "TEXT"),
            ("rss_season_number", "INTEGER"),
            ("rss_episode_number", "INTEGER"),
            ("rss_feed_position", "INTEGER"),
            ("rss_metadata_synced_at", "TIMESTAMP"),
        )
        for name, definition in episode_columns:
            SchemaManager._add_column_if_missing(conn, "episodes", name, definition)

    @staticmethod
    def _migration_013_ai_analysis_cache(conn: sqlite3.Connection) -> None:
        """Persist completed AI analyses separately from source research data."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS guest_ai_analyses (
                guest_id INTEGER PRIMARY KEY,
                analysis_json TEXT NOT NULL,
                input_fingerprint TEXT NOT NULL,
                model TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (guest_id) REFERENCES guests(id) ON DELETE CASCADE
            )"""
        )

    @staticmethod
    def _migration_014_partner_intelligence(conn: sqlite3.Connection) -> None:
        """Create the isolated, review-first partner intelligence data boundary."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_prospects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                organisation_name TEXT NOT NULL,
                website TEXT,
                contact_name TEXT,
                contact_email TEXT,
                partner_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'research'
                    CHECK (status IN ('research', 'draft', 'approved', 'rejected', 'contacted', 'responded', 'booked', 'suppressed')),
                research_summary TEXT NOT NULL DEFAULT '',
                fit_score INTEGER NOT NULL DEFAULT 0 CHECK (fit_score BETWEEN 0 AND 100),
                score_json TEXT NOT NULL DEFAULT '{}',
                row_version INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_evidence (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                source_url TEXT NOT NULL,
                source_title TEXT NOT NULL,
                published_at TEXT,
                collected_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                fact_text TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                UNIQUE(prospect_id, source_url, source_hash),
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_pitch_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                version INTEGER NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                evidence_ids_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'rejected', 'retired')),
                generated_by TEXT NOT NULL DEFAULT 'system',
                review_reason TEXT,
                approved_by TEXT,
                approved_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(prospect_id, version),
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_outreach_outcomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                pitch_draft_id INTEGER,
                outcome TEXT NOT NULL CHECK (outcome IN ('handed_off', 'contacted', 'replied', 'meeting', 'booked', 'declined', 'opted_out')),
                notes TEXT,
                actor TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE,
                FOREIGN KEY (pitch_draft_id) REFERENCES partner_pitch_drafts(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_suppressions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                normalized_contact TEXT NOT NULL UNIQUE,
                reason TEXT NOT NULL,
                actor TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_partner_prospects_status ON partner_prospects(status, fit_score DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_partner_evidence_prospect ON partner_evidence(prospect_id, collected_at DESC)")

    @staticmethod
    def _migration_016_partner_contact_research(conn: sqlite3.Connection) -> None:
        """Store source-backed contact context separately from organisation evidence."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_contact_research (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                contact_name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                source_title TEXT NOT NULL,
                fact_text TEXT NOT NULL,
                collected_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                source_hash TEXT NOT NULL,
                UNIQUE(prospect_id, contact_name, source_url, source_hash),
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE
            )"""
        )

    @staticmethod
    def _migration_018_partner_automation(conn: sqlite3.Connection) -> None:
        """Add explainable strategy, editable drafts, and outbox handoff metadata."""
        SchemaManager._add_column_if_missing(conn, "partner_prospects", "confidence", "TEXT NOT NULL DEFAULT 'low'")
        SchemaManager._add_column_if_missing(conn, "partner_prospects", "strategy_json", "TEXT NOT NULL DEFAULT '{}'")
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "angle_title", "TEXT NOT NULL DEFAULT ''")
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "updated_at", "TIMESTAMP")
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "outbox_id", "INTEGER")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_contact_candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                contact_name TEXT NOT NULL DEFAULT '',
                contact_email TEXT NOT NULL DEFAULT '',
                role_title TEXT NOT NULL DEFAULT '',
                confidence TEXT NOT NULL CHECK (confidence IN ('low', 'medium', 'high')),
                source_url TEXT NOT NULL,
                evidence_text TEXT NOT NULL,
                selected_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(prospect_id, contact_email, source_url),
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE
            )"""
        )

    @staticmethod
    def _migration_019_apollo_partner_enrichment(conn: sqlite3.Connection) -> None:
        """Retain provider provenance without exposing provider credentials."""
        SchemaManager._add_column_if_missing(conn, "partner_contact_candidates", "provider", "TEXT NOT NULL DEFAULT 'public_web'")
        SchemaManager._add_column_if_missing(conn, "partner_contact_candidates", "provider_record_id", "TEXT NOT NULL DEFAULT ''")
        SchemaManager._add_column_if_missing(conn, "partner_contact_candidates", "verification_status", "TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_partner_contact_research_prospect ON partner_contact_research(prospect_id, collected_at DESC)")

    @staticmethod
    def _migration_020_partner_pitch_studio(conn: sqlite3.Connection) -> None:
        """Track pitch intent, selection, and variant performance."""
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "template_id", "TEXT NOT NULL DEFAULT 'editorial_conversation'")
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "tone", "TEXT NOT NULL DEFAULT 'warm'")
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "objective", "TEXT NOT NULL DEFAULT ''")
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "angle_rationale", "TEXT NOT NULL DEFAULT ''")
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "selected_at", "TIMESTAMP")
        SchemaManager._add_column_if_missing(conn, "partner_pitch_drafts", "selected_by", "TEXT")

    @staticmethod
    def _migration_021_partner_source_intelligence(conn: sqlite3.Connection) -> None:
        """Track normalized free-source evidence and provider coverage."""
        SchemaManager._add_column_if_missing(conn, "partner_evidence", "provider", "TEXT NOT NULL DEFAULT 'manual'")
        SchemaManager._add_column_if_missing(conn, "partner_evidence", "evidence_type", "TEXT NOT NULL DEFAULT 'organisation_fact'")
        SchemaManager._add_column_if_missing(conn, "partner_evidence", "confidence", "TEXT NOT NULL DEFAULT 'medium'")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_enrichment_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                provider TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('completed', 'empty', 'failed', 'skipped')),
                result_count INTEGER NOT NULL DEFAULT 0,
                error_code TEXT NOT NULL DEFAULT '',
                started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(prospect_id, provider, started_at),
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_partner_enrichment_runs_prospect ON partner_enrichment_runs(prospect_id, started_at DESC)")

    @staticmethod
    def _migration_017_recommendation_learning(conn: sqlite3.Connection) -> None:
        """Create the governed, append-only recommendation learning subsystem."""
        schema_sql = """
            CREATE TABLE IF NOT EXISTS recommendation_policies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version TEXT NOT NULL UNIQUE,
                parent_version TEXT,
                status TEXT NOT NULL CHECK(status IN ('draft', 'approved', 'active', 'retired', 'rejected')),
                weights_json TEXT NOT NULL,
                training_summary_json TEXT NOT NULL DEFAULT '{}',
                created_by TEXT NOT NULL,
                approved_by TEXT,
                approval_reason TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                approved_at TIMESTAMP,
                row_version INTEGER NOT NULL DEFAULT 1
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_recommendation_policy_active
                ON recommendation_policies(status) WHERE status = 'active';
            CREATE TABLE IF NOT EXISTS recommendation_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL,
                policy_version TEXT NOT NULL,
                feature_schema_version TEXT NOT NULL,
                features_json TEXT NOT NULL,
                score REAL NOT NULL,
                rank INTEGER,
                recommendation_snapshot TEXT NOT NULL,
                correlation_id TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(episode_id, policy_version, correlation_id),
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS recommendation_outcomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL,
                observation_id INTEGER,
                outcome_type TEXT NOT NULL CHECK(outcome_type IN ('accepted', 'rejected', 'booked', 'released', 'delayed', 'cancelled', 'performance')),
                value REAL NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                actor TEXT NOT NULL,
                source TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                occurred_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE,
                FOREIGN KEY (observation_id) REFERENCES recommendation_observations(id) ON DELETE SET NULL
            );
            CREATE TABLE IF NOT EXISTS recommendation_evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_version TEXT NOT NULL,
                champion_version TEXT NOT NULL,
                sample_count INTEGER NOT NULL,
                baseline_metric REAL NOT NULL,
                candidate_metric REAL NOT NULL,
                uplift REAL NOT NULL,
                guardrails_json TEXT NOT NULL,
                report_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('passed', 'failed', 'insufficient_data')),
                created_by TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS recommendation_deployments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                policy_version TEXT NOT NULL,
                previous_version TEXT,
                action TEXT NOT NULL CHECK(action IN ('activated', 'rolled_back', 'auto_activated')),
                actor TEXT NOT NULL,
                reason TEXT NOT NULL,
                evaluation_id INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS recommendation_learning_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                automation_enabled INTEGER NOT NULL DEFAULT 0 CHECK(automation_enabled IN (0, 1)),
                kill_switch INTEGER NOT NULL DEFAULT 1 CHECK(kill_switch IN (0, 1)),
                min_samples INTEGER NOT NULL DEFAULT 30,
                min_uplift REAL NOT NULL DEFAULT 0.03,
                max_weight_change REAL NOT NULL DEFAULT 0.25,
                updated_by TEXT NOT NULL DEFAULT 'system',
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_recommendation_observations_episode
                ON recommendation_observations(episode_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_recommendation_outcomes_episode
                ON recommendation_outcomes(episode_id, occurred_at DESC);
            """
        # sqlite3.Connection.executescript() implicitly commits any pending
        # transaction. Execute each DDL statement separately so the migration
        # runner's BEGIN IMMEDIATE/rollback boundary remains authoritative.
        for statement in schema_sql.split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute(
            """INSERT OR IGNORE INTO recommendation_policies
               (version, status, weights_json, training_summary_json, created_by, approved_by, approval_reason, approved_at)
               VALUES ('release-planner-v1', 'active', '{}', '{"mode":"rules_baseline"}',
                       'system', 'system', 'Initial governed baseline', CURRENT_TIMESTAMP)"""
        )
        conn.execute("INSERT OR IGNORE INTO recommendation_learning_settings (id) VALUES (1)")

    @staticmethod
    def _migration_015_marketing_opt_in(conn: sqlite3.Connection) -> None:
        """Add an explicit, safe-by-default newsletter consent flag."""
        SchemaManager._add_column_if_missing(conn, "guests", "marketing_opt_in", "BOOLEAN NOT NULL DEFAULT 0")

    @staticmethod
    def _migration_022_reschedule_proposals(conn: sqlite3.Connection) -> None:
        """Persist the exact structured alternatives included in reschedule emails."""
        conn.execute(SchemaManager.CREATE_RESCHEDULE_PROPOSALS_TABLE_SQL)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_reschedule_proposals_interview "
            "ON interview_reschedule_proposals(interview_id, sent_at DESC)"
        )

    @staticmethod
    def _migration_023_growth_intelligence(conn: sqlite3.Connection) -> None:
        """Create append-only, source-backed growth evidence and experiments."""
        statements = (
            """CREATE TABLE IF NOT EXISTS growth_metric_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER,
                provider TEXT NOT NULL,
                metric_name TEXT NOT NULL,
                metric_value REAL NOT NULL CHECK(metric_value >= 0),
                unit TEXT NOT NULL,
                traffic_scope TEXT NOT NULL DEFAULT 'all'
                    CHECK(traffic_scope IN ('organic', 'paid', 'all', 'unknown')),
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                source_reference TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                observation_key TEXT NOT NULL UNIQUE,
                idempotency_key TEXT NOT NULL UNIQUE,
                actor TEXT NOT NULL,
                correlation_id TEXT NOT NULL DEFAULT '',
                imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE RESTRICT,
                CHECK(period_end >= period_start)
            )""",
            """CREATE INDEX IF NOT EXISTS idx_growth_metrics_episode_period
                ON growth_metric_observations(episode_id, period_end DESC)""",
            """CREATE INDEX IF NOT EXISTS idx_growth_metrics_provider_metric
                ON growth_metric_observations(provider, metric_name, period_end DESC)""",
            """CREATE TRIGGER IF NOT EXISTS trg_growth_observations_immutable_update
            BEFORE UPDATE ON growth_metric_observations
            BEGIN
                SELECT RAISE(ABORT, 'growth observations are immutable');
            END""",
            """CREATE TRIGGER IF NOT EXISTS trg_growth_observations_immutable_delete
            BEFORE DELETE ON growth_metric_observations
            BEGIN
                SELECT RAISE(ABORT, 'growth observations are immutable');
            END""",
            """CREATE TABLE IF NOT EXISTS growth_experiments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                hypothesis TEXT NOT NULL,
                primary_metric TEXT NOT NULL,
                control_label TEXT NOT NULL,
                treatment_label TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft'
                    CHECK(status IN ('draft', 'running', 'completed', 'cancelled')),
                starts_on TEXT,
                ends_on TEXT,
                decision TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL,
                correlation_id TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CHECK(ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on)
            )""",
        )
        for statement in statements:
            conn.execute(statement)

    @staticmethod
    def _migration_024_growth_evidence_integrity(conn: sqlite3.Connection) -> None:
        """Upgrade early growth tables without losing already imported evidence."""
        conn.execute("DROP VIEW IF EXISTS current_growth_metric_observations")
        conn.execute(
            """CREATE TABLE growth_metric_observations_v24 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER,
                provider TEXT NOT NULL,
                metric_name TEXT NOT NULL,
                metric_value REAL NOT NULL CHECK(metric_value >= 0),
                unit TEXT NOT NULL,
                traffic_scope TEXT NOT NULL DEFAULT 'all'
                    CHECK(traffic_scope IN ('organic', 'paid', 'all', 'unknown')),
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                source_reference TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                observation_key TEXT NOT NULL UNIQUE,
                idempotency_key TEXT NOT NULL UNIQUE,
                actor TEXT NOT NULL,
                correlation_id TEXT NOT NULL DEFAULT '',
                imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE RESTRICT,
                CHECK(period_end >= period_start)
            )"""
        )
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM growth_metric_observations ORDER BY id"
        ).fetchall()
        logical_keys: dict[str, int] = {}
        for row in rows:
            fingerprint = json.dumps(
                [
                    row["episode_id"],
                    row["provider"],
                    row["metric_name"],
                    row["traffic_scope"],
                    row["period_start"],
                    row["period_end"],
                ],
                separators=(",", ":"),
            )
            observation_key = hashlib.sha256(fingerprint.encode()).hexdigest()
            if observation_key in logical_keys:
                raise sqlite3.IntegrityError(
                    "duplicate logical growth observations require review before migration "
                    f"(rows {logical_keys[observation_key]} and {row['id']})"
                )
            logical_keys[observation_key] = int(row["id"])
            conn.execute(
                """INSERT INTO growth_metric_observations_v24
                    (id, episode_id, provider, metric_name, metric_value, unit, traffic_scope,
                     period_start, period_end, source_reference, source_hash, observation_key,
                     idempotency_key, actor, correlation_id, imported_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    row["id"], row["episode_id"], row["provider"], row["metric_name"],
                    row["metric_value"], row["unit"], row["traffic_scope"],
                    row["period_start"], row["period_end"], row["source_reference"],
                    row["source_hash"], observation_key, row["idempotency_key"],
                    row["actor"], row["correlation_id"], row["imported_at"],
                ),
            )
        conn.execute("DROP TABLE growth_metric_observations")
        conn.execute("ALTER TABLE growth_metric_observations_v24 RENAME TO growth_metric_observations")
        conn.execute("CREATE INDEX idx_growth_metrics_episode_period ON growth_metric_observations(episode_id, period_end DESC)")
        conn.execute("CREATE INDEX idx_growth_metrics_provider_metric ON growth_metric_observations(provider, metric_name, period_end DESC)")
        conn.execute("""CREATE TRIGGER trg_growth_observations_immutable_update BEFORE UPDATE ON growth_metric_observations BEGIN SELECT RAISE(ABORT, 'growth observations are immutable'); END""")
        conn.execute("""CREATE TRIGGER trg_growth_observations_immutable_delete BEFORE DELETE ON growth_metric_observations BEGIN SELECT RAISE(ABORT, 'growth observations are immutable'); END""")

    @staticmethod
    def _migration_025_repair_legacy_orphan_references(conn: sqlite3.Connection) -> None:
        """Repair legacy foreign keys without deleting operational evidence."""
        orphan_interview_ids = [
            int(row[0])
            for row in conn.execute(
                """SELECT i.id FROM interviews i
                   LEFT JOIN guests g ON g.id = i.guest_id
                   WHERE i.guest_id IS NOT NULL AND g.id IS NULL
                   ORDER BY i.id"""
            )
        ]
        empty_episode_link_ids = [
            int(row[0])
            for row in conn.execute(
                """SELECT id FROM episodes
                   WHERE typeof(interview_id) = 'text' AND TRIM(interview_id) = ''
                   ORDER BY id"""
            )
        ]
        orphan_reminder_ids = [
            int(row[0])
            for row in conn.execute(
                """SELECT r.id FROM reminder_log r
                   LEFT JOIN interviews i ON i.id = r.interview_id
                   WHERE r.interview_id IS NOT NULL AND i.id IS NULL
                   ORDER BY r.id"""
            )
        ]

        conn.execute(
            """UPDATE interviews SET guest_id = NULL, row_version = row_version + 1,
                                      updated_at = CURRENT_TIMESTAMP
               WHERE guest_id IS NOT NULL
                 AND NOT EXISTS (SELECT 1 FROM guests WHERE guests.id = interviews.guest_id)"""
        )

        conn.execute(
            """UPDATE episodes SET interview_id = NULL, row_version = row_version + 1,
                                    updated_at = CURRENT_TIMESTAMP
               WHERE typeof(interview_id) = 'text' AND TRIM(interview_id) = ''"""
        )

        conn.execute(
            """CREATE TABLE reminder_log_v25 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                interview_id INTEGER,
                orphaned_interview_id INTEGER,
                reminder_type TEXT NOT NULL,
                sent_to TEXT NOT NULL,
                provider TEXT,
                status TEXT NOT NULL,
                sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                notes TEXT,
                FOREIGN KEY (interview_id) REFERENCES interviews(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            """INSERT INTO reminder_log_v25
               (id, interview_id, orphaned_interview_id, reminder_type, sent_to,
                provider, status, sent_at, notes)
               SELECT r.id,
                      CASE WHEN i.id IS NOT NULL THEN r.interview_id ELSE NULL END,
                      CASE WHEN i.id IS NULL THEN r.interview_id ELSE NULL END,
                      r.reminder_type, r.sent_to, r.provider, r.status, r.sent_at, r.notes
               FROM reminder_log r
               LEFT JOIN interviews i ON i.id = r.interview_id"""
        )
        conn.execute("DROP TABLE reminder_log")
        conn.execute("ALTER TABLE reminder_log_v25 RENAME TO reminder_log")

        before = {
            "orphan_interview_ids": orphan_interview_ids,
            "empty_episode_interview_link_ids": empty_episode_link_ids,
            "orphan_reminder_ids": orphan_reminder_ids,
        }
        conn.execute(
            """INSERT INTO audit_events
               (entity_type, entity_id, event_type, actor, source, reason,
                correlation_id, before_json, after_json)
               VALUES ('database_integrity', 'migration-25', 'legacy_orphan_references_repaired',
                       'system', 'schema_migration',
                       'Preserved records while normalizing invalid legacy foreign-key values.',
                       'migration-25', ?, ?)""",
            (
                json.dumps(before, sort_keys=True),
                json.dumps(
                    {
                        "interview_guest_links_cleared": len(orphan_interview_ids),
                        "episode_interview_links_cleared": len(empty_episode_link_ids),
                        "reminder_links_preserved_as_provenance": len(orphan_reminder_ids),
                    },
                    sort_keys=True,
                ),
            ),
        )

    @staticmethod
    def _migration_026_episode_governance_metadata(conn: sqlite3.Connection) -> None:
        """Add governance fields without guessing classifications for legacy records."""
        columns = (
            ("content_class", "TEXT NOT NULL DEFAULT 'unclassified'"),
            ("primary_pillar", "TEXT"),
            ("secondary_pillar", "TEXT"),
            ("governance_version", "TEXT"),
            ("governance_exception_reason", "TEXT"),
        )
        for name, declaration in columns:
            SchemaManager._add_column_if_missing(conn, "episodes", name, declaration)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodes_governance_class "
            "ON episodes(content_class, primary_pillar)"
        )

    @staticmethod
    def _migration_040_transcript_automation_governance(conn: sqlite3.Connection) -> None:
        """Track approved transcript identities and immutable content provenance."""
        for name, declaration in (
            ("transcript_content_hash", "TEXT"),
            ("transcript_source_version", "TEXT"),
            ("transcript_source_approved_at", "TIMESTAMP"),
        ):
            SchemaManager._add_column_if_missing(conn, "episodes", name, declaration)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodes_transcript_source "
            "ON episodes(transcript_source_id, transcript_source_approved_at)"
        )

    @staticmethod
    def _migration_027_structured_governance_controls(conn: sqlite3.Connection) -> None:
        """Create auditable readiness and exception records without enabling automation."""
        SchemaManager._add_column_if_missing(conn, "episodes", "format_type", "TEXT")
        conn.execute(
            """CREATE TABLE governance_policy_versions (
                version TEXT PRIMARY KEY,
                status TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'retired')),
                effective_at TIMESTAMP,
                approved_at TIMESTAMP,
                source_digest TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE episode_readiness_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL,
                policy_version TEXT NOT NULL,
                rule_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'passed', 'failed', 'not_applicable')),
                evidence TEXT,
                checked_by TEXT,
                checked_at TIMESTAMP,
                row_version INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (episode_id, policy_version, rule_id),
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE,
                FOREIGN KEY (policy_version) REFERENCES governance_policy_versions(version)
            )"""
        )
        conn.execute(
            """CREATE TABLE governance_exceptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER,
                policy_version TEXT NOT NULL,
                rule_id TEXT NOT NULL,
                requested_by TEXT NOT NULL,
                approved_by TEXT,
                reason TEXT NOT NULL,
                risk_assessment TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'requested'
                    CHECK (status IN ('requested', 'approved', 'rejected', 'expired', 'revoked')),
                effective_from TIMESTAMP,
                expires_at TIMESTAMP,
                decided_at TIMESTAMP,
                row_version INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE,
                FOREIGN KEY (policy_version) REFERENCES governance_policy_versions(version)
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_readiness_episode_status ON episode_readiness_checks(episode_id, status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_governance_exceptions_episode_status ON governance_exceptions(episode_id, status)")
        for operation in ("INSERT", "UPDATE"):
            conn.execute(
                f"""CREATE TRIGGER validate_policy_approval_{operation.lower()}
                    BEFORE {operation} ON governance_policy_versions
                    WHEN NEW.status = 'approved' AND NEW.approved_at IS NULL
                    BEGIN SELECT RAISE(ABORT, 'approved policy requires approval timestamp'); END"""
            )

            conn.execute(
                f"""CREATE TRIGGER validate_readiness_evidence_{operation.lower()}
                    BEFORE {operation} ON episode_readiness_checks
                    WHEN NEW.status <> 'pending'
                     AND (TRIM(COALESCE(NEW.evidence, '')) = ''
                       OR TRIM(COALESCE(NEW.checked_by, '')) = ''
                       OR NEW.checked_at IS NULL)
                    BEGIN SELECT RAISE(ABORT, 'completed readiness check requires evidence, actor, and timestamp'); END"""
            )
            conn.execute(
                f"""CREATE TRIGGER validate_governance_exception_{operation.lower()}
                    BEFORE {operation} ON governance_exceptions
                    WHEN (NEW.status IN ('approved', 'rejected', 'revoked')
                          AND (TRIM(COALESCE(NEW.approved_by, '')) = '' OR NEW.decided_at IS NULL))
                       OR (NEW.status = 'approved'
                          AND (NEW.effective_from IS NULL OR NEW.expires_at IS NULL
                               OR datetime(NEW.expires_at) <= datetime(NEW.effective_from)))
                    BEGIN SELECT RAISE(ABORT, 'decided exception requires approver, decision time, and valid approval window'); END"""
            )

    @staticmethod
    def _migration_028_shadow_learning_operations(conn: sqlite3.Connection) -> None:
        """Track idempotent shadow-learning cycles without enabling policy promotion."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS recommendation_learning_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cycle_key TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL CHECK(status IN ('running', 'completed', 'insufficient_data', 'failed')),
                observations_recorded INTEGER NOT NULL DEFAULT 0,
                outcomes_linked INTEGER NOT NULL DEFAULT 0,
                evaluation_id INTEGER,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                details_json TEXT NOT NULL DEFAULT '{}',
                actor TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (evaluation_id) REFERENCES recommendation_evaluations(id)
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_recommendation_learning_runs_created "
            "ON recommendation_learning_runs(created_at DESC)"
        )

    @staticmethod
    def _migration_029_rss_release_reconciliation(conn: sqlite3.Connection) -> None:
        """Persist RSS provenance and reviewable release matches without lifecycle writes."""
        conn.execute(
            """CREATE TABLE rss_feed_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                feed_url TEXT NOT NULL,
                item_key TEXT NOT NULL,
                guid TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                normalized_title TEXT NOT NULL,
                published_at TIMESTAMP NOT NULL,
                link TEXT NOT NULL DEFAULT '',
                enclosure_url TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL,
                first_seen_at TIMESTAMP NOT NULL,
                last_seen_at TIMESTAMP NOT NULL,
                UNIQUE(feed_url, item_key)
            )"""
        )
        conn.execute(
            """CREATE TABLE rss_release_reconciliations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rss_item_id INTEGER NOT NULL UNIQUE,
                episode_id INTEGER,
                status TEXT NOT NULL CHECK(status IN ('auto_linked', 'review_required', 'unmatched', 'conflict')),
                match_method TEXT NOT NULL,
                confidence REAL NOT NULL CHECK(confidence >= 0 AND confidence <= 1),
                reason TEXT NOT NULL,
                evidence_json TEXT NOT NULL DEFAULT '{}',
                outcome_id INTEGER,
                actor TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(rss_item_id) REFERENCES rss_feed_items(id) ON DELETE CASCADE,
                FOREIGN KEY(episode_id) REFERENCES episodes(id) ON DELETE SET NULL,
                FOREIGN KEY(outcome_id) REFERENCES recommendation_outcomes(id) ON DELETE SET NULL
            )"""
        )
        conn.execute("CREATE INDEX idx_rss_reconciliations_status ON rss_release_reconciliations(status, updated_at DESC)")
        conn.execute(
            """CREATE TABLE rss_reconciliation_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                feed_url TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('completed', 'failed')),
                item_count INTEGER NOT NULL DEFAULT 0,
                auto_linked_count INTEGER NOT NULL DEFAULT 0,
                review_count INTEGER NOT NULL DEFAULT 0,
                unmatched_count INTEGER NOT NULL DEFAULT 0,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                error_code TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute("CREATE INDEX idx_rss_runs_created ON rss_reconciliation_runs(created_at DESC)")

    @staticmethod
    def _migration_030_podcast_source_monitoring(conn: sqlite3.Connection) -> None:
        """Track public source availability without treating it as private audience evidence."""
        conn.execute(
            """CREATE TABLE podcast_source_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_key TEXT NOT NULL,
                source_name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('available', 'unavailable')),
                evidence_json TEXT NOT NULL DEFAULT '{}',
                latency_ms INTEGER NOT NULL DEFAULT 0,
                error_code TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL,
                checked_at TIMESTAMP NOT NULL
            )"""
        )
        conn.execute("CREATE INDEX idx_podcast_source_checks_latest ON podcast_source_checks(source_key, checked_at DESC)")

    @staticmethod
    def _migration_031_analytics_oauth_connectors(conn: sqlite3.Connection) -> None:
        """Persist encrypted delegated access and retry-safe connector health."""
        conn.execute(
            """CREATE TABLE analytics_oauth_connections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL UNIQUE,
                account_subject TEXT NOT NULL DEFAULT '',
                account_email TEXT NOT NULL DEFAULT '',
                refresh_token_ciphertext TEXT NOT NULL DEFAULT '',
                scopes_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL CHECK(status IN ('connected', 'error', 'revoked', 'disconnected')),
                connected_at TIMESTAMP NOT NULL,
                last_sync_at TIMESTAMP,
                last_success_at TIMESTAMP,
                last_error_code TEXT NOT NULL DEFAULT '',
                last_error_at TIMESTAMP,
                next_retry_at TIMESTAMP,
                consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK(consecutive_failures >= 0),
                revoked_at TIMESTAMP,
                updated_at TIMESTAMP NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE analytics_oauth_states (
                state_hash TEXT PRIMARY KEY,
                actor TEXT NOT NULL,
                code_verifier_ciphertext TEXT NOT NULL,
                expires_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP NOT NULL,
                consumed_at TIMESTAMP
            )"""
        )
        conn.execute("CREATE INDEX idx_analytics_connections_retry ON analytics_oauth_connections(status, next_retry_at)")
        conn.execute("CREATE INDEX idx_analytics_states_expiry ON analytics_oauth_states(expires_at)")

    @staticmethod
    def _migration_032_multi_google_channels(conn: sqlite3.Connection) -> None:
        """Allow independent OAuth health and identity for multiple YouTube channels."""
        conn.execute("ALTER TABLE analytics_oauth_connections RENAME TO analytics_oauth_connections_legacy")
        conn.execute(
            """CREATE TABLE analytics_oauth_connections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL,
                account_subject TEXT NOT NULL DEFAULT '',
                account_email TEXT NOT NULL DEFAULT '',
                youtube_channel_id TEXT NOT NULL DEFAULT '',
                youtube_channel_title TEXT NOT NULL DEFAULT '',
                youtube_channel_thumbnail TEXT NOT NULL DEFAULT '',
                sync_ga4 INTEGER NOT NULL DEFAULT 0 CHECK(sync_ga4 IN (0, 1)),
                refresh_token_ciphertext TEXT NOT NULL DEFAULT '',
                scopes_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL CHECK(status IN ('connected', 'error', 'revoked', 'disconnected')),
                connected_at TIMESTAMP NOT NULL,
                last_sync_at TIMESTAMP,
                last_success_at TIMESTAMP,
                last_error_code TEXT NOT NULL DEFAULT '',
                last_error_at TIMESTAMP,
                next_retry_at TIMESTAMP,
                consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK(consecutive_failures >= 0),
                revoked_at TIMESTAMP,
                updated_at TIMESTAMP NOT NULL,
                UNIQUE(provider, youtube_channel_id)
            )"""
        )
        conn.execute(
            """INSERT INTO analytics_oauth_connections
               (id, provider, account_subject, account_email, refresh_token_ciphertext, scopes_json,
                status, connected_at, last_sync_at, last_success_at, last_error_code, last_error_at,
                next_retry_at, consecutive_failures, revoked_at, updated_at, sync_ga4)
               SELECT id, provider, account_subject, account_email, refresh_token_ciphertext, scopes_json,
                      status, connected_at, last_sync_at, last_success_at, last_error_code, last_error_at,
                      next_retry_at, consecutive_failures, revoked_at, updated_at, 1
               FROM analytics_oauth_connections_legacy"""
        )
        conn.execute("DROP TABLE analytics_oauth_connections_legacy")
        conn.execute("CREATE INDEX idx_analytics_connections_retry ON analytics_oauth_connections(status, next_retry_at)")
        conn.execute("CREATE INDEX idx_analytics_connections_subject ON analytics_oauth_connections(provider, account_subject)")

    @staticmethod
    def _migration_033_local_analytics_collectors(conn: sqlite3.Connection) -> None:
        """Track local browser collectors without persisting provider sessions in the cloud."""
        conn.execute(
            """CREATE TABLE analytics_browser_collectors (
                provider TEXT PRIMARY KEY CHECK(provider IN ('spotify', 'apple_podcasts')),
                enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1)),
                status TEXT NOT NULL DEFAULT 'disconnected'
                    CHECK(status IN ('disconnected', 'waiting', 'connected', 'error', 'reauth_required')),
                last_seen_at TIMESTAMP,
                last_sync_at TIMESTAMP,
                last_success_at TIMESTAMP,
                last_error_code TEXT NOT NULL DEFAULT '',
                last_error_at TIMESTAMP,
                consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK(consecutive_failures >= 0),
                updated_at TIMESTAMP NOT NULL
            )"""
        )

    @staticmethod
    def _migration_034_guest_facing_timezone(conn: sqlite3.Connection) -> None:
        """Keep guest-facing time rendering separate from calendar scheduling."""
        SchemaManager._add_column_if_missing(conn, "interviews", "guest_timezone", "TEXT")

    @staticmethod
    def _migration_035_dashboard_accounts(conn: sqlite3.Connection) -> None:
        """Persist dashboard identities and short-lived, one-time recovery credentials."""
        conn.execute(
            """CREATE TABLE dashboard_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                email TEXT COLLATE NOCASE UNIQUE,
                display_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL CHECK(role IN ('viewer', 'operator', 'admin', 'super_admin')),
                password_hash TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0, 1)),
                must_set_password INTEGER NOT NULL DEFAULT 0 CHECK(must_set_password IN (0, 1)),
                auth_version INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP NOT NULL,
                created_by TEXT NOT NULL,
                updated_at TIMESTAMP NOT NULL,
                updated_by TEXT NOT NULL,
                last_login_at TIMESTAMP
                ,password_changed_at TIMESTAMP
                ,mfa_enabled INTEGER NOT NULL DEFAULT 0 CHECK(mfa_enabled IN (0, 1))
                ,mfa_secret_ciphertext TEXT
                ,mfa_pending_secret_ciphertext TEXT
                ,mfa_last_counter INTEGER
            )"""
        )
        conn.execute(
            """CREATE TABLE dashboard_account_recovery_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                purpose TEXT NOT NULL CHECK(purpose IN ('invitation', 'recovery')),
                expires_at TIMESTAMP NOT NULL,
                used_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL,
                created_by TEXT NOT NULL,
                FOREIGN KEY(account_id) REFERENCES dashboard_accounts(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """CREATE TABLE dashboard_account_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL,
                correlation_id TEXT NOT NULL,
                detail_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP NOT NULL,
                FOREIGN KEY(account_id) REFERENCES dashboard_accounts(id) ON DELETE CASCADE
            )"""
        )
        conn.execute("CREATE INDEX idx_dashboard_recovery_expiry ON dashboard_account_recovery_tokens(expires_at, used_at)")
        conn.execute("CREATE INDEX idx_dashboard_account_events ON dashboard_account_events(account_id, created_at DESC)")

    @staticmethod
    def _migration_036_repair_dashboard_account_events(conn: sqlite3.Connection) -> None:
        """Repair incomplete account schemas whose migration ledger says they are current."""
        SchemaManager._add_column_if_missing(
            conn, "dashboard_accounts", "must_set_password", "INTEGER NOT NULL DEFAULT 0 CHECK(must_set_password IN (0, 1))"
        )
        SchemaManager._add_column_if_missing(conn, "dashboard_accounts", "password_changed_at", "TIMESTAMP")
        SchemaManager._add_column_if_missing(
            conn, "dashboard_accounts", "mfa_enabled", "INTEGER NOT NULL DEFAULT 0 CHECK(mfa_enabled IN (0, 1))"
        )
        SchemaManager._add_column_if_missing(conn, "dashboard_accounts", "mfa_secret_ciphertext", "TEXT")
        SchemaManager._add_column_if_missing(conn, "dashboard_accounts", "mfa_pending_secret_ciphertext", "TEXT")
        SchemaManager._add_column_if_missing(conn, "dashboard_accounts", "mfa_last_counter", "INTEGER")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS dashboard_account_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL,
                correlation_id TEXT NOT NULL,
                detail_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP NOT NULL,
                FOREIGN KEY(account_id) REFERENCES dashboard_accounts(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_dashboard_account_events "
            "ON dashboard_account_events(account_id, created_at DESC)"
        )

    @staticmethod
    def _migration_037_guest_ai_artifacts(conn: sqlite3.Connection) -> None:
        """Persist reusable, provenance-aware AI outputs for a guest."""
        conn.execute(
            """CREATE TABLE guest_ai_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guest_id INTEGER NOT NULL,
                artifact_type TEXT NOT NULL,
                title TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                input_fingerprint TEXT NOT NULL,
                settings_json TEXT NOT NULL DEFAULT '{}',
                model TEXT NOT NULL,
                created_by TEXT NOT NULL DEFAULT 'system',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (guest_id) REFERENCES guests(id) ON DELETE CASCADE,
                UNIQUE (guest_id, artifact_type, input_fingerprint, settings_json, model)
            )"""
        )
        conn.execute(
            "CREATE INDEX idx_guest_ai_artifacts_lookup "
            "ON guest_ai_artifacts(guest_id, artifact_type, updated_at DESC)"
        )

    @staticmethod
    def _migration_041_email_delivery_observability(conn: sqlite3.Connection) -> None:
        """Track provider acceptance separately from recipient-server delivery."""
        for name, declaration in (
            ("provider_message_id", "TEXT"),
            ("delivery_status", "TEXT NOT NULL DEFAULT 'queued'"),
            ("delivery_detail", "TEXT"),
            ("delivered_at", "TIMESTAMP"),
            ("last_event_at", "TIMESTAMP"),
            ("cc_json", "TEXT"),
        ):
            SchemaManager._add_column_if_missing(conn, "email_outbox", name, declaration)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_email_outbox_provider_message "
            "ON email_outbox(provider, provider_message_id)"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS email_delivery_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL,
                provider_event_id TEXT NOT NULL,
                provider_message_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                recipient TEXT,
                detail TEXT,
                event_at TIMESTAMP NOT NULL,
                received_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(provider, provider_event_id)
            )"""
        )

    @staticmethod
    def _migration_042_guest_communication_contacts(conn: sqlite3.Connection) -> None:
        """Preserve representatives independently from replaceable intake payloads."""
        conn.execute(
            """CREATE TABLE guest_communication_contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guest_id INTEGER NOT NULL,
                name TEXT,
                email TEXT NOT NULL COLLATE NOCASE,
                role TEXT NOT NULL DEFAULT 'representative',
                cc_policy TEXT NOT NULL DEFAULT 'coordination',
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                source TEXT NOT NULL DEFAULT 'agency_referral',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (guest_id) REFERENCES guests(id) ON DELETE CASCADE,
                UNIQUE (guest_id, email)
            )"""
        )
        conn.execute(
            "CREATE INDEX idx_guest_communication_contacts_active "
            "ON guest_communication_contacts(guest_id, is_active, role)"
        )
        rows = conn.execute(
            "SELECT id, email, original_data FROM guests WHERE original_file_name = 'Agency Referral'"
        ).fetchall()
        for guest_id, guest_email, raw_payload in rows:
            try:
                payload = json.loads(raw_payload or "{}")
            except (TypeError, ValueError):
                continue
            representative_email = str(payload.get("agency_email") or "").strip()
            if not representative_email or representative_email.casefold() == str(guest_email or "").strip().casefold():
                continue
            conn.execute(
                """INSERT OR IGNORE INTO guest_communication_contacts
                   (guest_id, name, email, role, cc_policy, source)
                   VALUES (?, ?, ?, 'representative', 'coordination', 'agency_referral_backfill')""",
                (guest_id, str(payload.get("agency_name") or "").strip() or None, representative_email),
            )

    @staticmethod
    def _migration_043_representatives_cc_all_guest_email(conn: sqlite3.Connection) -> None:
        """Expand representative CC policy from coordination-only to every guest email."""
        conn.execute(
            """UPDATE guest_communication_contacts
               SET cc_policy = 'all_guest_emails', updated_at = CURRENT_TIMESTAMP
               WHERE role = 'representative' AND cc_policy = 'coordination'"""
        )

    @staticmethod
    def _migration_044_podcast_reach_reliability(conn: sqlite3.Connection) -> None:
        """Version analytics evidence and persist discoverable podcast platforms."""
        conn.execute("DROP TRIGGER IF EXISTS trg_growth_observations_immutable_update")
        conn.execute("DROP TRIGGER IF EXISTS trg_growth_observations_immutable_delete")
        conn.execute("ALTER TABLE growth_metric_observations RENAME TO growth_metric_observations_legacy")
        conn.execute(
            """CREATE TABLE growth_metric_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER,
                provider TEXT NOT NULL,
                metric_name TEXT NOT NULL,
                metric_value REAL NOT NULL CHECK(metric_value >= 0),
                unit TEXT NOT NULL,
                traffic_scope TEXT NOT NULL DEFAULT 'all'
                    CHECK(traffic_scope IN ('organic', 'paid', 'all', 'unknown')),
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                source_reference TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                observation_key TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                revision INTEGER NOT NULL DEFAULT 1 CHECK(revision >= 1),
                supersedes_id INTEGER,
                source_class TEXT NOT NULL DEFAULT 'provider_native',
                overlap_group TEXT NOT NULL DEFAULT '',
                country_code TEXT NOT NULL DEFAULT '',
                city TEXT NOT NULL DEFAULT '',
                device_type TEXT NOT NULL DEFAULT '',
                app_name TEXT NOT NULL DEFAULT '',
                age_group TEXT NOT NULL DEFAULT '',
                gender TEXT NOT NULL DEFAULT '',
                traffic_source TEXT NOT NULL DEFAULT '',
                platform_content_id TEXT NOT NULL DEFAULT '',
                platform_content_title TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL,
                correlation_id TEXT NOT NULL DEFAULT '',
                imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE RESTRICT,
                FOREIGN KEY (supersedes_id) REFERENCES growth_metric_observations(id) ON DELETE RESTRICT,
                UNIQUE(observation_key, revision),
                CHECK(period_end >= period_start)
            )"""
        )
        conn.execute(
            """INSERT INTO growth_metric_observations
               (id, episode_id, provider, metric_name, metric_value, unit, traffic_scope,
                period_start, period_end, source_reference, source_hash, observation_key,
                idempotency_key, revision, source_class, actor, correlation_id, imported_at)
               SELECT id, episode_id, provider, metric_name, metric_value, unit, traffic_scope,
                      period_start, period_end, source_reference, source_hash, observation_key,
                      idempotency_key, 1,
                      CASE
                        WHEN provider IN ('podcast_host', 'spotify_for_creators', 'anchor')
                          THEN 'host_rss_delivery'
                        WHEN provider LIKE 'youtube%' THEN 'video_platform_consumption'
                        WHEN provider IN ('website', 'google_analytics', 'ga4') THEN 'website'
                        ELSE 'provider_native'
                      END,
                      actor, correlation_id, imported_at
               FROM growth_metric_observations_legacy"""
        )
        conn.execute("DROP TABLE growth_metric_observations_legacy")
        conn.execute(
            "CREATE INDEX idx_growth_metrics_episode_period "
            "ON growth_metric_observations(episode_id, period_end DESC)"
        )
        conn.execute(
            "CREATE INDEX idx_growth_metrics_provider_metric "
            "ON growth_metric_observations(provider, metric_name, period_end DESC)"
        )
        conn.execute(
            "CREATE INDEX idx_growth_metrics_current "
            "ON growth_metric_observations(observation_key, revision DESC)"
        )
        conn.execute(
            """CREATE VIEW current_growth_metric_observations AS
               SELECT observation.* FROM growth_metric_observations observation
               WHERE NOT EXISTS (
                   SELECT 1 FROM growth_metric_observations newer
                   WHERE newer.observation_key = observation.observation_key
                     AND newer.revision > observation.revision
               )"""
        )
        conn.execute(
            """CREATE TRIGGER trg_growth_observations_immutable_update
               BEFORE UPDATE ON growth_metric_observations
               BEGIN SELECT RAISE(ABORT, 'growth observations are immutable'); END"""
        )
        conn.execute(
            """CREATE TRIGGER trg_growth_observations_immutable_delete
               BEFORE DELETE ON growth_metric_observations
               BEGIN SELECT RAISE(ABORT, 'growth observations are immutable'); END"""
        )
        conn.execute(
            """CREATE TABLE podcast_platform_registry (
                platform_key TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('listening', 'video', 'rss', 'directory')),
                listing_url TEXT NOT NULL DEFAULT '',
                platform_show_id TEXT NOT NULL DEFAULT '',
                discovery_method TEXT NOT NULL,
                evidence_level TEXT NOT NULL
                    CHECK(evidence_level IN ('configured', 'catalog_inferred', 'verified')),
                status TEXT NOT NULL
                    CHECK(status IN ('pending', 'available', 'unavailable')),
                canonical_feed_url TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                first_seen_at TIMESTAMP NOT NULL,
                last_verified_at TIMESTAMP,
                last_error_code TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP NOT NULL
            )"""
        )
        platforms = (
            ("spotify", "Spotify", "listening", "https://open.spotify.com/show/0trwqguYCic32smqh3Ny60", "0trwqguYCic32smqh3Ny60", "configured_listing"),
            ("apple_podcasts", "Apple Podcasts", "listening", "https://podcasts.apple.com/podcast/mirror-talk/id1518394292", "1518394292", "configured_listing"),
            ("youtube", "YouTube", "video", "https://www.youtube.com/@mirrortalkpodcast", "", "configured_listing"),
            ("amazon_music", "Amazon Music", "listening", "https://music.amazon.com/podcasts/8996f709-4711-4d9f-8563-93b770bf42ae/mirror-talk-soulful-conversations", "8996f709-4711-4d9f-8563-93b770bf42ae", "configured_listing"),
            ("iheartradio", "iHeartRadio", "listening", "https://www.iheart.com/podcast/269-mirror-talk-soulful-conver-69159083/", "69159083", "configured_listing"),
            ("rss", "Open podcast apps", "rss", "https://anchor.fm/s/261b1464/podcast/rss", "", "canonical_feed"),
        )
        conn.executemany(
            """INSERT INTO podcast_platform_registry
               (platform_key, display_name, kind, listing_url, platform_show_id,
                discovery_method, evidence_level, status, canonical_feed_url,
                first_seen_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, 'configured', 'pending',
                       'https://anchor.fm/s/261b1464/podcast/rss', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
            platforms,
        )
        conn.execute(
            """CREATE TABLE analytics_job_leases (
                job_key TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                acquired_at TIMESTAMP NOT NULL,
                lease_until TIMESTAMP NOT NULL,
                updated_at TIMESTAMP NOT NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX idx_analytics_job_leases_expiry ON analytics_job_leases(lease_until)"
        )

    @staticmethod
    def _migration_045_expanded_podcast_distribution(conn: sqlite3.Connection) -> None:
        """Track direct listings, catalog listings, and RSS subscription targets separately."""
        SchemaManager._add_column_if_missing(
            conn, "podcast_platform_registry", "distribution_mode", "TEXT NOT NULL DEFAULT 'direct_listing'"
        )
        SchemaManager._add_column_if_missing(
            conn, "podcast_platform_registry", "analytics_mode", "TEXT NOT NULL DEFAULT 'host_rss_only'"
        )
        SchemaManager._add_column_if_missing(
            conn, "podcast_platform_registry", "directory_source", "TEXT NOT NULL DEFAULT ''"
        )
        feed = "https://anchor.fm/s/261b1464/podcast/rss"
        platforms = (
            ("deezer", "Deezer", "listening", "https://www.deezer.com/show/1425562", "1425562", "direct_listing", "host_rss_only", "official_listen_directory"),
            ("goodpods", "Goodpods", "listening", "https://goodpods.com/podcasts/mirror-talk-soulful-conversations-105972", "105972", "direct_listing", "host_rss_only", "official_listen_directory"),
            ("castbox", "Castbox", "listening", "https://castbox.fm/channel/Mirror-Talk%3A-Soulful-Conversations-id3003775", "3003775", "catalog_listing", "host_rss_only", "podnews"),
            ("castamatic", "Castamatic", "listening", "https://castamatic.com/guid/dfb3456c-241e-586b-ae2e-2d980c61d409", "dfb3456c-241e-586b-ae2e-2d980c61d409", "catalog_listing", "host_rss_only", "podnews"),
            ("ivoox", "iVoox", "listening", "https://www.ivoox.com/en/podcast-mirror-talk_sq_f1970999_1.html", "970999", "catalog_listing", "host_rss_only", "podnews"),
            ("listen_notes", "Listen Notes", "directory", "https://www.listennotes.com/podcasts/mirror-talk-soulful-conversations-tobi-QosfzaqghNB/", "QosfzaqghNB", "catalog_listing", "host_rss_only", "search_discovery"),
            ("metacast", "Metacast", "listening", "https://metacast.app/podcast/mirror-talk-soulful-conversations/8CbK5vz7", "8CbK5vz7", "catalog_listing", "host_rss_only", "podnews"),
            ("moon_fm", "Moon FM", "listening", "https://moon.fm/itunes/1518394292", "1518394292", "catalog_listing", "host_rss_only", "podnews"),
            ("overcast", "Overcast", "listening", "https://overcast.fm/itunes1518394292", "1518394292", "catalog_listing", "host_rss_only", "podnews"),
            ("pocket_casts", "Pocket Casts", "listening", "https://pocketcasts.com/podcast/mirror-talk-soulful-conversations/f1ef1f30-8fea-0138-ee62-0acc26574db2", "f1ef1f30-8fea-0138-ee62-0acc26574db2", "catalog_listing", "host_rss_only", "podnews"),
            ("podbean", "Podbean", "listening", "https://www.podbean.com/itunes/1518394292", "1518394292", "catalog_listing", "host_rss_only", "podnews"),
            ("podcast_addict", "Podcast Addict", "listening", "https://podcastaddict.com/podcast/mirror-talk-soulful-conversations/3022087", "3022087", "catalog_listing", "host_rss_only", "podnews"),
            ("podcast_guru", "Podcast Guru", "listening", "https://app.podcastguru.io/podcast/mirror-talk-soulful-conversations-9d7e994d524285f2e52019ab33c8a627", "9d7e994d524285f2e52019ab33c8a627", "catalog_listing", "host_rss_only", "podnews"),
            ("podcast_republic", "Podcast Republic", "listening", "https://www.podcastrepublic.net/podcast/1518394292", "1518394292", "catalog_listing", "host_rss_only", "podnews"),
            ("podchaser", "Podchaser", "directory", "https://www.podchaser.com/f/pod/1518394292", "1518394292", "catalog_listing", "host_rss_only", "podnews"),
            ("podcast_index", "Podcast Index", "directory", "https://podcastindex.org/podcast/296724", "296724", "catalog_listing", "host_rss_only", "podnews"),
            ("podlp", "PodLP", "listening", "https://link.podlp.app/1518394292", "1518394292", "catalog_listing", "host_rss_only", "podnews"),
            ("podverse", "Podverse", "listening", "https://podverse.fm/podcast/CVLOFzZ36g", "CVLOFzZ36g", "catalog_listing", "host_rss_only", "podnews"),
            ("antenna_pod", "AntennaPod", "listening", "https://antennapod.org/deeplink/subscribe/?url=https://anchor.fm/s/261b1464/podcast/rss", "", "rss_subscription", "host_rss_only", "podnews"),
            ("anytime_player", "Anytime Player", "listening", "https://anytimeplayer.app/subscribe?url=https://anchor.fm/s/261b1464/podcast/rss", "", "rss_subscription", "host_rss_only", "podnews"),
            ("castro", "Castro", "listening", "https://castro.fm/itunes/1518394292", "1518394292", "catalog_listing", "host_rss_only", "podnews"),
            ("curiocaster", "Curiocaster", "listening", "https://curiocaster.com/", "", "rss_subscription", "host_rss_only", "podnews"),
            ("great_pods", "Great Pods", "directory", "https://www.greatpods.co/podcasts?podcastIndexId=296724", "296724", "catalog_listing", "host_rss_only", "podnews"),
            ("player_fm", "Player FM", "listening", "https://player.fm/subscribe?id=https%3A%2F%2Fanchor.fm%2Fs%2F261b1464%2Fpodcast%2Frss", "", "rss_subscription", "host_rss_only", "podnews"),
            ("steno", "Steno.fm", "directory", "https://steno.fm/show/dfb3456c-241e-586b-ae2e-2d980c61d409", "dfb3456c-241e-586b-ae2e-2d980c61d409", "catalog_listing", "host_rss_only", "podnews"),
            ("subscribe_android", "Subscribe on Android", "directory", "https://www.subscribeonandroid.com/anchor.fm/s/261b1464/podcast/rss", "", "rss_subscription", "host_rss_only", "podnews"),
            ("subscribe_email", "Subscribe by Email", "directory", "https://www.subscribebyemail.com/anchor.fm/s/261b1464/podcast/rss", "", "rss_subscription", "host_rss_only", "podnews"),
            ("youtube_music_rss", "YouTube Music RSS", "listening", "https://music.youtube.com/library/podcasts?addrssfeed=aHR0cHM6Ly9hbmNob3IuZm0vcy8yNjFiMTQ2NC9wb2RjYXN0L3Jzcw%3D%3D", "", "rss_subscription", "host_rss_only", "podnews"),
            ("mirror_talk_web", "Mirror Talk Web Player", "listening", "https://mirrortalkpodcast.com/listen/", "", "direct_listing", "website_and_host_rss", "official_listen_directory"),
            ("podnews", "Podnews", "directory", "https://podnews.net/podcast/i4epq", "i4epq", "catalog_listing", "host_rss_only", "podnews"),
            ("truefans", "Truefans", "listening", "https://truefans.fm/", "", "expected_missing", "host_rss_only", "podnews"),
            ("luminary", "Luminary", "listening", "https://luminarypodcasts.com/", "", "expected_missing", "host_rss_only", "podnews"),
        )
        conn.executemany(
            """INSERT INTO podcast_platform_registry
               (platform_key, display_name, kind, listing_url, platform_show_id,
                discovery_method, evidence_level, status, canonical_feed_url,
                first_seen_at, last_error_code, updated_at,
                distribution_mode, analytics_mode, directory_source)
               VALUES (?, ?, ?, ?, ?, 'directory_discovery', 'catalog_inferred',
                       CASE WHEN ?='expected_missing' THEN 'unavailable' ELSE 'pending' END,
                       ?, CURRENT_TIMESTAMP,
                       CASE WHEN ?='expected_missing' THEN 'not_listed' ELSE '' END,
                       CURRENT_TIMESTAMP, ?, ?, ?)
               ON CONFLICT(platform_key) DO UPDATE SET
                 listing_url=CASE WHEN podcast_platform_registry.listing_url='' THEN excluded.listing_url ELSE podcast_platform_registry.listing_url END,
                 platform_show_id=CASE WHEN podcast_platform_registry.platform_show_id='' THEN excluded.platform_show_id ELSE podcast_platform_registry.platform_show_id END,
                 distribution_mode=excluded.distribution_mode,
                 analytics_mode=excluded.analytics_mode,
                 directory_source=excluded.directory_source,
                 updated_at=CURRENT_TIMESTAMP""",
            [
                (key, name, kind, url, show_id, distribution_mode, feed,
                 distribution_mode, distribution_mode, analytics_mode, directory_source)
                for key, name, kind, url, show_id, distribution_mode, analytics_mode, directory_source in platforms
            ],
        )
        conn.execute(
            """UPDATE podcast_platform_registry SET
                 distribution_mode=CASE platform_key
                   WHEN 'rss' THEN 'rss_subscription'
                   WHEN 'youtube' THEN 'direct_video'
                   ELSE 'direct_listing' END,
                 analytics_mode=CASE platform_key
                   WHEN 'spotify' THEN 'host_and_provider_export'
                   WHEN 'apple_podcasts' THEN 'provider_export'
                   WHEN 'youtube' THEN 'oauth_api'
                   ELSE 'host_rss_only' END,
                 directory_source=CASE platform_key
                   WHEN 'rss' THEN 'canonical_feed'
                   ELSE 'official_listen_directory' END
               WHERE platform_key IN ('spotify','apple_podcasts','youtube','amazon_music','iheartradio','rss')"""
        )

    @staticmethod
    def _migration_046_podcast_reach_release_hardening(conn: sqlite3.Connection) -> None:
        """Repair early migration-44 databases and guarantee the analytics leader lease."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS analytics_job_leases (
                job_key TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                acquired_at TIMESTAMP NOT NULL,
                lease_until TIMESTAMP NOT NULL,
                updated_at TIMESTAMP NOT NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_analytics_job_leases_expiry ON analytics_job_leases(lease_until)"
        )

    @staticmethod
    def _migration_047_rss_transcript_ingestion(conn: sqlite3.Connection) -> None:
        """Persist governed RSS transcript discovery, retries, and provenance."""
        for name, declaration in (
            ("transcript_sources_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("transcript_url", "TEXT NOT NULL DEFAULT ''"),
            ("transcript_type", "TEXT NOT NULL DEFAULT ''"),
            ("transcript_language", "TEXT NOT NULL DEFAULT ''"),
            ("transcript_status", "TEXT NOT NULL DEFAULT 'unavailable'"),
            ("transcript_attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("transcript_next_attempt_at", "TIMESTAMP"),
            ("transcript_last_error_code", "TEXT NOT NULL DEFAULT ''"),
            ("transcript_imported_at", "TIMESTAMP"),
            ("transcript_content_hash", "TEXT NOT NULL DEFAULT ''"),
        ):
            SchemaManager._add_column_if_missing(conn, "rss_feed_items", name, declaration)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rss_feed_transcript_retry "
            "ON rss_feed_items(transcript_status, transcript_next_attempt_at)"
        )

    @staticmethod
    def _migration_048_amplification_attribution(conn: sqlite3.Connection) -> None:
        """Persist first-party amplification clicks for channel attribution."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS amplification_clicks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                campaign TEXT NOT NULL,
                destination TEXT NOT NULL,
                referrer TEXT NOT NULL DEFAULT '',
                clicked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_amplification_clicks_campaign "
            "ON amplification_clicks(campaign, platform, clicked_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_amplification_clicks_episode "
            "ON amplification_clicks(episode_id, platform)"
        )

    @staticmethod
    def _migration_049_amplification_publish_queue(conn: sqlite3.Connection) -> None:
        """Persist the review-first amplification publishing queue."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS amplification_posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                campaign TEXT NOT NULL,
                text TEXT NOT NULL,
                tracked_link TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'queued'
                    CHECK(status IN ('queued', 'sending', 'sent', 'failed', 'cancelled')),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TIMESTAMP,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                sent_at TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_amplification_posts_due "
            "ON amplification_posts(status, next_attempt_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_amplification_posts_created "
            "ON amplification_posts(created_at, platform)"
        )

    @staticmethod
    def _migration_050_amplification_provider_reconciliation(conn: sqlite3.Connection) -> None:
        """Track the provider's post status and permalink separately from local queue state."""
        for name, declaration in (
            ("provider", "TEXT NOT NULL DEFAULT ''"),
            ("provider_status", "TEXT NOT NULL DEFAULT ''"),
            ("provider_post_id", "TEXT NOT NULL DEFAULT ''"),
            ("provider_permalink", "TEXT NOT NULL DEFAULT ''"),
        ):
            SchemaManager._add_column_if_missing(conn, "amplification_posts", name, declaration)

    @staticmethod
    def _migration_051_social_analytics(conn: sqlite3.Connection) -> None:
        """Store social-audience snapshots and retire the discontinued Luminary app."""
        conn.execute("DELETE FROM podcast_platform_registry WHERE platform_key = 'luminary'")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_audience_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                account TEXT NOT NULL DEFAULT '',
                snapshot_date TEXT NOT NULL,
                followers INTEGER,
                following INTEGER,
                posts INTEGER,
                impressions INTEGER,
                impressions_unique INTEGER,
                views INTEGER,
                views_unique INTEGER,
                likes INTEGER,
                comments INTEGER,
                shares INTEGER,
                saves INTEGER,
                source TEXT NOT NULL,
                error_code TEXT NOT NULL DEFAULT '',
                captured_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(platform, snapshot_date)
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_snapshots_date "
            "ON social_audience_snapshots(snapshot_date DESC)"
        )

    @staticmethod
    def _migration_052_social_post_engagement(conn: sqlite3.Connection) -> None:
        """Persist daily first-party engagement for every published social post."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_post_engagement (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                amplification_post_id INTEGER NOT NULL,
                episode_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                permalink TEXT NOT NULL DEFAULT '',
                platform_post_id TEXT NOT NULL DEFAULT '',
                captured_date TEXT NOT NULL,
                impressions INTEGER,
                views INTEGER,
                likes INTEGER,
                comments INTEGER,
                shares INTEGER,
                saves INTEGER,
                source TEXT NOT NULL,
                error_code TEXT NOT NULL DEFAULT '',
                captured_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(amplification_post_id, captured_date),
                FOREIGN KEY (amplification_post_id) REFERENCES amplification_posts(id) ON DELETE CASCADE,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_post_engagement_date "
            "ON social_post_engagement(captured_date DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_post_engagement_episode "
            "ON social_post_engagement(episode_id, captured_date DESC)"
        )

    @staticmethod
    def _migration_053_youtube_video_attribution(conn: sqlite3.Connection) -> None:
        """Map channel uploads to the episode released in the surrounding window."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS youtube_video_attribution (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                channel_title TEXT NOT NULL DEFAULT '',
                episode_id INTEGER,
                published_at TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                views INTEGER,
                likes INTEGER,
                comments INTEGER,
                matched_by TEXT NOT NULL DEFAULT 'release-window',
                captured_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_youtube_attribution_episode "
            "ON youtube_video_attribution(episode_id, published_at DESC)"
        )

    @staticmethod
    def _migration_062_social_copy_cache(conn: sqlite3.Connection) -> None:
        """Cache AI-refined social carousel copy per episode and source hash."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS episode_social_copy (
                episode_id INTEGER PRIMARY KEY,
                source_hash TEXT NOT NULL,
                copy_json TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            )"""
        )

    @staticmethod
    def _migration_063_growth_automation(conn: sqlite3.Connection) -> None:
        """Enable growth experiments, funnel attribution, outreach kits, and quota control."""
        for table, columns in (
            (
                "amplification_posts",
                (
                    ("experiment_arm", "TEXT NOT NULL DEFAULT ''"),
                    ("copy_arm", "TEXT NOT NULL DEFAULT ''"),
                    ("art_arm", "TEXT NOT NULL DEFAULT ''"),
                    ("timing_arm", "TEXT NOT NULL DEFAULT ''"),
                    ("scheduled_for", "TIMESTAMP"),
                ),
            ),
            (
                "amplification_clicks",
                (
                    ("visitor_hash", "TEXT NOT NULL DEFAULT ''"),
                    ("is_bot", "INTEGER NOT NULL DEFAULT 0"),
                    ("is_unique", "INTEGER NOT NULL DEFAULT 1"),
                ),
            ),
            ("social_clip_posts", (("provider", "TEXT NOT NULL DEFAULT ''"),)),
            ("social_post_engagement", (("impressions_unique", "INTEGER"),)),
        ):
            for name, declaration in columns:
                SchemaManager._add_column_if_missing(conn, table, name, declaration)

        conn.execute(
            """CREATE TABLE IF NOT EXISTS funnel_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                episode_id INTEGER,
                platform TEXT NOT NULL DEFAULT '',
                campaign TEXT NOT NULL DEFAULT '',
                target TEXT NOT NULL DEFAULT '',
                visitor_hash TEXT NOT NULL DEFAULT '',
                is_bot INTEGER NOT NULL DEFAULT 0,
                is_unique INTEGER NOT NULL DEFAULT 1,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_funnel_events_type "
            "ON funnel_events(event_type, created_at, platform)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_funnel_events_episode "
            "ON funnel_events(episode_id, event_type)"
        )

        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_subscribers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                normalized_email TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'listen-page',
                status TEXT NOT NULL DEFAULT 'subscribed'
                    CHECK(status IN ('subscribed', 'unsubscribed')),
                consent_basis TEXT NOT NULL DEFAULT 'explicit_opt_in',
                visitor_hash TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )

        conn.execute(
            """CREATE TABLE IF NOT EXISTS bundle_quota_usage (
                month TEXT PRIMARY KEY,
                used INTEGER NOT NULL DEFAULT 0,
                limit_value INTEGER NOT NULL DEFAULT 20,
                exhausted_at TIMESTAMP,
                last_error TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )

        conn.execute(
            """CREATE TABLE IF NOT EXISTS guest_share_kits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL UNIQUE,
                guest_name TEXT NOT NULL DEFAULT '',
                guest_email TEXT NOT NULL DEFAULT '',
                share_token TEXT NOT NULL UNIQUE,
                kit_json TEXT NOT NULL DEFAULT '{}',
                email_subject TEXT NOT NULL DEFAULT '',
                email_body TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'draft'
                    CHECK(status IN ('draft', 'approved', 'sent', 'dismissed')),
                approved_by TEXT NOT NULL DEFAULT '',
                approved_at TIMESTAMP,
                sent_at TIMESTAMP,
                outbox_id INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_guest_share_kits_status "
            "ON guest_share_kits(status, updated_at DESC)"
        )

        # Copy experiments need one cache row per episode and arm. Rebuild the
        # cache table from migration 062 while preserving existing cached copy.
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='episode_social_copy'"
        ).fetchone()
        if exists:
            columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(episode_social_copy)").fetchall()
            }
            if "variant_key" not in columns:
                conn.execute("ALTER TABLE episode_social_copy RENAME TO episode_social_copy_v62")
                conn.execute(
                    """CREATE TABLE episode_social_copy (
                        episode_id INTEGER NOT NULL,
                        variant_key TEXT NOT NULL DEFAULT '',
                        source_hash TEXT NOT NULL,
                        copy_json TEXT NOT NULL,
                        model TEXT NOT NULL DEFAULT '',
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (episode_id, variant_key),
                        FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
                    )"""
                )
                conn.execute(
                    """INSERT INTO episode_social_copy
                       (episode_id, variant_key, source_hash, copy_json, model, created_at)
                       SELECT episode_id, '', source_hash, copy_json, model, created_at
                       FROM episode_social_copy_v62"""
                )
                conn.execute("DROP TABLE episode_social_copy_v62")

    @staticmethod
    def _migration_061_growth_loops(conn: sqlite3.Connection) -> None:
        """Unified self-learning loops: signal feed, loop state, decisions."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS growth_loops (
                name TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                domain TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active', 'paused')),
                exploration_rate REAL NOT NULL DEFAULT 0.15,
                min_samples INTEGER NOT NULL DEFAULT 20,
                last_run_at TIMESTAMP,
                last_error TEXT NOT NULL DEFAULT '',
                settings_json TEXT NOT NULL DEFAULT '{}',
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS growth_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                domain TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id INTEGER,
                metric TEXT NOT NULL,
                value REAL NOT NULL,
                arm TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                meta_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_growth_signals_domain "
            "ON growth_signals(domain, created_at)"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS growth_loop_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                loop_name TEXT NOT NULL,
                status TEXT NOT NULL
                    CHECK(status IN ('ok', 'skipped', 'error')),
                summary_json TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '',
                started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                finished_at TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS growth_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                loop_name TEXT NOT NULL,
                subject TEXT NOT NULL,
                action TEXT NOT NULL,
                before_json TEXT NOT NULL DEFAULT '{}',
                after_json TEXT NOT NULL DEFAULT '{}',
                evidence_json TEXT NOT NULL DEFAULT '{}',
                confidence REAL NOT NULL DEFAULT 0,
                actor TEXT NOT NULL DEFAULT 'growth_loop',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reverted_at TIMESTAMP,
                revert_reason TEXT NOT NULL DEFAULT ''
            )"""
        )
        try:
            conn.execute(
                "ALTER TABLE social_clip_posts ADD COLUMN experiment_arm TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError:
            pass

    @staticmethod
    def _migration_060_social_handoff_status(conn: sqlite3.Connection) -> None:
        """Allow a post to be handed to an external publisher (Make) safely."""
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_clip_posts_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                clip_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                text TEXT NOT NULL,
                scheduled_for TIMESTAMP NOT NULL,
                status TEXT NOT NULL DEFAULT 'scheduled'
                    CHECK(status IN ('scheduled', 'sending', 'posted', 'failed',
                                     'cancelled', 'handed_off')),
                attempts INTEGER NOT NULL DEFAULT 0,
                provider_post_id TEXT NOT NULL DEFAULT '',
                provider_permalink TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL UNIQUE,
                next_attempt_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                sent_at TIMESTAMP,
                trim_to_seconds REAL,
                metric_likes INTEGER NOT NULL DEFAULT 0,
                metric_reposts INTEGER NOT NULL DEFAULT 0,
                metric_replies INTEGER NOT NULL DEFAULT 0,
                metric_score REAL NOT NULL DEFAULT 0,
                metrics_at TIMESTAMP,
                handed_off_at TIMESTAMP,
                FOREIGN KEY (clip_id) REFERENCES social_clips(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            """INSERT INTO social_clip_posts_new
               (id, clip_id, platform, text, scheduled_for, status, attempts,
                provider_post_id, provider_permalink, last_error, idempotency_key,
                next_attempt_at, created_at, sent_at, trim_to_seconds,
                metric_likes, metric_reposts, metric_replies, metric_score, metrics_at)
               SELECT id, clip_id, platform, text, scheduled_for, status, attempts,
                      provider_post_id, provider_permalink, last_error, idempotency_key,
                      next_attempt_at, created_at, sent_at, trim_to_seconds,
                      metric_likes, metric_reposts, metric_replies, metric_score, metrics_at
               FROM social_clip_posts"""
        )
        conn.execute("DROP TABLE social_clip_posts")
        conn.execute("ALTER TABLE social_clip_posts_new RENAME TO social_clip_posts")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_clip_posts_due "
            "ON social_clip_posts(status, scheduled_for)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_clip_posts_clip "
            "ON social_clip_posts(clip_id, scheduled_for)"
        )
        conn.execute("PRAGMA foreign_keys = ON")

    @staticmethod
    def _migration_059_social_provider_apps(conn: sqlite3.Connection) -> None:
        """Store per-platform OAuth app credentials for one-click connections."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_provider_apps (
                platform TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                secret_ciphertext TEXT NOT NULL,
                scopes TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )

    @staticmethod
    def _migration_058_social_post_trim(conn: sqlite3.Connection) -> None:
        """Record a per-platform trim so long clips still fit strict platforms."""
        try:
            conn.execute("ALTER TABLE social_clip_posts ADD COLUMN trim_to_seconds REAL")
        except sqlite3.OperationalError:
            pass

    @staticmethod
    def _migration_057_social_post_metrics(conn: sqlite3.Connection) -> None:
        """Store measured post performance so time slots can learn."""
        for column, definition in (
            ("metric_likes", "INTEGER NOT NULL DEFAULT 0"),
            ("metric_reposts", "INTEGER NOT NULL DEFAULT 0"),
            ("metric_replies", "INTEGER NOT NULL DEFAULT 0"),
            ("metric_score", "REAL NOT NULL DEFAULT 0"),
            ("metrics_at", "TIMESTAMP"),
        ):
            try:
                conn.execute(f"ALTER TABLE social_clip_posts ADD COLUMN {column} {definition}")
            except sqlite3.OperationalError:
                continue

    @staticmethod
    def _migration_056_social_ingest(conn: sqlite3.Connection) -> None:
        """Track automatic clip intake, guest matching, and learned time slots."""
        for column, definition in (
            ("content_hash", "TEXT NOT NULL DEFAULT ''"),
            ("source_path", "TEXT NOT NULL DEFAULT ''"),
            ("match_confidence", "REAL NOT NULL DEFAULT 0"),
            ("review_status", "TEXT NOT NULL DEFAULT 'ok'"),
        ):
            try:
                conn.execute(f"ALTER TABLE social_clips ADD COLUMN {column} {definition}")
            except sqlite3.OperationalError:
                continue
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_social_clips_hash "
            "ON social_clips(content_hash) WHERE content_hash != ''"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_ingest_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content_hash TEXT NOT NULL,
                source_filename TEXT NOT NULL,
                source_path TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL
                    CHECK(status IN ('registered', 'duplicate', 'rejected', 'scheduled')),
                reason TEXT NOT NULL DEFAULT '',
                clip_id INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(content_hash, status)
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_time_slots (
                platform TEXT NOT NULL,
                weekday INTEGER NOT NULL,
                hour INTEGER NOT NULL,
                prior REAL NOT NULL DEFAULT 1.0,
                learned REAL NOT NULL DEFAULT 1.0,
                samples INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (platform, weekday, hour)
            )"""
        )

    @staticmethod
    def _migration_055_first_party_publisher(conn: sqlite3.Connection) -> None:
        """Store per-account publishing credentials for the first-party publisher."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                account_label TEXT NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                credentials_ciphertext TEXT NOT NULL,
                scopes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'connected'
                    CHECK(status IN ('connected', 'needs_reauth', 'error', 'disabled')),
                last_error TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(platform, account_label)
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_accounts_platform "
            "ON social_accounts(platform, status)"
        )

    @staticmethod
    def _migration_054_social_studio(conn: sqlite3.Connection) -> None:
        """Store clip metadata and scheduled multi-platform clip posts."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_clips (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_filename TEXT NOT NULL UNIQUE,
                initials TEXT NOT NULL DEFAULT '',
                guest_name TEXT NOT NULL DEFAULT '',
                episode_id INTEGER,
                topic TEXT NOT NULL,
                duration_seconds REAL NOT NULL,
                width INTEGER,
                height INTEGER,
                size_bytes INTEGER,
                bundle_upload_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'local'
                    CHECK(status IN ('local', 'ready', 'failed')),
                scheduled_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_clip_posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                clip_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                text TEXT NOT NULL,
                scheduled_for TIMESTAMP NOT NULL,
                status TEXT NOT NULL DEFAULT 'scheduled'
                    CHECK(status IN ('scheduled', 'sending', 'posted', 'failed', 'cancelled')),
                attempts INTEGER NOT NULL DEFAULT 0,
                provider_post_id TEXT NOT NULL DEFAULT '',
                provider_permalink TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL UNIQUE,
                next_attempt_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                sent_at TIMESTAMP,
                FOREIGN KEY (clip_id) REFERENCES social_clips(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_clip_posts_due "
            "ON social_clip_posts(status, scheduled_for)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_clip_posts_clip "
            "ON social_clip_posts(clip_id, scheduled_for)"
        )


    @staticmethod
    def _migration_064_newsletter_delivery(conn: sqlite3.Connection) -> None:
        """Enable permanent newsletter suppression, imports and delivery campaigns."""
        SchemaManager._add_column_if_missing(
            conn, "newsletter_subscribers", "unsubscribe_token", "TEXT NOT NULL DEFAULT ''"
        )
        for row in conn.execute(
            "SELECT id FROM newsletter_subscribers WHERE TRIM(COALESCE(unsubscribe_token, '')) = ''"
        ).fetchall():
            conn.execute(
                "UPDATE newsletter_subscribers SET unsubscribe_token = ? WHERE id = ?",
                (secrets.token_urlsafe(32), int(row[0])),
            )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_newsletter_subscribers_token "
            "ON newsletter_subscribers(unsubscribe_token) WHERE unsubscribe_token != ''"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_suppressions (
                normalized_email TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT 'unsubscribe',
                source TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_imports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL DEFAULT '',
                list_kind TEXT NOT NULL DEFAULT 'wordpress',
                actor TEXT NOT NULL DEFAULT '',
                total_rows INTEGER NOT NULL DEFAULT 0,
                summary_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL,
                preview_text TEXT NOT NULL DEFAULT '',
                body_text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft'
                    CHECK(status IN ('draft', 'approved', 'sending', 'sent',
                                     'completed_with_failures', 'cancelled')),
                created_by TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                approved_by TEXT NOT NULL DEFAULT '',
                approved_at TIMESTAMP,
                total_recipients INTEGER NOT NULL DEFAULT 0,
                sent_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT ''
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_campaign_recipients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id INTEGER NOT NULL,
                subscriber_id INTEGER NOT NULL,
                email TEXT NOT NULL,
                normalized_email TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'sent', 'failed', 'skipped_suppressed')),
                provider_message_id TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                sent_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(campaign_id, normalized_email),
                FOREIGN KEY (campaign_id) REFERENCES newsletter_campaigns(id) ON DELETE CASCADE,
                FOREIGN KEY (subscriber_id) REFERENCES newsletter_subscribers(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_newsletter_campaign_recipients_status "
            "ON newsletter_campaign_recipients(campaign_id, status)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_newsletter_campaigns_status "
            "ON newsletter_campaigns(status, updated_at DESC)"
        )

    @staticmethod
    def _migration_065_newsletter_autopilot(conn: sqlite3.Connection) -> None:
        """Enable intelligent weekly/monthly editorial newsletter autopilot."""
        for name, declaration in (
            ("kind", "TEXT NOT NULL DEFAULT 'manual'"),
            ("issue_key", "TEXT NOT NULL DEFAULT ''"),
            ("body_html", "TEXT NOT NULL DEFAULT ''"),
        ):
            SchemaManager._add_column_if_missing(conn, "newsletter_campaigns", name, declaration)
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_automation_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                weekly_enabled INTEGER NOT NULL DEFAULT 0,
                monthly_enabled INTEGER NOT NULL DEFAULT 0,
                weekly_weekday INTEGER NOT NULL DEFAULT 1,
                weekly_hour_utc INTEGER NOT NULL DEFAULT 14,
                monthly_weekday INTEGER NOT NULL DEFAULT 1,
                monthly_hour_utc INTEGER NOT NULL DEFAULT 14,
                updated_by TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            "INSERT OR IGNORE INTO newsletter_automation_settings (id) VALUES (1)"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_issues (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                issue_type TEXT NOT NULL CHECK(issue_type IN ('weekly', 'monthly')),
                issue_key TEXT NOT NULL,
                campaign_id INTEGER,
                subject TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'created',
                picks_json TEXT NOT NULL DEFAULT '{}',
                generated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                sent_at TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(issue_type, issue_key),
                FOREIGN KEY (campaign_id) REFERENCES newsletter_campaigns(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_newsletter_issues_generated "
            "ON newsletter_issues(generated_at DESC)"
        )

    @staticmethod
    def _migration_066_multi_account_deliveries(conn: sqlite3.Connection) -> None:
        """Track per-account deliveries when a platform has multiple connected accounts."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS amplification_post_deliveries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER NOT NULL,
                account_id INTEGER,
                platform TEXT NOT NULL DEFAULT '',
                account_label TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                provider_post_id TEXT NOT NULL DEFAULT '',
                provider_permalink TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'posted'
                    CHECK(status IN ('posted', 'failed', 'skipped')),
                error TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(post_id, account_id),
                FOREIGN KEY (post_id) REFERENCES amplification_posts(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_amplification_deliveries_post "
            "ON amplification_post_deliveries(post_id)"
        )

    @staticmethod
    def _migration_067_newsletter_engagement(conn: sqlite3.Connection) -> None:
        """Track first-party newsletter open/click engagement and Resend delivery events."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_email_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id INTEGER,
                recipient_id INTEGER,
                subscriber_id INTEGER,
                event_type TEXT NOT NULL
                    CHECK(event_type IN ('open', 'click', 'bounce', 'complaint')),
                target_url TEXT NOT NULL DEFAULT '',
                provider_message_id TEXT NOT NULL DEFAULT '',
                provider_event_id TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (campaign_id) REFERENCES newsletter_campaigns(id) ON DELETE CASCADE,
                FOREIGN KEY (recipient_id) REFERENCES newsletter_campaign_recipients(id) ON DELETE SET NULL,
                FOREIGN KEY (subscriber_id) REFERENCES newsletter_subscribers(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_newsletter_events_campaign "
            "ON newsletter_email_events(campaign_id, event_type)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_newsletter_events_recipient "
            "ON newsletter_email_events(recipient_id, event_type)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_newsletter_events_provider_event "
            "ON newsletter_email_events(provider_event_id) WHERE provider_event_id != ''"
        )

    @staticmethod
    def _migration_068_social_cta_experiment(conn: sqlite3.Connection) -> None:
        """Store the CTA wording experiment arm alongside other social arms."""
        SchemaManager._add_column_if_missing(
            conn, "amplification_posts", "cta_arm", "TEXT NOT NULL DEFAULT ''"
        )

    @staticmethod
    def _migration_069_delivery_retries(conn: sqlite3.Connection) -> None:
        """Track bounded retries for per-account delivery failures."""
        for name, declaration in (
            ("attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("next_attempt_at", "TIMESTAMP"),
        ):
            SchemaManager._add_column_if_missing(
                conn, "amplification_post_deliveries", name, declaration
            )

    @staticmethod
    def _migration_070_slot_learning_once(conn: sqlite3.Connection) -> None:
        """Learn each clip's timing signal once instead of counting daily refreshes."""
        SchemaManager._add_column_if_missing(
            conn, "social_clip_posts", "slot_learned_at", "TIMESTAMP"
        )
        # Existing measured posts already fed the timing model in earlier
        # releases; mark them as learned so refreshes cannot inflate samples.
        conn.execute(
            """UPDATE social_clip_posts
               SET slot_learned_at = COALESCE(metrics_at, sent_at)
               WHERE slot_learned_at IS NULL
                 AND status = 'posted' AND metrics_at IS NOT NULL"""
        )

    @staticmethod
    def _migration_071_episode_page_context(conn: sqlite3.Connection) -> None:
        """Cache editorial context fetched from published episode pages."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS episode_page_context (
                episode_id INTEGER PRIMARY KEY,
                source_url TEXT NOT NULL,
                context_json TEXT NOT NULL,
                fetched_at REAL NOT NULL
            )"""
        )

    @staticmethod
    def _migration_072_resend_broadcasts(conn: sqlite3.Connection) -> None:
        """Store Resend Broadcasts campaign metadata and dedupe provider events."""
        for name, declaration in (
            ("send_provider", "TEXT NOT NULL DEFAULT ''"),
            ("broadcast_id", "TEXT NOT NULL DEFAULT ''"),
            ("audience_sync_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            SchemaManager._add_column_if_missing(conn, "newsletter_campaigns", name, declaration)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_newsletter_campaigns_broadcast "
            "ON newsletter_campaigns(broadcast_id) WHERE broadcast_id != ''"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_webhook_events (
                provider TEXT NOT NULL,
                provider_event_id TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (provider, provider_event_id)
            )"""
        )

    @staticmethod
    def _migration_073_newsletter_automation_lock(conn: sqlite3.Connection) -> None:
        """Serialize newsletter autopilot runs across worker threads and replicas."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_automation_locks (
                lock_name TEXT PRIMARY KEY,
                owner TEXT NOT NULL DEFAULT '',
                acquired_at INTEGER NOT NULL DEFAULT 0,
                lease_until INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )

    @staticmethod
    def _migration_074_newsletter_scheduled_sends(conn: sqlite3.Connection) -> None:
        """Allow approved newsletter campaigns to be sent at a scheduled time."""
        SchemaManager._add_column_if_missing(
            conn, "newsletter_campaigns", "scheduled_at", "TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_newsletter_campaigns_scheduled
               ON newsletter_campaigns(status, scheduled_at)
               WHERE scheduled_at != ''"""
        )

    @staticmethod
    def _migration_075_newsletter_analytics_learning(conn: sqlite3.Connection) -> None:
        """Track true delivery events and campaign theme attribution for learning."""
        SchemaManager._add_column_if_missing(
            conn, "newsletter_campaigns", "theme_slug", "TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_delivery_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id INTEGER,
                recipient_id INTEGER,
                subscriber_id INTEGER,
                event_type TEXT NOT NULL
                    CHECK(event_type IN ('sent', 'delivered', 'delivery_delayed')),
                recipient_email TEXT NOT NULL DEFAULT '',
                provider_message_id TEXT NOT NULL DEFAULT '',
                provider_event_id TEXT NOT NULL DEFAULT '',
                broadcast_id TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                event_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (campaign_id) REFERENCES newsletter_campaigns(id) ON DELETE CASCADE,
                FOREIGN KEY (recipient_id) REFERENCES newsletter_campaign_recipients(id) ON DELETE SET NULL,
                FOREIGN KEY (subscriber_id) REFERENCES newsletter_subscribers(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_newsletter_delivery_events_campaign "
            "ON newsletter_delivery_events(campaign_id, event_type)"
        )
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_newsletter_delivery_provider_event
               ON newsletter_delivery_events(provider_event_id, recipient_email, event_type)
               WHERE provider_event_id != ''"""
        )

    @staticmethod
    def _migration_076_clip_multi_account_deliveries(conn: sqlite3.Connection) -> None:
        """Track clip deliveries per connected account so multi-account fan-out retries safely."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_clip_post_deliveries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                clip_post_id INTEGER NOT NULL,
                account_id INTEGER,
                platform TEXT NOT NULL DEFAULT '',
                account_label TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                provider_post_id TEXT NOT NULL DEFAULT '',
                provider_permalink TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'posted'
                    CHECK(status IN ('posted', 'failed', 'skipped')),
                error TEXT NOT NULL DEFAULT '',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(clip_post_id, account_id),
                FOREIGN KEY (clip_post_id) REFERENCES social_clip_posts(id) ON DELETE CASCADE
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_clip_deliveries_post "
            "ON social_clip_post_deliveries(clip_post_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_social_clip_deliveries_status "
            "ON social_clip_post_deliveries(status, next_attempt_at)"
        )

    @staticmethod
    def _migration_077_partner_growth_quality(conn: sqlite3.Connection) -> None:
        """Add partner evidence verification, discovery pipelines, and review quality capture."""
        SchemaManager._add_column_if_missing(conn, "partner_evidence", "verification_status", "TEXT NOT NULL DEFAULT 'verified'")
        SchemaManager._add_column_if_missing(conn, "partner_evidence", "verification_note", "TEXT NOT NULL DEFAULT ''")
        SchemaManager._add_column_if_missing(conn, "partner_evidence", "verified_at", "TIMESTAMP")
        SchemaManager._add_column_if_missing(conn, "partner_evidence", "expires_at", "TIMESTAMP")
        conn.execute(
            """UPDATE partner_evidence
               SET verification_status = 'review_required',
                   verification_note = 'Legacy automated provider signal requires fresh source verification before it can support fit.'
               WHERE provider IN ('crossref', 'openalex', 'orcid', 'wikidata', 'gdelt')
                 AND verification_status = 'verified'"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_discovery_queries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query_text TEXT NOT NULL UNIQUE,
                partner_type TEXT NOT NULL DEFAULT 'other',
                source TEXT NOT NULL DEFAULT 'news_rss',
                active INTEGER NOT NULL DEFAULT 1,
                last_run_at TIMESTAMP,
                last_result_count INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_discovery_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL DEFAULT 'news_rss',
                query_text TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'completed'
                    CHECK(status IN ('completed', 'partial', 'failed')),
                fetched_count INTEGER NOT NULL DEFAULT 0,
                imported_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                error_code TEXT NOT NULL DEFAULT '',
                started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_discovery_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                source_url TEXT NOT NULL DEFAULT '',
                source_title TEXT NOT NULL DEFAULT '',
                publisher TEXT NOT NULL DEFAULT '',
                published_at TEXT NOT NULL DEFAULT '',
                candidate_name TEXT NOT NULL DEFAULT '',
                partner_type TEXT NOT NULL DEFAULT 'other',
                prospect_id INTEGER,
                status TEXT NOT NULL DEFAULT 'imported',
                first_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_quality_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                pitch_draft_id INTEGER,
                reviewer TEXT NOT NULL DEFAULT '',
                evidence_accuracy INTEGER NOT NULL CHECK(evidence_accuracy BETWEEN 1 AND 5),
                personalization INTEGER NOT NULL CHECK(personalization BETWEEN 1 AND 5),
                clarity INTEGER NOT NULL CHECK(clarity BETWEEN 1 AND 5),
                compliance INTEGER NOT NULL CHECK(compliance BETWEEN 1 AND 5),
                overall INTEGER NOT NULL CHECK(overall BETWEEN 1 AND 5),
                notes TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE,
                FOREIGN KEY (pitch_draft_id) REFERENCES partner_pitch_drafts(id) ON DELETE SET NULL
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_partner_discovery_queries_active ON partner_discovery_queries(active, last_run_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_partner_discovery_runs_started ON partner_discovery_runs(started_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_partner_discovery_items_prospect ON partner_discovery_items(prospect_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_partner_quality_reviews_prospect ON partner_quality_reviews(prospect_id, created_at DESC)")

    @staticmethod
    def _migration_078_partner_outreach_tracking(conn: sqlite3.Connection) -> None:
        """Record first-party open and link-click events for approved partner outreach."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_outreach_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                pitch_draft_id INTEGER,
                outbox_id INTEGER,
                event_type TEXT NOT NULL CHECK(event_type IN ('open', 'click')),
                target_url TEXT NOT NULL DEFAULT '',
                user_agent TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE,
                FOREIGN KEY (pitch_draft_id) REFERENCES partner_pitch_drafts(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_partner_outreach_events_draft "
            "ON partner_outreach_events(pitch_draft_id, event_type, created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_partner_outreach_events_prospect "
            "ON partner_outreach_events(prospect_id, event_type, created_at DESC)"
        )

    @staticmethod
    def _migration_079_partner_outreach_hardening(conn: sqlite3.Connection) -> None:
        """Track follow-ups, delivery-failure outcomes, and inbound replies safely."""
        SchemaManager._add_column_if_missing(
            conn, "partner_pitch_drafts", "follow_up_of_draft_id", "INTEGER"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_outreach_outcomes_v79 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL,
                pitch_draft_id INTEGER,
                outcome TEXT NOT NULL CHECK (outcome IN (
                    'handed_off', 'contacted', 'replied', 'meeting', 'booked',
                    'declined', 'opted_out', 'bounced', 'complained'
                )),
                notes TEXT,
                actor TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE CASCADE,
                FOREIGN KEY (pitch_draft_id) REFERENCES partner_pitch_drafts(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            """INSERT INTO partner_outreach_outcomes_v79
               (id, prospect_id, pitch_draft_id, outcome, notes, actor, created_at)
               SELECT id, prospect_id, pitch_draft_id, outcome, notes, actor, created_at
               FROM partner_outreach_outcomes"""
        )
        conn.execute("DROP TABLE partner_outreach_outcomes")
        conn.execute(
            "ALTER TABLE partner_outreach_outcomes_v79 RENAME TO partner_outreach_outcomes"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS partner_inbound_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_key TEXT NOT NULL UNIQUE,
                prospect_id INTEGER,
                pitch_draft_id INTEGER,
                sender TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'reply' CHECK (kind IN ('reply', 'auto_reply')),
                received_at TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (prospect_id) REFERENCES partner_prospects(id) ON DELETE SET NULL,
                FOREIGN KEY (pitch_draft_id) REFERENCES partner_pitch_drafts(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_partner_pitch_follow_up "
            "ON partner_pitch_drafts(follow_up_of_draft_id)"
        )

    @staticmethod
    def _migration_080_social_intelligence_learning(conn: sqlite3.Connection) -> None:
        """Add delivery-level clip metrics and recency-weighted timing samples."""
        SchemaManager._add_column_if_missing(
            conn, "social_time_slots", "effective_samples", "REAL NOT NULL DEFAULT 0"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS social_clip_delivery_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                clip_post_id INTEGER NOT NULL,
                delivery_id INTEGER,
                platform TEXT NOT NULL DEFAULT '',
                account_id INTEGER NOT NULL DEFAULT 0,
                account_label TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                provider_post_id TEXT NOT NULL DEFAULT '',
                captured_date TEXT NOT NULL,
                impressions INTEGER,
                views INTEGER,
                likes INTEGER,
                comments INTEGER,
                shares INTEGER,
                saves INTEGER,
                score REAL NOT NULL DEFAULT 0.2,
                raw_json TEXT NOT NULL DEFAULT '{}',
                source TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                captured_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (clip_post_id) REFERENCES social_clip_posts(id) ON DELETE CASCADE,
                FOREIGN KEY (delivery_id) REFERENCES social_clip_post_deliveries(id) ON DELETE SET NULL
            )"""
        )
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_clip_delivery_metrics_day
               ON social_clip_delivery_metrics(clip_post_id, account_id, captured_date)"""
        )
        conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_clip_delivery_metrics_post
               ON social_clip_delivery_metrics(clip_post_id, captured_date DESC)"""
        )

    @staticmethod
    def _migration_081_social_metrics_retry_state(conn: sqlite3.Connection) -> None:
        """Track clip metric refresh attempts and backoff so failures never starve other posts."""
        for column_name, column_type in (
            ("metrics_attempted_at", "TIMESTAMP"),
            ("metrics_retry_at", "TIMESTAMP"),
            ("metrics_error", "TEXT NOT NULL DEFAULT ''"),
        ):
            SchemaManager._add_column_if_missing(conn, "social_clip_posts", column_name, column_type)
        conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_social_clip_posts_metrics_retry
               ON social_clip_posts(status, metrics_retry_at)"""
        )

    @staticmethod
    def _migration_082_partner_region_discovery(conn: sqlite3.Connection) -> None:
        """Track partner region and region-specific discovery editions."""
        SchemaManager._add_column_if_missing(
            conn, "partner_prospects", "region", "TEXT NOT NULL DEFAULT ''"
        )
        SchemaManager._add_column_if_missing(
            conn, "partner_discovery_queries", "region", "TEXT NOT NULL DEFAULT ''"
        )
        SchemaManager._add_column_if_missing(
            conn, "partner_discovery_queries", "edition", "TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_partner_prospects_region ON partner_prospects(region)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_partner_discovery_queries_region "
            "ON partner_discovery_queries(active, region, last_run_at)"
        )

    @staticmethod
    def _migration_083_partner_multi_recipient_drafts(conn: sqlite3.Connection) -> None:
        """Store the intended recipient on each partner pitch draft for multi-recipient outreach."""
        SchemaManager._add_column_if_missing(
            conn, "partner_pitch_drafts", "recipient_name", "TEXT NOT NULL DEFAULT ''"
        )
        SchemaManager._add_column_if_missing(
            conn, "partner_pitch_drafts", "recipient_email", "TEXT NOT NULL DEFAULT ''"
        )
        SchemaManager._add_column_if_missing(
            conn, "partner_pitch_drafts", "recipient_role", "TEXT NOT NULL DEFAULT ''"
        )
        SchemaManager._add_column_if_missing(
            conn, "partner_pitch_drafts", "recipient_candidate_id", "INTEGER"
        )
        # Backfill legacy drafts from the prospect's primary contact so existing records keep a
        # stable recipient even if the primary recipient is changed later.
        conn.execute(
            """UPDATE partner_pitch_drafts
               SET recipient_name = COALESCE((
                       SELECT p.contact_name FROM partner_prospects p WHERE p.id = partner_pitch_drafts.prospect_id
                   ), ''),
                   recipient_email = COALESCE((
                       SELECT p.contact_email FROM partner_prospects p WHERE p.id = partner_pitch_drafts.prospect_id
                   ), '')
               WHERE TRIM(COALESCE(recipient_email, '')) = ''"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_partner_pitch_drafts_recipient "
            "ON partner_pitch_drafts(prospect_id, recipient_email)"
        )

    @staticmethod
    def _migration_084_booking_closed_periods(conn: sqlite3.Connection) -> None:
        """Store first-class booking closure/break periods separately from daily blackouts."""
        SchemaManager._add_column_if_missing(
            conn, "booking_availability", "closed_periods_json", "TEXT NOT NULL DEFAULT '[]'"
        )

    @staticmethod
    def _migration_085_persisted_worker_health(conn: sqlite3.Connection) -> None:
        """Persist background worker cycle health across restarts and replicas."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS worker_health (
                worker_name TEXT PRIMARY KEY,
                cycles INTEGER NOT NULL DEFAULT 0,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                last_started_at TEXT NOT NULL DEFAULT '',
                last_finished_at TEXT NOT NULL DEFAULT '',
                last_success_at TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )

    @staticmethod
    def _migration_086_experiment_registry(conn: sqlite3.Connection) -> None:
        """Unified experiment assignments, exposures and D1/D7/D28 evaluations."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS experiment_assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_key TEXT NOT NULL,
                unit_type TEXT NOT NULL,
                unit_id TEXT NOT NULL,
                arm TEXT NOT NULL,
                assigned_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(experiment_key, unit_type, unit_id)
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS experiment_exposures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_key TEXT NOT NULL,
                unit_type TEXT NOT NULL,
                unit_id TEXT NOT NULL,
                arm TEXT NOT NULL,
                exposed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS experiment_evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_key TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT '',
                window TEXT NOT NULL CHECK(window IN ('d1','d7','d28')),
                candidate_arm TEXT NOT NULL,
                baseline_arm TEXT NOT NULL,
                metric_name TEXT NOT NULL,
                candidate_mean REAL,
                baseline_mean REAL,
                sample_size INTEGER NOT NULL DEFAULT 0,
                uplift_pct REAL,
                confidence_low REAL,
                confidence_high REAL,
                decision TEXT NOT NULL CHECK(decision IN ('collect_more','promote','keep_baseline','reject')),
                evidence_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_experiment_assignments_key ON experiment_assignments(experiment_key, arm)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_experiment_evaluations_key ON experiment_evaluations(experiment_key, window, platform)")

    @staticmethod
    def _migration_087_newsletter_double_opt_in(conn: sqlite3.Connection) -> None:
        """Store expiring one-time confirmation tokens for newsletter double opt-in."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS newsletter_confirmations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_hash TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL,
                normalized_email TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'listen-page',
                visitor_hash TEXT NOT NULL DEFAULT '',
                episode_id INTEGER,
                campaign TEXT NOT NULL DEFAULT 'newsletter',
                cta_arm TEXT NOT NULL DEFAULT '',
                platform TEXT NOT NULL DEFAULT 'email',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'confirmed', 'expired')),
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                expires_at TIMESTAMP NOT NULL,
                confirmed_at TIMESTAMP,
                subscriber_id INTEGER
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_newsletter_confirmations_email ON newsletter_confirmations(normalized_email, status)")

    @staticmethod
    def _migration_088_partner_outcome_loop(conn: sqlite3.Connection) -> None:
        """Add recipient attribution and idempotency fields for partner outcomes."""
        SchemaManager._add_column_if_missing(conn, "partner_outreach_outcomes", "recipient_email", "TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_partner_outcomes_recipient "
            "ON partner_outreach_outcomes(recipient_email, outcome)"
        )

    @staticmethod
    def _migration_089_shared_contact_emails(conn: sqlite3.Connection) -> None:
        """Record verified shared inboxes that legitimately belong to distinct guests."""
        conn.execute(
            """CREATE TABLE IF NOT EXISTS shared_contact_emails (
                normalized_email TEXT PRIMARY KEY,
                label TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL,
                confirmed_by TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )

    @staticmethod
    def _migration_090_amplification_content_formats(conn: sqlite3.Connection) -> None:
        """Track the editorial format chosen for each auto-published post."""
        SchemaManager._add_column_if_missing(
            conn, "amplification_posts", "format", "TEXT NOT NULL DEFAULT ''"
        )

    @staticmethod
    def _run_migrations(conn: sqlite3.Connection) -> None:
        """Apply each schema migration once, transactionally and in order."""
        conn.execute(SchemaManager.CREATE_MIGRATIONS_TABLE_SQL)
        conn.commit()
        migrations: tuple[tuple[int, str, Callable[[sqlite3.Connection], None]], ...] = (
            (1, "optional_columns", SchemaManager._migration_001_optional_columns),
            (2, "domain_history", SchemaManager._migration_002_domain_history),
            (3, "identity_and_concurrency", SchemaManager._migration_003_identity_and_concurrency),
            (4, "validation_triggers", SchemaManager._migration_004_validation_triggers),
            (5, "reliable_outbox", SchemaManager._migration_005_reliable_outbox),
            (6, "identity_and_calendar_governance", SchemaManager._migration_006_identity_and_calendar_governance),
            (7, "editorial_dispositions", SchemaManager._migration_007_editorial_dispositions),
            (8, "release_baseline", SchemaManager._migration_008_release_baseline),
            (9, "episode_title_provenance", SchemaManager._migration_009_episode_title_provenance),
            (10, "recommendation_feedback", SchemaManager._migration_010_recommendation_feedback),
            (11, "booking_availability", SchemaManager._migration_011_booking_availability),
            (12, "booking_blackouts", SchemaManager._migration_012_booking_blackouts),
            (13, "ai_analysis_cache", SchemaManager._migration_013_ai_analysis_cache),
            (14, "partner_intelligence", SchemaManager._migration_014_partner_intelligence),
            (15, "marketing_opt_in", SchemaManager._migration_015_marketing_opt_in),
            (16, "partner_contact_research", SchemaManager._migration_016_partner_contact_research),
            (17, "recommendation_learning", SchemaManager._migration_017_recommendation_learning),
            (18, "partner_automation", SchemaManager._migration_018_partner_automation),
            (19, "apollo_partner_enrichment", SchemaManager._migration_019_apollo_partner_enrichment),
            (20, "partner_pitch_studio", SchemaManager._migration_020_partner_pitch_studio),
            (21, "partner_source_intelligence", SchemaManager._migration_021_partner_source_intelligence),
            (22, "reschedule_proposals", SchemaManager._migration_022_reschedule_proposals),
            (23, "growth_intelligence", SchemaManager._migration_023_growth_intelligence),
            (24, "growth_evidence_integrity", SchemaManager._migration_024_growth_evidence_integrity),
            (25, "repair_legacy_orphan_references", SchemaManager._migration_025_repair_legacy_orphan_references),
            (26, "episode_governance_metadata", SchemaManager._migration_026_episode_governance_metadata),
            (27, "structured_governance_controls", SchemaManager._migration_027_structured_governance_controls),
            (28, "shadow_learning_operations", SchemaManager._migration_028_shadow_learning_operations),
            (29, "rss_release_reconciliation", SchemaManager._migration_029_rss_release_reconciliation),
            (30, "podcast_source_monitoring", SchemaManager._migration_030_podcast_source_monitoring),
            (31, "analytics_oauth_connectors", SchemaManager._migration_031_analytics_oauth_connectors),
            (32, "multi_google_channels", SchemaManager._migration_032_multi_google_channels),
            (33, "local_analytics_collectors", SchemaManager._migration_033_local_analytics_collectors),
            (34, "guest_facing_timezone", SchemaManager._migration_034_guest_facing_timezone),
            (35, "dashboard_accounts", SchemaManager._migration_035_dashboard_accounts),
            (36, "repair_dashboard_account_events", SchemaManager._migration_036_repair_dashboard_account_events),
            (37, "guest_ai_artifacts", SchemaManager._migration_037_guest_ai_artifacts),
            (38, "booking_conflict_buffer", SchemaManager._migration_038_booking_conflict_buffer),
            (39, "rss_public_metadata", SchemaManager._migration_039_rss_public_metadata),
            (40, "transcript_automation_governance", SchemaManager._migration_040_transcript_automation_governance),
            (41, "email_delivery_observability", SchemaManager._migration_041_email_delivery_observability),
            (42, "guest_communication_contacts", SchemaManager._migration_042_guest_communication_contacts),
            (43, "representatives_cc_all_guest_email", SchemaManager._migration_043_representatives_cc_all_guest_email),
            (44, "podcast_reach_reliability", SchemaManager._migration_044_podcast_reach_reliability),
            (45, "expanded_podcast_distribution", SchemaManager._migration_045_expanded_podcast_distribution),
            (46, "podcast_reach_release_hardening", SchemaManager._migration_046_podcast_reach_release_hardening),
            (47, "rss_transcript_ingestion", SchemaManager._migration_047_rss_transcript_ingestion),
            (48, "amplification_attribution", SchemaManager._migration_048_amplification_attribution),
            (49, "amplification_publish_queue", SchemaManager._migration_049_amplification_publish_queue),
            (50, "amplification_provider_reconciliation", SchemaManager._migration_050_amplification_provider_reconciliation),
            (51, "social_analytics_and_registry_cleanup", SchemaManager._migration_051_social_analytics),
            (52, "social_post_engagement", SchemaManager._migration_052_social_post_engagement),
            (53, "youtube_video_attribution", SchemaManager._migration_053_youtube_video_attribution),
            (54, "social_studio", SchemaManager._migration_054_social_studio),
            (55, "first_party_publisher", SchemaManager._migration_055_first_party_publisher),
            (56, "social_ingest", SchemaManager._migration_056_social_ingest),
            (57, "social_post_metrics", SchemaManager._migration_057_social_post_metrics),
            (58, "social_post_trim", SchemaManager._migration_058_social_post_trim),
            (59, "social_provider_apps", SchemaManager._migration_059_social_provider_apps),
            (60, "social_handoff_status", SchemaManager._migration_060_social_handoff_status),
            (61, "growth_loops", SchemaManager._migration_061_growth_loops),
            (62, "social_copy_cache", SchemaManager._migration_062_social_copy_cache),
            (63, "growth_automation", SchemaManager._migration_063_growth_automation),
            (64, "newsletter_delivery", SchemaManager._migration_064_newsletter_delivery),
            (65, "newsletter_autopilot", SchemaManager._migration_065_newsletter_autopilot),
            (66, "multi_account_deliveries", SchemaManager._migration_066_multi_account_deliveries),
            (67, "newsletter_engagement", SchemaManager._migration_067_newsletter_engagement),
            (68, "social_cta_experiment", SchemaManager._migration_068_social_cta_experiment),
            (69, "delivery_retries", SchemaManager._migration_069_delivery_retries),
            (70, "slot_learning_once", SchemaManager._migration_070_slot_learning_once),
            (71, "episode_page_context", SchemaManager._migration_071_episode_page_context),
            (72, "resend_broadcasts", SchemaManager._migration_072_resend_broadcasts),
            (73, "newsletter_automation_lock", SchemaManager._migration_073_newsletter_automation_lock),
            (74, "newsletter_scheduled_sends", SchemaManager._migration_074_newsletter_scheduled_sends),
            (75, "newsletter_analytics_learning", SchemaManager._migration_075_newsletter_analytics_learning),
            (76, "clip_multi_account_deliveries", SchemaManager._migration_076_clip_multi_account_deliveries),
            (77, "partner_growth_quality", SchemaManager._migration_077_partner_growth_quality),
            (78, "partner_outreach_tracking", SchemaManager._migration_078_partner_outreach_tracking),
            (79, "partner_outreach_hardening", SchemaManager._migration_079_partner_outreach_hardening),
            (80, "social_intelligence_learning", SchemaManager._migration_080_social_intelligence_learning),
            (81, "social_metrics_retry_state", SchemaManager._migration_081_social_metrics_retry_state),
            (82, "partner_region_discovery", SchemaManager._migration_082_partner_region_discovery),
            (83, "partner_multi_recipient_drafts", SchemaManager._migration_083_partner_multi_recipient_drafts),
            (84, "booking_closed_periods", SchemaManager._migration_084_booking_closed_periods),
            (85, "persisted_worker_health", SchemaManager._migration_085_persisted_worker_health),
            (86, "experiment_registry", SchemaManager._migration_086_experiment_registry),
            (87, "newsletter_double_opt_in", SchemaManager._migration_087_newsletter_double_opt_in),
            (88, "partner_outcome_loop", SchemaManager._migration_088_partner_outcome_loop),
            (89, "shared_contact_emails", SchemaManager._migration_089_shared_contact_emails),
            (90, "amplification_content_formats", SchemaManager._migration_090_amplification_content_formats),
        )
        applied = {int(row[0]) for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        for version, name, migration in migrations:
            if version in applied:
                continue
            try:
                conn.execute("BEGIN IMMEDIATE")
                migration(conn)
                conn.execute("INSERT INTO schema_migrations (version, name) VALUES (?, ?)", (version, name))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    
    @staticmethod
    def _add_optional_columns(conn: sqlite3.Connection) -> None:
        """
        Add optional columns that might be missing from older database versions.
        
        Args:
            conn: Active database connection
        """
        for column_name, column_type in SchemaManager.OPTIONAL_COLUMNS:
            SchemaManager._add_column_if_missing(conn, "guests", column_name, column_type)

        for column_name, column_type in SchemaManager.INTERVIEW_OPTIONAL_COLUMNS:
            SchemaManager._add_column_if_missing(conn, "interviews", column_name, column_type)

        for column_name, column_type in SchemaManager.EPISODE_OPTIONAL_COLUMNS:
            SchemaManager._add_column_if_missing(conn, "episodes", column_name, column_type)
    
    @staticmethod
    def get_column_names(db_path: str) -> List[str]:
        """
        Get list of column names in the guests table.
        
        Args:
            db_path: Path to the database file
            
        Returns:
            List of column names
        """
        with connect_database(db_path) as conn:
            cursor = conn.execute("PRAGMA table_info(guests)")
            return [row[1] for row in cursor.fetchall()]
    
    @staticmethod
    def verify_schema(db_path: str) -> bool:
        """
        Verify that the database schema is valid.
        
        Args:
            db_path: Path to the database file
            
        Returns:
            True if schema is valid
        """
        try:
            columns = SchemaManager.get_column_names(db_path)
            required_columns = ['id', 'name', 'full_name', 'email', 'is_processed']
            return all(col in columns for col in required_columns)
        except Exception as e:
            logger.error(f"Schema verification failed: {e}")
            return False
