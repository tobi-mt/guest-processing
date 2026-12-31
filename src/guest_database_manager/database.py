import hashlib
import logging
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from json import dumps, loads
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union
from uuid import uuid4

try:
    from .constants import DEFAULT_DB_PATH
    from .data_mapper import DataMapper
    from .db_connection import connect_database
    from .file_reader import FileReader
    from .lifecycle import validate_state, validate_transition
    from .schema_manager import SchemaManager
except ImportError as exc:
    if "attempted relative import" not in str(exc):
        raise
    from constants import DEFAULT_DB_PATH
    from data_mapper import DataMapper
    from db_connection import connect_database
    from file_reader import FileReader
    from lifecycle import validate_state, validate_transition
    from schema_manager import SchemaManager

logger = logging.getLogger(__name__)
INTAKE_SOURCE_NAME = "Website Intake Questionnaire"


def _normalized_identity(value: Optional[str]) -> str:
    """Normalize names and emails for duplicate matching."""
    if not value:
        return ""
    return str(value).strip().casefold()


def _interview_instant(value: Any) -> Optional[datetime]:
    """Parse a stored/requested interview time as an aware UTC instant."""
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


def _normalized_episode_identity(value: Optional[str]) -> str:
    """Normalize episode identity fields for duplicate matching."""
    return _normalized_identity(value)


def _normalized_title_key(value: Any) -> str:
    """Normalize titles to lowercase alphanumeric tokens for duplicate matching."""
    return " ".join(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


def _episode_row_text(row: Dict[str, Any], key: str) -> str:
    """Return a trimmed text value for an episode row field."""
    return str(row.get(key) or "").strip()


def _episode_title_is_placeholder(row: Dict[str, Any]) -> bool:
    """Treat title-as-guest-name rows as placeholders when choosing a canonical episode."""
    guest_name = _normalized_episode_identity(row.get("guest_name"))
    episode_title = _normalized_episode_identity(row.get("episode_title"))
    return bool(guest_name and episode_title and guest_name == episode_title)


def _episode_status_rank(value: str, *, kind: str) -> int:
    """Rank episode status fields so the most advanced useful state wins."""
    normalized = _normalized_episode_identity(value)
    if kind == "release":
        order = {"released": 3, "scheduled": 2, "unplanned": 1}
    elif kind == "production":
        order = {"released": 5, "ready": 4, "editing": 3, "recorded": 2, "idea": 1}
    else:
        order = {"released": 4, "ready": 3, "needs_assets": 2, "unknown": 1}
    return order.get(normalized, 0)


def _prefer_existing_metadata(existing_value: Optional[str], new_value: Optional[str]) -> Optional[str]:
    """Keep the original source metadata when a guest is updated."""
    if existing_value and str(existing_value).strip():
        return existing_value
    return new_value


def _is_blank_import_value(value: Any) -> bool:
    """Treat None, NaN-like values, and empty strings as blank import cells."""
    if value is None:
        return True
    try:
        if value != value:
            return True
    except Exception:
        pass
    return str(value).strip() == ""


def _normalize_outreach_plan_storage(value: Any) -> str:
    """Store outreach plan payloads consistently as JSON strings."""
    if isinstance(value, dict):
        return dumps(value, ensure_ascii=False, sort_keys=True)
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    try:
        parsed = loads(text)
    except Exception:
        return text
    if isinstance(parsed, dict):
        return dumps(parsed, ensure_ascii=False, sort_keys=True)
    return text


def _clean_import_row_dict(row: Any) -> Dict[str, Any]:
    """Remove blank-header columns and normalize empty cell values for import metadata."""
    cleaned: Dict[str, Any] = {}
    for key, value in row.items():
        header = str(key).strip() if key is not None else ""
        lowered_header = header.casefold()
        if not header or lowered_header.startswith("unnamed:"):
            continue
        cleaned[header] = "" if _is_blank_import_value(value) else value
    return cleaned


def _row_has_non_empty_values(row: Any) -> bool:
    """Return True when a row has at least one non-empty value under a real header."""
    for key, value in row.items():
        header = str(key).strip() if key is not None else ""
        lowered_header = header.casefold()
        if not header or lowered_header.startswith("unnamed:"):
            continue
        if not _is_blank_import_value(value):
            return True
    return False


class GuestDatabase:
    """Manages the SQLite database for guest information with simplified interface."""
    
    def __init__(self, db_path: Union[str, Path] = DEFAULT_DB_PATH):
        """Initialize the database connection and create tables if needed."""
        self.db_path = Path(db_path) if isinstance(db_path, str) else db_path
        SchemaManager.create_tables(str(self.db_path))
        self.mapper = DataMapper()
        self.file_reader = FileReader()

    def _connect(self) -> sqlite3.Connection:
        """Open a configured connection with integrity enforcement enabled."""
        return connect_database(self.db_path)

    def get_booking_availability(self) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM booking_availability WHERE id = 1").fetchone()
            return dict(row) if row else None

    def save_booking_availability(self, values: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            before_row = conn.execute("SELECT * FROM booking_availability WHERE id = 1").fetchone()
            before = dict(before_row) if before_row else None
            conn.execute("""INSERT INTO booking_availability (id, timezone, weekdays_json, slot_times_json, days_ahead, min_notice_hours, blackouts_json, closed_periods_json, conflict_buffer_minutes, updated_at, updated_by)
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
                ON CONFLICT(id) DO UPDATE SET timezone=excluded.timezone, weekdays_json=excluded.weekdays_json,
                slot_times_json=excluded.slot_times_json, days_ahead=excluded.days_ahead,
                min_notice_hours=excluded.min_notice_hours, blackouts_json=excluded.blackouts_json,
                closed_periods_json=excluded.closed_periods_json,
                conflict_buffer_minutes=excluded.conflict_buffer_minutes,
                updated_at=CURRENT_TIMESTAMP, updated_by=excluded.updated_by""",
                (values['timezone'], dumps(values['weekdays']), dumps(values['slot_times']), values['days_ahead'],
                 values['min_notice_hours'], dumps(values.get('blackouts', [])),
                 dumps(values.get('closed_periods', [])), values['conflict_buffer_minutes'], actor))
            after = dict(conn.execute("SELECT * FROM booking_availability WHERE id = 1").fetchone())
            self._append_audit_event_conn(conn, entity_type="booking_availability", entity_id=1,
                event_type="availability_updated", actor=actor, source="availability_page", before=before, after=after)
            conn.commit()
            return after

    def list_rss_release_evidence_by_episode(self) -> Dict[int, Dict[str, Any]]:
        """Return the latest RSS publication evidence linked to each episode."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT reconciliations.episode_id, reconciliations.status,
                          reconciliations.match_method,
                          reconciliations.confidence, reconciliations.reason,
                          items.title AS published_title, items.published_at, items.link,
                          reconciliations.updated_at
                   FROM rss_release_reconciliations AS reconciliations
                   JOIN rss_feed_items AS items ON items.id = reconciliations.rss_item_id
                   WHERE reconciliations.episode_id IS NOT NULL
                     AND reconciliations.status IN ('auto_linked', 'review_required')
                   ORDER BY reconciliations.episode_id, reconciliations.updated_at DESC,
                            reconciliations.id DESC"""
            ).fetchall()
        evidence: Dict[int, Dict[str, Any]] = {}
        for row in rows:
            evidence.setdefault(int(row["episode_id"]), dict(row))
        return evidence

    @staticmethod
    def _released_duplicate_candidates_conn(
        conn: sqlite3.Connection, feed_url: str
    ) -> List[Dict[str, Any]]:
        """Find reviewable queue records with a separately released RSS-backed twin."""
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute(
            """SELECT id, row_version, guest_name, guest_email, episode_title, working_title,
                      published_title, interview_date,
                      release_status, release_date, production_status, promotion_status,
                      source_type, editorial_disposition
               FROM episodes"""
        )]
        feed = [dict(row) for row in conn.execute(
            """SELECT f.id, f.title, f.published_at, f.content_hash, r.episode_id,
                      r.status, r.match_method, r.reason
               FROM rss_feed_items f
               LEFT JOIN rss_release_reconciliations r ON r.rss_item_id = f.id
               WHERE f.feed_url = ?
                 AND f.last_seen_at = (SELECT MAX(last_seen_at) FROM rss_feed_items WHERE feed_url = ?)""",
            (feed_url, feed_url),
        )]
        released: Dict[tuple[str, str, str], List[Dict[str, Any]]] = {}
        feeds: Dict[str, List[Dict[str, Any]]] = {}

        def identity(row: Dict[str, Any]) -> tuple[str, str, str]:
            return tuple(_normalized_episode_identity(row.get(key)) for key in (
                "guest_email", "guest_name", "interview_date"
            ))

        for row in rows:
            if _normalized_episode_identity(row["release_status"]) == "released":
                released.setdefault(identity(row), []).append(row)
        for item in feed:
            feeds.setdefault(_normalized_episode_identity(item["title"]), []).append(item)

        candidates: List[Dict[str, Any]] = []
        for row in rows:
            if (
                _normalized_episode_identity(row["release_status"]) != "unplanned"
                or _normalized_episode_identity(row["editorial_disposition"] or "active") != "active"
                or _normalized_episode_identity(row["source_type"]) not in {"release_queue", "released_archive"}
                or str(row["release_date"] or "").strip()
                or not (
                    _normalized_episode_identity(row["production_status"]) in {"ready", "recorded", "editing"}
                    or _normalized_episode_identity(row["promotion_status"]) == "needs_assets"
                )
            ):
                continue
            key = identity(row)
            email, name, interview_date = key
            title = _normalized_episode_identity(row["episode_title"])
            if not all(key) or "@" not in email:
                continue
            matches = released.get(key, [])
            if not matches:
                continue
            duplicate_title = _normalized_episode_identity(row["episode_title"])
            same_title_matches = [
                match for match in matches
                if _normalized_episode_identity(match["episode_title"]) == duplicate_title
            ]
            if len(same_title_matches) == 1:
                canonical = same_title_matches[0]
            elif len(matches) == 1:
                canonical = matches[0]
            else:
                continue
            canonical_title = _normalized_episode_identity(canonical["episode_title"])
            direct_items = feeds.get(title, []) if title and title != name and title == canonical_title else []
            linked_items = [
                item for item in feed
                if item["episode_id"] == canonical["id"]
                and item["status"] == "auto_linked"
                and item["match_method"] == "exact_title"
                and _normalized_episode_identity(item["title"]) in {
                    _normalized_episode_identity(canonical[field])
                    for field in ("episode_title", "working_title", "published_title")
                }
            ]
            if len(direct_items) == 1 and direct_items[0]["match_method"] == "exact_title" and (
                (direct_items[0]["status"] == "auto_linked" and direct_items[0]["episode_id"] == canonical["id"])
                or (direct_items[0]["status"] == "review_required"
                    and direct_items[0]["reason"] == "RSS evidence matches more than one episode")
            ):
                item = direct_items[0]
                evidence_type = "matching_title"
            elif not direct_items and len(linked_items) == 1 and len(feeds[_normalized_episode_identity(linked_items[0]["title"])]) == 1:
                guest_name_key = _normalized_title_key(row["guest_name"])
                canonical_title_text = " ".join(
                    _normalized_title_key(canonical.get(field))
                    for field in ("episode_title", "working_title", "published_title")
                )
                if not guest_name_key or guest_name_key not in canonical_title_text:
                    continue
                item = linked_items[0]
                evidence_type = "released_record"
            else:
                continue
            try:
                published_at = datetime.fromisoformat(str(item["published_at"]).replace("Z", "+00:00"))
                canonical_date = datetime.fromisoformat(
                    str(canonical["release_date"] or "").replace("Z", "+00:00")
                ).date()
            except ValueError:
                continue
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=timezone.utc)
            if (
                published_at > datetime.now(timezone.utc)
                or abs((canonical_date - published_at.date()).days) > 3
            ):
                continue
            candidates.append({
                "episode_id": row["id"],
                "row_version": row["row_version"],
                "canonical_id": canonical["id"],
                "canonical_row_version": canonical["row_version"],
                "rss_item_id": item["id"],
                "rss_content_hash": item["content_hash"],
                "title": row["episode_title"],
                "canonical_title": canonical["episode_title"],
                "rss_title": item["title"],
                "evidence_type": evidence_type,
                "working_title": row["working_title"],
                "canonical_working_title": canonical["working_title"],
                "canonical_published_title": canonical["published_title"],
                "guest_name": row["guest_name"],
                "interview_date": row["interview_date"],
                "published_at": item["published_at"],
                "canonical_release_date": canonical["release_date"],
            })
        return candidates

    def list_released_duplicate_candidates(self, feed_url: str) -> List[Dict[str, Any]]:
        """Preview potential duplicate queue records without changing them."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            return self._released_duplicate_candidates_conn(conn, feed_url)

    def list_queue_rss_review_inputs(self, feed_url: str) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Read episode and current-feed fields used only for review suggestions."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            episodes = [dict(row) for row in conn.execute(
                """SELECT id, guest_name, guest_email, episode_title, working_title, published_title,
                          interview_date, release_date, release_status FROM episodes"""
            )]
            feed = [dict(row) for row in conn.execute(
                """SELECT title, description, published_at FROM rss_feed_items
                   WHERE feed_url = ?
                     AND last_seen_at = (SELECT MAX(last_seen_at) FROM rss_feed_items WHERE feed_url = ?)
                   ORDER BY published_at DESC, id""", (feed_url, feed_url),
            )]
        return episodes, feed

    def archive_reviewed_released_duplicate(
        self, *, episode_id: int, row_version: int, canonical_id: int,
        canonical_row_version: int, rss_item_id: int, rss_content_hash: str,
        feed_url: str, actor: str,
    ) -> Dict[str, Any]:
        """Archive one explicitly approved duplicate after revalidating all evidence."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            candidates = self._released_duplicate_candidates_conn(conn, feed_url)
            reviewed = next((
                item for item in candidates
                if item["episode_id"] == episode_id
                and item["row_version"] == row_version
                and item["canonical_id"] == canonical_id
                and item["canonical_row_version"] == canonical_row_version
                and item["rss_item_id"] == rss_item_id
                and item["rss_content_hash"] == rss_content_hash
            ), None)
            if not reviewed:
                raise ValueError("The episode or RSS evidence changed. Refresh the review before approving.")
            if conn.execute(
                """SELECT 1 FROM email_outbox WHERE correlation_id = ?
                   AND status IN ('pending', 'retrying', 'sending') LIMIT 1""",
                (f"episode:{episode_id}",),
            ).fetchone():
                raise ValueError("This episode has a pending communication. Resolve it before archiving.")
            before = dict(conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone())
            cursor = conn.execute(
                """UPDATE episodes SET editorial_disposition = 'archive',
                   row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (episode_id, row_version),
            )
            if cursor.rowcount != 1:
                raise ValueError("The episode changed. Refresh the review before approving.")
            after = dict(conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone())
            self._append_audit_event_conn(
                conn, entity_type="episode", entity_id=episode_id,
                event_type="duplicate_archived", actor=actor, source="action_queue_review",
                reason=f"Operator approved duplicate of released episode {canonical_id}; RSS item {rss_item_id}.",
                correlation_id=f"rss-duplicate:{rss_item_id}:episode:{episode_id}",
                before=before, after=after,
            )
            conn.commit()
            return after

    def archive_duplicate_episode_record(
        self, *, episode_id: int, row_version: int, canonical_id: int, actor: str,
        reason: str = "",
    ) -> Dict[str, Any]:
        """Archive a duplicate episode record after revalidating identical content evidence."""
        if episode_id == canonical_id or episode_id < 1 or canonical_id < 1 or row_version < 1:
            raise ValueError("Invalid duplicate episode identifiers.")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            target_row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
            canonical_row = conn.execute("SELECT * FROM episodes WHERE id = ?", (canonical_id,)).fetchone()
            if not target_row or not canonical_row:
                raise ValueError("The episode or canonical record no longer exists.")
            before = dict(target_row)
            canonical = dict(canonical_row)
            if (
                _normalized_episode_identity(before.get("editorial_disposition") or "active") != "active"
                or _normalized_episode_identity(canonical.get("editorial_disposition") or "active") != "active"
            ):
                raise ValueError("Both episodes must be active before archiving a duplicate.")
            if _normalized_episode_identity(canonical.get("release_status")) != "released":
                raise ValueError("The canonical episode must be released.")
            target_titles = {
                _normalized_title_key(before.get(field))
                for field in ("episode_title", "working_title", "published_title")
            } - {""}
            canonical_titles = {
                _normalized_title_key(canonical.get(field))
                for field in ("episode_title", "working_title", "published_title")
            } - {""}
            if not target_titles or not (target_titles & canonical_titles):
                raise ValueError("The episode title does not match the canonical release.")
            target_transcript = str(before.get("transcript_text") or "").strip()
            canonical_transcript = str(canonical.get("transcript_text") or "").strip()
            if not target_transcript or target_transcript != canonical_transcript:
                raise ValueError("The episode transcript does not match the canonical release.")
            if int(before.get("row_version") or 0) != row_version:
                raise ValueError("The episode changed. Refresh the review before approving.")
            if conn.execute(
                """SELECT 1 FROM email_outbox WHERE correlation_id = ?
                   AND status IN ('pending', 'retrying', 'sending') LIMIT 1""",
                (f"episode:{episode_id}",),
            ).fetchone():
                raise ValueError("This episode has a pending communication. Resolve it before archiving.")
            cursor = conn.execute(
                """UPDATE episodes SET editorial_disposition = 'archive',
                   row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (episode_id, row_version),
            )
            if cursor.rowcount != 1:
                raise ValueError("The episode changed. Refresh the review before approving.")
            after = dict(conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone())
            detail = str(reason or "").strip() or (
                "Identical title and transcript evidence matched active canonical episode."
            )
            self._append_audit_event_conn(
                conn, entity_type="episode", entity_id=episode_id,
                event_type="duplicate_archived", actor=actor, source="duplicate_remediation",
                reason=f"Archived duplicate of episode {canonical_id}: {detail}",
                correlation_id=f"duplicate-record:{canonical_id}:episode:{episode_id}",
                before=before, after=after,
            )
            conn.commit()
            return after

    @staticmethod
    def get_column_value(row: Any, possible_columns: List[str]) -> str:
        """Preserve the legacy import helper while delegating to ``DataMapper``."""
        return DataMapper.get_column_value(row, possible_columns)
    
    # ==================== CRUD Operations ====================
    
    def insert_guest(self, guest_data: Dict[str, Any]) -> int:
        """Insert a new guest into the database."""
        with self._connect() as conn:
            cursor = conn.execute("""
                INSERT INTO guests (
                    name, full_name, email, website, social_media_handles, 
                    background, profession, motivation, life_experiences, core_values, 
                    faith_practice, beliefs_align, favorite_quote, passionate_topics, message_takeaway,
                    podcast_experience, additional_info, following_us, marketing_opt_in, is_processed,
                    original_file_name, original_data, guest_research, guest_research_updated_at,
                    booking_token, booking_token_created_at, booking_override,
                    normalized_name, normalized_email, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """, (
                guest_data.get('full_name'), guest_data.get('full_name'), guest_data.get('email'), 
                guest_data.get('website'), guest_data.get('social_handles'),
                guest_data.get('background'), guest_data.get('profession'), guest_data.get('motivation'), 
                guest_data.get('life_experiences'), guest_data.get('core_values'), guest_data.get('faith'), 
                guest_data.get('alignment'), guest_data.get('favorite_quote'), guest_data.get('passionate_topics'), 
                guest_data.get('message'), guest_data.get('experience'), guest_data.get('additional_info'), 
                guest_data.get('has_social_media'), bool(guest_data.get('marketing_opt_in', False)), guest_data.get('is_processed', False),
                guest_data.get('original_file_name'), guest_data.get('original_data'),
                guest_data.get('guest_research'), guest_data.get('guest_research_updated_at'),
                guest_data.get('booking_token'), guest_data.get('booking_token_created_at'),
                guest_data.get('booking_override'),
                _normalized_identity(guest_data.get('full_name')),
                _normalized_identity(guest_data.get('email')),
            ))
            guest_id = int(cursor.lastrowid)
            self._insert_guest_application(conn, guest_id, guest_data)
            conn.commit()
            return guest_id

    @staticmethod
    def _insert_guest_application(conn: sqlite3.Connection, guest_id: int, guest_data: Dict[str, Any]) -> int:
        """Append one immutable intake/import submission for a guest identity."""
        payload = guest_data.get("original_data")
        if not payload:
            payload = dumps(guest_data, ensure_ascii=False, default=str, sort_keys=True)
        source = str(guest_data.get("original_file_name") or "direct_entry").strip() or "direct_entry"
        cursor = conn.execute(
            """
            INSERT INTO guest_applications (guest_id, source, payload_json, status)
            VALUES (?, ?, ?, 'submitted')
            """,
            (guest_id, source, str(payload)),
        )
        return int(cursor.lastrowid)

    def create_guest_application(self, guest_id: int, guest_data: Dict[str, Any]) -> int:
        """Append a submission without overwriting the guest's prior decision."""
        with self._connect() as conn:
            application_id = self._insert_guest_application(conn, guest_id, guest_data)
            conn.commit()
            return application_id

    def list_guest_applications(self, guest_id: int) -> List[Dict]:
        """Return every submission for a guest, newest first."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM guest_applications WHERE guest_id = ? ORDER BY submitted_at DESC, id DESC",
                (guest_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def upsert_guest_communication_contact(
        self,
        guest_id: int,
        *,
        email: str,
        name: str = "",
        role: str = "representative",
        cc_policy: str = "all_guest_emails",
        source: str = "agency_referral",
    ) -> Dict[str, Any]:
        """Create or reactivate a durable guest-linked communication contact."""
        normalized_email = str(email or "").strip()
        if not normalized_email:
            raise ValueError("Communication contact email is required")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute(
                """INSERT INTO guest_communication_contacts
                   (guest_id, name, email, role, cc_policy, is_active, source)
                   VALUES (?, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(guest_id, email) DO UPDATE SET
                     name = excluded.name,
                     role = excluded.role,
                     cc_policy = excluded.cc_policy,
                     is_active = 1,
                     source = excluded.source,
                     updated_at = CURRENT_TIMESTAMP""",
                (guest_id, name or None, normalized_email, role, cc_policy, source),
            )
            row = conn.execute(
                "SELECT * FROM guest_communication_contacts WHERE guest_id = ? AND email = ? COLLATE NOCASE",
                (guest_id, normalized_email),
            ).fetchone()
            return dict(row)

    def list_guest_communication_contacts(self, guest_id: int, *, active_only: bool = True) -> List[Dict]:
        """Return explicit communication contacts for a guest identity."""
        query = "SELECT * FROM guest_communication_contacts WHERE guest_id = ?"
        if active_only:
            query += " AND is_active = 1"
        query += " ORDER BY id"
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(query, (guest_id,)).fetchall()]

    def list_latest_guest_applications(self) -> Dict[int, Dict[str, Any]]:
        """Return the latest immutable application projection for every guest."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT application.*
                   FROM guest_applications AS application
                   JOIN (
                       SELECT guest_id, MAX(id) AS latest_id
                       FROM guest_applications
                       GROUP BY guest_id
                   ) AS latest ON latest.latest_id = application.id"""
            ).fetchall()
            return {int(row["guest_id"]): dict(row) for row in rows}

    def list_guest_application_summaries(self) -> Dict[int, Dict[str, Any]]:
        """Return each guest's newest application plus its total submission count in one query."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT * FROM (
                       SELECT application.*,
                              COUNT(*) OVER (PARTITION BY guest_id) AS submission_count,
                              ROW_NUMBER() OVER (
                                  PARTITION BY guest_id
                                  ORDER BY submitted_at DESC, id DESC
                              ) AS application_rank
                       FROM guest_applications AS application
                   )
                   WHERE application_rank = 1"""
            ).fetchall()
            return {int(row["guest_id"]): dict(row) for row in rows}

    def transition_latest_guest_application(
        self,
        guest_id: int,
        status: str,
        *,
        reason: str = "",
        actor: str = "operator",
        source: str = "guest_dashboard",
    ) -> Dict[str, Any]:
        """Move the latest application projection while preserving prior submissions."""
        allowed = {"submitted", "triage", "needs_information", "accepted", "declined", "withdrawn"}
        if status not in allowed:
            raise ValueError(f"Unsupported application status: {status}")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            current_row = conn.execute(
                "SELECT * FROM guest_applications WHERE guest_id = ? ORDER BY submitted_at DESC, id DESC LIMIT 1",
                (guest_id,),
            ).fetchone()
            if not current_row:
                raise ValueError("Guest application not found")
            current = dict(current_row)
            status = validate_transition("application", current["status"], status)
            cursor = conn.execute(
                """UPDATE guest_applications
                   SET status = ?, decision_reason = ?,
                       decided_at = CASE WHEN ? IN ('accepted', 'declined', 'withdrawn') THEN CURRENT_TIMESTAMP ELSE NULL END,
                       row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (status, reason or None, status, current["id"], current["row_version"]),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Application was changed by another request")
            updated = dict(
                conn.execute("SELECT * FROM guest_applications WHERE id = ?", (current["id"],)).fetchone()
            )
            conn.execute(
                """INSERT INTO audit_events
                   (entity_type, entity_id, event_type, actor, source, reason, before_json, after_json)
                   VALUES ('application', ?, 'status_changed', ?, ?, ?, ?, ?)""",
                (
                    str(current["id"]),
                    actor,
                    source,
                    reason or None,
                    dumps(current, ensure_ascii=False, default=str, sort_keys=True),
                    dumps(updated, ensure_ascii=False, default=str, sort_keys=True),
                ),
            )
            conn.commit()
            return updated

    def apply_guest_application_status(
        self,
        guest_id: int,
        status: str,
        *,
        reason: str = "",
        actor: str = "operator",
        source: str = "guest_dashboard",
        email_sent: bool = False,
    ) -> Dict[str, Any]:
        """Atomically transition the canonical application and sync the legacy guest projection."""
        allowed = {"submitted", "triage", "needs_information", "accepted", "declined", "withdrawn"}
        if status not in allowed:
            raise ValueError(f"Unsupported application status: {status}")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            current_row = conn.execute(
                "SELECT * FROM guest_applications WHERE guest_id = ? ORDER BY submitted_at DESC, id DESC LIMIT 1",
                (int(guest_id),),
            ).fetchone()
            if not current_row:
                raise ValueError("Guest application not found")
            current = dict(current_row)
            new_status = validate_transition("application", current["status"], status)
            cursor = conn.execute(
                """UPDATE guest_applications
                   SET status = ?, decision_reason = ?,
                       decided_at = CASE WHEN ? IN ('accepted', 'declined', 'withdrawn') THEN CURRENT_TIMESTAMP ELSE NULL END,
                       row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (new_status, reason or None, new_status, current["id"], current["row_version"]),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Application was changed by another request")
            updated = dict(conn.execute(
                "SELECT * FROM guest_applications WHERE id = ?", (current["id"],)
            ).fetchone())
            guest_row = conn.execute("SELECT * FROM guests WHERE id = ?", (int(guest_id),)).fetchone()
            if guest_row:
                before_guest = dict(guest_row)
                legacy = {
                    "accepted": ("accepted", True),
                    "declined": ("rejected", True),
                    "withdrawn": ("skipped", True),
                    "submitted": (None, False),
                    "triage": (None, False),
                    "needs_information": (None, False),
                }[new_status]
                email_status, processed = legacy
                email_sent_at = (
                    datetime.now(timezone.utc).isoformat() if email_sent else (
                        before_guest.get("email_sent_at") if email_status and before_guest.get("email_status") == email_status else None
                    )
                )
                skip_reason = reason if new_status == "withdrawn" else ""
                conn.execute(
                    """UPDATE guests SET is_processed = ?, email_status = ?, email_sent_at = ?,
                           skip_reason = ?, row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                       WHERE id = ? AND row_version = ?""",
                    (1 if processed else 0, email_status, email_sent_at, skip_reason,
                     int(guest_id), before_guest["row_version"]),
                )
                after_guest = dict(conn.execute("SELECT * FROM guests WHERE id = ?", (int(guest_id),)).fetchone())
                self._append_audit_event_conn(
                    conn, entity_type="guest", entity_id=int(guest_id),
                    event_type="projection_synced", actor=actor, source=source,
                    reason=reason, before=before_guest, after=after_guest,
                )
            conn.execute(
                """INSERT INTO audit_events
                   (entity_type, entity_id, event_type, actor, source, reason, before_json, after_json)
                   VALUES ('application', ?, 'status_changed', ?, ?, ?, ?, ?)""",
                (
                    str(current["id"]), actor, source, reason or None,
                    dumps(current, ensure_ascii=False, default=str, sort_keys=True),
                    dumps(updated, ensure_ascii=False, default=str, sort_keys=True),
                ),
            )
            conn.commit()
            return updated

    def append_audit_event(
        self,
        *,
        entity_type: str,
        entity_id: Any,
        event_type: str,
        actor: str = "system",
        source: str = "application",
        reason: str = "",
        correlation_id: str = "",
        cc_recipients: Optional[Sequence[str]] = None,
        before: Any = None,
        after: Any = None,
    ) -> int:
        """Append an immutable, attributable domain event."""
        with self._connect() as conn:
            event_id = self._append_audit_event_conn(
                conn,
                entity_type=entity_type,
                entity_id=entity_id,
                event_type=event_type,
                actor=actor,
                source=source,
                reason=reason,
                correlation_id=correlation_id,
                before=before,
                after=after,
            )
            conn.commit()
            return event_id

    @staticmethod
    def _append_audit_event_conn(
        conn: sqlite3.Connection,
        *,
        entity_type: str,
        entity_id: Any,
        event_type: str,
        actor: str = "system",
        source: str = "application",
        reason: str = "",
        correlation_id: str = "",
        before: Any = None,
        after: Any = None,
    ) -> int:
        cursor = conn.execute(
            """INSERT INTO audit_events
               (entity_type, entity_id, event_type, actor, source, reason, correlation_id, before_json, after_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                entity_type,
                str(entity_id),
                event_type,
                actor or "system",
                source or "application",
                reason or None,
                correlation_id or None,
                dumps(before, ensure_ascii=False, default=str, sort_keys=True) if before is not None else None,
                dumps(after, ensure_ascii=False, default=str, sort_keys=True) if after is not None else None,
            ),
        )
        return int(cursor.lastrowid)

    def list_audit_events(self, entity_type: str, entity_id: Any) -> List[Dict]:
        """Return the immutable activity timeline for one entity."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT * FROM audit_events
                   WHERE entity_type = ? AND entity_id = ? ORDER BY created_at DESC, id DESC""",
                (entity_type, str(entity_id)),
            ).fetchall()
            return [dict(row) for row in rows]

    def record_recommendation_feedback(
        self,
        episode_id: int,
        *,
        action: str,
        reason: str = "",
        actor: str = "system",
        source: str = "scheduling_intelligence",
        recommendation_version: str = "",
        recommendation_snapshot: Any = None,
        correlation_id: str = "",
        idempotency_key: str = "",
        learning_features: Any = None,
        feature_schema_version: str = "",
    ) -> Dict[str, Any]:
        """Append feedback and any derived learning evidence in one transaction."""
        normalized_action = str(action or "").strip().lower()
        normalized_reason = str(reason or "").strip()
        if normalized_action not in {"rejected", "restored"}:
            raise ValueError("Recommendation feedback action must be rejected or restored")
        if normalized_action == "rejected" and not normalized_reason:
            raise ValueError("A rejection reason is required")
        request_key = str(idempotency_key or "").strip() or str(uuid4())

        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            existing = conn.execute(
                "SELECT * FROM recommendation_feedback WHERE idempotency_key = ?",
                (request_key,),
            ).fetchone()
            if existing:
                return dict(existing)
            episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
            if not episode:
                raise ValueError("Episode not found")
            active_policy = conn.execute(
                "SELECT version FROM recommendation_policies WHERE status = 'active'"
            ).fetchone()
            effective_recommendation_version = (
                active_policy["version"] if active_policy else str(recommendation_version or "").strip() or None
            )
            previous = conn.execute(
                "SELECT * FROM recommendation_feedback WHERE episode_id = ? ORDER BY id DESC LIMIT 1",
                (episode_id,),
            ).fetchone()
            snapshot_json = (
                dumps(recommendation_snapshot, ensure_ascii=False, default=str, sort_keys=True)
                if recommendation_snapshot is not None
                else None
            )
            cursor = conn.execute(
                """INSERT INTO recommendation_feedback
                   (episode_id, action, reason, actor, source, recommendation_version,
                    recommendation_snapshot, correlation_id, idempotency_key)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    episode_id,
                    normalized_action,
                    normalized_reason or None,
                    str(actor or "system").strip() or "system",
                    str(source or "scheduling_intelligence").strip() or "scheduling_intelligence",
                    effective_recommendation_version,
                    snapshot_json,
                    str(correlation_id or "").strip() or None,
                    request_key,
                ),
            )
            saved = dict(conn.execute("SELECT * FROM recommendation_feedback WHERE id = ?", (cursor.lastrowid,)).fetchone())
            self._append_audit_event_conn(
                conn,
                entity_type="episode",
                entity_id=episode_id,
                event_type=f"recommendation_{normalized_action}",
                actor=saved["actor"],
                source=saved["source"],
                reason=normalized_reason,
                correlation_id=str(correlation_id or ""),
                before=dict(previous) if previous else None,
                after=saved,
            )
            # Rejection is a valid negative label. Restoration only removes a
            # suppression and must never be treated as positive acceptance.
            if normalized_action == "rejected" and learning_features is not None:
                if not active_policy:
                    raise ValueError("No active recommendation policy is configured")
                observation_correlation_id = str(correlation_id or "").strip() or request_key
                conn.execute(
                    """INSERT OR IGNORE INTO recommendation_observations
                       (episode_id, policy_version, feature_schema_version, features_json, score, rank,
                        recommendation_snapshot, correlation_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        episode_id,
                        active_policy["version"],
                        str(feature_schema_version or "").strip(),
                        dumps(learning_features, ensure_ascii=False, sort_keys=True),
                        float((recommendation_snapshot or {}).get("priority_score") or 0),
                        (recommendation_snapshot or {}).get("rank"),
                        snapshot_json or "{}",
                        observation_correlation_id,
                    ),
                )
                observation = conn.execute(
                    """SELECT id FROM recommendation_observations
                       WHERE episode_id = ? AND policy_version = ? AND correlation_id = ?""",
                    (episode_id, active_policy["version"], observation_correlation_id),
                ).fetchone()
                conn.execute(
                    """INSERT OR IGNORE INTO recommendation_outcomes
                       (episode_id, observation_id, outcome_type, value, metadata_json, actor, source,
                        idempotency_key, occurred_at) VALUES (?, ?, 'rejected', 0, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                    (
                        episode_id,
                        observation["id"],
                        dumps({"feedback_action": normalized_action, "reason": normalized_reason}, ensure_ascii=False, sort_keys=True),
                        saved["actor"],
                        saved["source"],
                        f"recommendation-feedback:{saved['id']}",
                    ),
                )
                self._append_audit_event_conn(
                    conn,
                    entity_type="recommendation_policy",
                    entity_id=active_policy["version"],
                    event_type="recommendation_outcome_recorded",
                    actor=saved["actor"],
                    source="recommendation_learning",
                    reason="rejected",
                    correlation_id=observation_correlation_id,
                    after={"episode_id": episode_id, "outcome_type": "rejected", "value": 0},
                )
            conn.commit()
            return saved

    def get_latest_recommendation_feedback(self, episode_ids: Optional[List[int]] = None) -> Dict[int, Dict[str, Any]]:
        """Return the latest scheduling-recommendation decision for each episode."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            params: list[Any] = []
            where = ""
            if episode_ids is not None:
                normalized_ids = sorted({int(value) for value in episode_ids})
                if not normalized_ids:
                    return {}
                placeholders = ",".join("?" for _ in normalized_ids)
                where = f"WHERE feedback.episode_id IN ({placeholders})"
                params.extend(normalized_ids)
            rows = conn.execute(
                f"""SELECT feedback.*
                    FROM recommendation_feedback AS feedback
                    JOIN (
                        SELECT episode_id, MAX(id) AS latest_id
                        FROM recommendation_feedback
                        GROUP BY episode_id
                    ) AS latest ON latest.latest_id = feedback.id
                    {where}""",
                params,
            ).fetchall()
            return {int(row["episode_id"]): dict(row) for row in rows}

    def get_recommendation_history(self, episode_ids: List[int], limit_per_episode: int = 10) -> Dict[int, List[Dict[str, Any]]]:
        """Return immutable operator decisions and measured outcomes for planning review."""
        normalized_ids = sorted({int(value) for value in episode_ids if int(value) > 0})
        if not normalized_ids:
            return {}
        placeholders = ",".join("?" for _ in normalized_ids)
        history: Dict[int, List[Dict[str, Any]]] = {episode_id: [] for episode_id in normalized_ids}
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            feedback_rows = conn.execute(
                f"""SELECT episode_id, action AS event_type, reason, actor, source,
                           recommendation_version AS policy_version, recommendation_snapshot AS snapshot,
                           created_at AS occurred_at
                    FROM recommendation_feedback
                    WHERE episode_id IN ({placeholders}) ORDER BY created_at DESC, id DESC""",
                normalized_ids,
            ).fetchall()
            outcome_rows = conn.execute(
                f"""SELECT episode_id, outcome_type AS event_type, metadata_json AS reason, actor, source,
                           NULL AS policy_version, NULL AS snapshot, occurred_at
                    FROM recommendation_outcomes
                    WHERE episode_id IN ({placeholders}) ORDER BY occurred_at DESC, id DESC""",
                normalized_ids,
            ).fetchall()
        for row in [*feedback_rows, *outcome_rows]:
            episode_id = int(row["episode_id"])
            if len(history[episode_id]) < max(1, limit_per_episode):
                history[episode_id].append(dict(row))
        for entries in history.values():
            entries.sort(key=lambda item: str(item.get("occurred_at") or ""), reverse=True)
            del entries[max(1, limit_per_episode):]
        return history

    def find_existing_guest(self, guest_data: Dict[str, Any]) -> Optional[Dict]:
        """Find an existing guest using the best available identity fields."""
        full_name = _normalized_identity(guest_data.get("full_name"))
        email = _normalized_identity(guest_data.get("email"))

        with self._connect() as conn:
            conn.row_factory = sqlite3.Row

            if email and email != "anonymous":
                cursor = conn.execute(
                    """
                    SELECT * FROM guests
                    WHERE LOWER(COALESCE(email, '')) = ? AND COALESCE(identity_status, 'active') = 'active'
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (email,),
                )
                row = cursor.fetchone()
                if row:
                    return dict(row)

            if full_name:
                cursor = conn.execute(
                    """
                    SELECT * FROM guests
                    WHERE LOWER(COALESCE(full_name, name, '')) = ? AND COALESCE(identity_status, 'active') = 'active'
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (full_name,),
                )
                row = cursor.fetchone()
                if row:
                    return dict(row)

        return None

    def upsert_guest(self, guest_data: Dict[str, Any]) -> tuple[int, str]:
        """Insert or update a guest to avoid duplicate entries."""
        existing_guest = self.find_existing_guest(guest_data)

        if existing_guest:
            incoming_source = str(guest_data.get("original_file_name") or "").strip()
            is_new_intake = incoming_source == INTAKE_SOURCE_NAME
            if is_new_intake:
                self.create_guest_application(existing_guest["id"], guest_data)

            merged_guest = dict(existing_guest)
            merged_guest.update(guest_data)
            if guest_data.get("marketing_opt_in") is None:
                merged_guest["marketing_opt_in"] = existing_guest.get("marketing_opt_in", False)
            merged_guest["full_name"] = guest_data.get("full_name") or existing_guest.get("full_name") or existing_guest.get("name")
            merged_guest["email"] = (
                guest_data.get("email")
                if self.mapper.should_update_email(existing_guest.get("email"), guest_data.get("email"))
                else existing_guest.get("email")
            )
            merged_guest["is_processed"] = existing_guest.get("is_processed")
            merged_guest["email_status"] = existing_guest.get("email_status")
            merged_guest["email_sent_at"] = existing_guest.get("email_sent_at")
            merged_guest["skip_reason"] = existing_guest.get("skip_reason")
            merged_guest["original_file_name"] = _prefer_existing_metadata(
                existing_guest.get("original_file_name"),
                guest_data.get("original_file_name"),
            )
            merged_guest["original_data"] = _prefer_existing_metadata(
                existing_guest.get("original_data"),
                guest_data.get("original_data"),
            )
            merged_guest["guest_research"] = _prefer_existing_metadata(
                existing_guest.get("guest_research"),
                guest_data.get("guest_research"),
            )
            merged_guest["guest_research_updated_at"] = (
                guest_data.get("guest_research_updated_at")
                or existing_guest.get("guest_research_updated_at")
            )
            merged_guest["booking_token"] = guest_data.get("booking_token") or existing_guest.get("booking_token")
            merged_guest["booking_token_created_at"] = (
                guest_data.get("booking_token_created_at")
                or existing_guest.get("booking_token_created_at")
            )
            merged_guest["booking_override"] = guest_data.get("booking_override") or existing_guest.get("booking_override")
            if is_new_intake:
                # Keep the guest table as a compatibility projection of the latest
                # application while prior decisions remain immutable in history.
                merged_guest["is_processed"] = False
                merged_guest["email_status"] = None
                merged_guest["email_sent_at"] = None
                merged_guest["skip_reason"] = None
                merged_guest["original_file_name"] = guest_data.get("original_file_name")
                merged_guest["original_data"] = guest_data.get("original_data")
            self.update_guest_by_id(existing_guest["id"], merged_guest)
            return existing_guest["id"], "updated"

        return self.insert_guest(guest_data), "created"
    
    def update_guest_by_id(self, guest_id: int, guest_data: Dict[str, Any]) -> None:
        """Update an existing guest in the database by ID."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            current_row = conn.execute("SELECT * FROM guests WHERE id = ?", (guest_id,)).fetchone()
            current = dict(current_row) if current_row else None
            if not current:
                raise ValueError("Guest not found")
            expected_version = int(guest_data.get("row_version") or current["row_version"])
            cursor = conn.execute("""
                UPDATE guests SET
                    name = ?, full_name = ?, email = ?, website = ?, social_media_handles = ?,
                    background = ?, profession = ?, motivation = ?, life_experiences = ?, 
                    core_values = ?, faith_practice = ?, beliefs_align = ?, favorite_quote = ?,
                    passionate_topics = ?, message_takeaway = ?, podcast_experience = ?, 
                    additional_info = ?, following_us = ?, marketing_opt_in = ?, is_processed = ?, email_status = ?,
                    email_sent_at = ?, skip_reason = ?, original_file_name = ?, original_data = ?,
                    guest_research = ?, guest_research_updated_at = ?, booking_token = ?, booking_token_created_at = ?,
                    booking_override = ?, owner = ?,
                    normalized_name = ?, normalized_email = ?, row_version = row_version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND row_version = ?
            """, (
                guest_data.get('full_name'), guest_data.get('full_name'), guest_data.get('email'), 
                guest_data.get('website'), guest_data.get('social_handles'), guest_data.get('background'), 
                guest_data.get('profession'), guest_data.get('motivation'), guest_data.get('life_experiences'), 
                guest_data.get('core_values'), guest_data.get('faith'), guest_data.get('alignment'), 
                guest_data.get('favorite_quote'), guest_data.get('passionate_topics'), guest_data.get('message'), 
                guest_data.get('experience'), guest_data.get('additional_info'), guest_data.get('has_social_media'),
                bool(guest_data.get('marketing_opt_in', False)), guest_data.get('is_processed'), guest_data.get('email_status'),
                guest_data.get('email_sent_at'), guest_data.get('skip_reason'),
                guest_data.get('original_file_name'), guest_data.get('original_data'),
                guest_data.get('guest_research'), guest_data.get('guest_research_updated_at'),
                guest_data.get('booking_token'), guest_data.get('booking_token_created_at'),
                guest_data.get('booking_override'),
                guest_data.get('owner'),
                _normalized_identity(guest_data.get('full_name')),
                _normalized_identity(guest_data.get('email')),
                guest_id,
                expected_version,
            ))
            if cursor.rowcount != 1:
                raise RuntimeError("Guest was changed by another request")
            updated = dict(conn.execute("SELECT * FROM guests WHERE id = ?", (guest_id,)).fetchone())
            self._append_audit_event_conn(
                conn,
                entity_type="guest",
                entity_id=guest_id,
                event_type="updated",
                actor=str(guest_data.get("actor") or "operator"),
                source=str(guest_data.get("source") or "guest_dashboard"),
                reason=str(guest_data.get("reason") or ""),
                correlation_id=str(guest_data.get("correlation_id") or ""),
                before=current,
                after=updated,
            )
            conn.commit()
    
    def delete_guest(self, guest_id: int) -> None:
        """Delete a guest from the database."""
        with self._connect() as conn:
            conn.execute("DELETE FROM guests WHERE id = ?", (guest_id,))
            conn.commit()
    
    def get_guest_by_id(self, guest_id: int) -> Optional[Dict]:
        """Get a guest by ID."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM guests WHERE id = ?", (guest_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_guest_ai_analysis(self, guest_id: int, *, input_fingerprint: str, model: str) -> Optional[Dict[str, Any]]:
        """Return a saved analysis only when it matches the current guest data and model."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """SELECT analysis_json, created_at FROM guest_ai_analyses
                   WHERE guest_id = ? AND input_fingerprint = ? AND model = ?""",
                (guest_id, input_fingerprint, model),
            ).fetchone()
            if not row:
                return None
            try:
                analysis = loads(str(row["analysis_json"]))
            except (TypeError, ValueError):
                logger.warning("Ignoring malformed saved AI analysis for guest_id=%s", guest_id)
                return None
            if not isinstance(analysis, dict):
                return None
            return {"analysis": analysis, "created_at": row["created_at"]}

    def save_guest_ai_analysis(self, guest_id: int, *, analysis: Dict[str, Any], input_fingerprint: str, model: str) -> None:
        """Upsert a completed analysis without altering guest application provenance."""
        serialized = dumps(analysis, ensure_ascii=False, sort_keys=True)
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO guest_ai_analyses (guest_id, analysis_json, input_fingerprint, model)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(guest_id) DO UPDATE SET
                     analysis_json = excluded.analysis_json,
                     input_fingerprint = excluded.input_fingerprint,
                     model = excluded.model,
                     created_at = CURRENT_TIMESTAMP""",
                (guest_id, serialized, input_fingerprint, model),
            )
            conn.commit()

    def get_guest_ai_artifact(
        self,
        guest_id: int,
        *,
        artifact_type: str,
        input_fingerprint: str,
        settings: Dict[str, Any],
        model: str,
    ) -> Optional[Dict[str, Any]]:
        """Return a reusable AI artifact only for the exact inputs and settings."""
        settings_json = dumps(settings, ensure_ascii=False, sort_keys=True)
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """SELECT * FROM guest_ai_artifacts
                   WHERE guest_id = ? AND artifact_type = ? AND input_fingerprint = ?
                     AND settings_json = ? AND model = ?""",
                (guest_id, artifact_type, input_fingerprint, settings_json, model),
            ).fetchone()
            if not row:
                return None
            try:
                payload = loads(str(row["payload_json"]))
            except (TypeError, ValueError):
                logger.warning("Ignoring malformed AI artifact id=%s", row["id"])
                return None
            return {**dict(row), "payload": payload}

    def save_guest_ai_artifact(
        self,
        guest_id: int,
        *,
        artifact_type: str,
        title: str,
        payload: Dict[str, Any],
        input_fingerprint: str,
        settings: Dict[str, Any],
        model: str,
        actor: str,
    ) -> Dict[str, Any]:
        """Upsert an AI artifact and record its provenance without mutating guest fields."""
        payload_json = dumps(payload, ensure_ascii=False, sort_keys=True)
        settings_json = dumps(settings, ensure_ascii=False, sort_keys=True)
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO guest_ai_artifacts
                     (guest_id, artifact_type, title, payload_json, input_fingerprint, settings_json, model, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(guest_id, artifact_type, input_fingerprint, settings_json, model)
                   DO UPDATE SET title = excluded.title, payload_json = excluded.payload_json,
                     created_by = excluded.created_by, updated_at = CURRENT_TIMESTAMP""",
                (guest_id, artifact_type, title, payload_json, input_fingerprint, settings_json, model, actor),
            )
            row = conn.execute(
                """SELECT id, created_at, updated_at FROM guest_ai_artifacts
                   WHERE guest_id = ? AND artifact_type = ? AND input_fingerprint = ?
                     AND settings_json = ? AND model = ?""",
                (guest_id, artifact_type, input_fingerprint, settings_json, model),
            ).fetchone()
            self._append_audit_event_conn(
                conn,
                entity_type="guest",
                entity_id=guest_id,
                event_type="ai_artifact_saved",
                actor=actor,
                source="ai_assistant",
                reason=artifact_type,
                after={"artifact_id": int(row[0]), "artifact_type": artifact_type, "model": model},
            )
            conn.commit()
            return {"id": int(row[0]), "created_at": row[1], "updated_at": row[2]}

    def delete_guest_ai_artifact(self, guest_id: int, artifact_id: int, *, actor: str) -> bool:
        """Delete one saved artifact with an audit event in the same transaction."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT id, artifact_type, model FROM guest_ai_artifacts WHERE id = ? AND guest_id = ?",
                (artifact_id, guest_id),
            ).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM guest_ai_artifacts WHERE id = ? AND guest_id = ?", (artifact_id, guest_id))
            self._append_audit_event_conn(
                conn,
                entity_type="guest",
                entity_id=guest_id,
                event_type="ai_artifact_deleted",
                actor=actor,
                source="dashboard",
                reason=str(row["artifact_type"]),
                before={"artifact_id": artifact_id, "artifact_type": row["artifact_type"], "model": row["model"]},
            )
            conn.commit()
            return True

    def delete_guest_ai_category(self, guest_id: int, category: str, *, actor: str) -> int:
        """Delete one category of saved AI data, or all categories, with an audit event."""
        artifact_types = {
            "manuscripts": "interview_manuscript",
            "questions": "interview_questions",
            "email_drafts": "email_draft",
        }
        with self._connect() as conn:
            deleted = 0
            if category in artifact_types:
                cursor = conn.execute(
                    "DELETE FROM guest_ai_artifacts WHERE guest_id = ? AND artifact_type = ?",
                    (guest_id, artifact_types[category]),
                )
                deleted += cursor.rowcount
            elif category == "research":
                current = conn.execute(
                    "SELECT guest_research FROM guests WHERE id = ?", (guest_id,)
                ).fetchone()
                if current and current[0]:
                    conn.execute(
                        """UPDATE guests SET guest_research = NULL, guest_research_updated_at = NULL,
                           updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?""",
                        (guest_id,),
                    )
                    deleted = 1
            elif category == "analysis":
                deleted = conn.execute("DELETE FROM guest_ai_analyses WHERE guest_id = ?", (guest_id,)).rowcount
            elif category == "all":
                deleted += conn.execute("DELETE FROM guest_ai_artifacts WHERE guest_id = ?", (guest_id,)).rowcount
                deleted += conn.execute("DELETE FROM guest_ai_analyses WHERE guest_id = ?", (guest_id,)).rowcount
                current = conn.execute("SELECT guest_research FROM guests WHERE id = ?", (guest_id,)).fetchone()
                if current and current[0]:
                    conn.execute(
                        """UPDATE guests SET guest_research = NULL, guest_research_updated_at = NULL,
                           updated_at = CURRENT_TIMESTAMP, row_version = row_version + 1 WHERE id = ?""",
                        (guest_id,),
                    )
                    deleted += 1
            else:
                raise ValueError("Unsupported AI data category")
            self._append_audit_event_conn(
                conn, entity_type="guest", entity_id=guest_id, event_type="ai_data_deleted",
                actor=actor, source="dashboard", reason=category,
                before={"category": category, "records": deleted}, after={"records": 0},
            )
            conn.commit()
            return deleted
    
    def get_guest_by_name(self, name: str) -> Optional[Dict]:
        """Get a guest by name (case-insensitive)."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT * FROM guests WHERE LOWER(full_name) = LOWER(?) LIMIT 1",
                (name,)
            )
            row = cursor.fetchone()
            return dict(row) if row else None
    
    def get_all_guests(self) -> List[Dict]:
        """Get all guests."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT * FROM guests WHERE COALESCE(identity_status, 'active') = 'active' ORDER BY date_added DESC"
            )
            return [dict(row) for row in cursor.fetchall()]

    def list_shared_contact_emails(self) -> List[Dict[str, Any]]:
        """Return verified shared inboxes that are not duplicate identities."""
        try:
            with self._connect() as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT * FROM shared_contact_emails ORDER BY normalized_email"
                ).fetchall()
                return [dict(row) for row in rows]
        except sqlite3.OperationalError:
            return []

    def confirm_shared_contact_email(
        self,
        email: str,
        *,
        actor: str,
        reason: str,
        label: str = "",
    ) -> Dict[str, Any]:
        """Mark an inbox as shared so distinct guests are never treated as duplicates."""
        normalized = _normalized_identity(email)
        if "@" not in normalized:
            raise ValueError("A valid email address is required")
        if not reason.strip():
            raise ValueError("A reason is required")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute(
                """INSERT INTO shared_contact_emails (normalized_email, label, reason, confirmed_by)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(normalized_email) DO UPDATE SET
                     label = excluded.label,
                     reason = excluded.reason,
                     confirmed_by = excluded.confirmed_by,
                     created_at = CURRENT_TIMESTAMP""",
                (normalized, label.strip(), reason.strip(), actor.strip() or "operator"),
            )
            row = conn.execute(
                "SELECT * FROM shared_contact_emails WHERE normalized_email = ?",
                (normalized,),
            ).fetchone()
            self._append_audit_event_conn(
                conn,
                entity_type="shared_contact_email",
                entity_id=0,
                event_type="confirmed",
                actor=actor.strip() or "operator",
                source="deduplication_review",
                reason=reason.strip(),
                after=dict(row),
            )
            conn.commit()
            return dict(row)

    def remove_shared_contact_email(self, email: str, *, actor: str, reason: str = "") -> bool:
        """Remove a shared-inbox confirmation so the group is reviewed again."""
        normalized = _normalized_identity(email)
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM shared_contact_emails WHERE normalized_email = ?",
                (normalized,),
            ).fetchone()
            if not row:
                return False
            conn.execute(
                "DELETE FROM shared_contact_emails WHERE normalized_email = ?",
                (normalized,),
            )
            self._append_audit_event_conn(
                conn,
                entity_type="shared_contact_email",
                entity_id=0,
                event_type="removed",
                actor=actor.strip() or "operator",
                source="deduplication_review",
                reason=reason.strip() or "Shared-inbox confirmation removed",
                before=dict(row),
                after={},
            )
            conn.commit()
            return True

    def list_identity_merge_candidates(self) -> List[Dict[str, Any]]:
        """Return exact-email and same-name identity groups for human review."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            try:
                shared_emails = {
                    str(row[0] or "")
                    for row in conn.execute("SELECT normalized_email FROM shared_contact_emails").fetchall()
                }
            except sqlite3.OperationalError:
                shared_emails = set()
            rows = conn.execute(
                """SELECT * FROM guests
                   WHERE COALESCE(identity_status, 'active') IN ('active', 'review')
                     AND (normalized_email <> '' OR normalized_name <> '')
                   ORDER BY normalized_email, normalized_name, id"""
            ).fetchall()
        by_key: Dict[tuple[str, str], List[Dict[str, Any]]] = {}
        for row in rows:
            item = dict(row)
            if item.get("normalized_email"):
                if str(item["normalized_email"]) in shared_emails:
                    continue
                key = ("exact_email", str(item["normalized_email"]))
                by_key.setdefault(key, []).append(item)
            elif item.get("normalized_name"):
                key = ("same_name", str(item["normalized_name"]))
                by_key.setdefault(key, []).append(item)
        return [
            {"match_type": key[0], "match_value": key[1], "guests": guests}
            for key, guests in by_key.items()
            if len(guests) > 1
        ]

    def merge_guest_identities(
        self,
        survivor_id: int,
        duplicate_id: int,
        *,
        actor: str = "operator",
        reason: str,
        correlation_id: str = "",
    ) -> Dict[str, Any]:
        """Merge related records into a survivor while retaining a tombstone."""
        if survivor_id == duplicate_id:
            raise ValueError("Survivor and duplicate must be different guests")
        if not reason.strip():
            raise ValueError("A merge reason is required")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            survivor_row = conn.execute("SELECT * FROM guests WHERE id = ?", (survivor_id,)).fetchone()
            duplicate_row = conn.execute("SELECT * FROM guests WHERE id = ?", (duplicate_id,)).fetchone()
            if not survivor_row or not duplicate_row:
                raise ValueError("Guest identity not found")
            survivor, duplicate = dict(survivor_row), dict(duplicate_row)
            if survivor.get("identity_status") == "merged" or duplicate.get("identity_status") == "merged":
                raise ValueError("A merged tombstone cannot be merged again")
            exact_email = survivor.get("normalized_email") and survivor.get("normalized_email") == duplicate.get("normalized_email")
            exact_name = survivor.get("normalized_name") and survivor.get("normalized_name") == duplicate.get("normalized_name")
            if not (exact_email or exact_name):
                raise ValueError("Identities do not share a normalized email or name")

            for table in ("guest_applications", "interviews", "episodes"):
                conn.execute(f"UPDATE {table} SET guest_id = ? WHERE guest_id = ?", (survivor_id, duplicate_id))
            cursor = conn.execute(
                """UPDATE guests
                   SET identity_status = 'merged', merged_into_guest_id = ?, row_version = row_version + 1,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (survivor_id, duplicate_id, duplicate["row_version"]),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Guest identity was changed by another request")
            after = dict(conn.execute("SELECT * FROM guests WHERE id = ?", (duplicate_id,)).fetchone())
            self._append_audit_event_conn(
                conn,
                entity_type="guest_identity",
                entity_id=duplicate_id,
                event_type="merged",
                actor=actor,
                source="deduplication_review",
                reason=reason,
                correlation_id=correlation_id,
                before=duplicate,
                after={"tombstone": after, "survivor_id": survivor_id},
            )
            conn.commit()
            return {"survivor_id": survivor_id, "merged_id": duplicate_id, "status": "merged"}

    def get_guest_by_booking_token(self, booking_token: str) -> Optional[Dict]:
        """Fetch a single guest by booking token."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT * FROM guests WHERE booking_token = ? LIMIT 1",
                (booking_token,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def create_calendar_reconciliation_proposals(
        self, proposals: List[Dict[str, Any]], *, correlation_id: str
    ) -> List[Dict[str, Any]]:
        """Persist a reviewable calendar diff without changing interviews."""
        created_ids: List[int] = []
        with self._connect() as conn:
            for proposal in proposals:
                event_id = str(proposal.get("calendar_event_id") or "").strip()
                if not event_id:
                    continue
                conn.execute(
                    """UPDATE calendar_reconciliation_proposals
                       SET status = 'superseded', reviewed_at = CURRENT_TIMESTAMP, row_version = row_version + 1
                       WHERE calendar_event_id = ? AND status = 'pending'""",
                    (event_id,),
                )
                cursor = conn.execute(
                    """INSERT INTO calendar_reconciliation_proposals
                       (calendar_event_id, interview_id, action, before_json, after_json, reason, correlation_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        event_id,
                        proposal.get("interview_id"),
                        proposal["action"],
                        dumps(proposal.get("before"), ensure_ascii=False, default=str, sort_keys=True)
                        if proposal.get("before") is not None
                        else None,
                        dumps(proposal.get("after") or {}, ensure_ascii=False, default=str, sort_keys=True),
                        proposal.get("reason"),
                        correlation_id,
                    ),
                )
                created_ids.append(int(cursor.lastrowid))
            conn.commit()
            if not created_ids:
                return []
            conn.row_factory = sqlite3.Row
            placeholders = ",".join("?" for _ in created_ids)
            rows = conn.execute(
                f"SELECT * FROM calendar_reconciliation_proposals WHERE id IN ({placeholders}) ORDER BY id",
                created_ids,
            ).fetchall()
            return [dict(row) for row in rows]

    def get_calendar_reconciliation_proposal(self, proposal_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM calendar_reconciliation_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
            return dict(row) if row else None

    def mark_calendar_reconciliation_proposal(
        self, proposal_id: int, *, status: str, expected_version: int
    ) -> Dict[str, Any]:
        if status not in {"approved", "applied", "dismissed", "failed"}:
            raise ValueError("Unsupported calendar proposal status")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                """UPDATE calendar_reconciliation_proposals
                   SET status = ?, reviewed_at = COALESCE(reviewed_at, CURRENT_TIMESTAMP),
                       applied_at = CASE WHEN ? = 'applied' THEN CURRENT_TIMESTAMP ELSE applied_at END,
                       row_version = row_version + 1
                   WHERE id = ? AND row_version = ?""",
                (status, status, proposal_id, expected_version),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Calendar proposal was changed by another request")
            conn.commit()
            return dict(conn.execute("SELECT * FROM calendar_reconciliation_proposals WHERE id = ?", (proposal_id,)).fetchone())

    # ==================== Podcast Operations ====================

    def upsert_interview(self, interview_data: Dict[str, Any]) -> tuple[int, str]:
        """Insert or update an interview using the calendar event id when available."""
        interview_id = interview_data.get("id")
        raw_calendar_event_id = interview_data.get("calendar_event_id")
        calendar_event_id = str(raw_calendar_event_id).strip() if raw_calendar_event_id is not None else ""
        if not calendar_event_id:
            calendar_event_id = None
        raw_reschedule_token = interview_data.get("reschedule_token")
        reschedule_token = str(raw_reschedule_token).strip() if raw_reschedule_token is not None else ""
        if not reschedule_token:
            reschedule_token = None

        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")

            existing_row = None
            if interview_id:
                cursor = conn.execute(
                    "SELECT id FROM interviews WHERE id = ? LIMIT 1",
                    (interview_id,),
                )
                existing_row = cursor.fetchone()
            elif calendar_event_id:
                cursor = conn.execute(
                    "SELECT id FROM interviews WHERE calendar_event_id = ? LIMIT 1",
                    (calendar_event_id,),
                )
                existing_row = cursor.fetchone()

            interview_status = validate_state("interview", interview_data.get("status", "scheduled"))
            confirmation_status = validate_state(
                "confirmation", interview_data.get("confirmation_status", "pending")
            )
            if existing_row:
                existing_row = conn.execute(
                    "SELECT * FROM interviews WHERE id = ?", (existing_row["id"],)
                ).fetchone()
            if interview_data.get("enforce_conflict_check") and interview_status != "cancelled":
                candidate_start = _interview_instant(interview_data.get("scheduled_for"))
                if candidate_start is None:
                    raise ValueError("The interview time is not valid.")
                duration_minutes = max(1, int(interview_data.get("conflict_duration_minutes") or 30))
                buffer_minutes = max(0, int(interview_data.get("conflict_buffer_minutes") or 0))
                candidate_end = candidate_start + timedelta(minutes=duration_minutes)
                exclude_id = int(existing_row["id"]) if existing_row else None
                active_rows = conn.execute(
                    """SELECT id, scheduled_for FROM interviews
                       WHERE status != 'cancelled' AND scheduled_for IS NOT NULL
                         AND (? IS NULL OR id != ?)""",
                    (exclude_id, exclude_id),
                ).fetchall()
                for other in active_rows:
                    other_start = _interview_instant(other["scheduled_for"])
                    if other_start is None:
                        continue
                    other_end = other_start + timedelta(minutes=duration_minutes)
                    if (
                        candidate_start - timedelta(minutes=buffer_minutes) < other_end
                        and candidate_end + timedelta(minutes=buffer_minutes) > other_start
                    ):
                        raise ValueError("That slot was just booked by someone else. Please choose another time.")
            if existing_row:
                interview_status = validate_transition("interview", existing_row["status"], interview_status)
                confirmation_status = validate_transition(
                    "confirmation", existing_row["confirmation_status"], confirmation_status
                )

            fields = (
                interview_data.get("guest_id"),
                interview_data.get("guest_name"),
                interview_data.get("guest_email"),
                calendar_event_id,
                interview_data.get("calendar_source"),
                interview_data.get("event_updated_at"),
                interview_data.get("last_synced_at"),
                reschedule_token,
                interview_data.get("reschedule_token_created_at"),
                interview_data.get("title"),
                interview_data.get("scheduled_for"),
                interview_data.get("timezone", "Europe/Berlin"),
                interview_data.get("guest_timezone"),
                interview_data.get("join_url"),
                interview_status,
                confirmation_status,
                interview_data.get("reminder_status", "not_scheduled"),
                interview_data.get("reminder_sent_at"),
                interview_data.get("notes"),
                interview_data.get("owner"),
            )

            if existing_row:
                cursor = conn.execute(
                    """
                    UPDATE interviews SET
                        guest_id = ?, guest_name = ?, guest_email = ?, calendar_event_id = ?, calendar_source = ?,
                        event_updated_at = ?, last_synced_at = ?, reschedule_token = ?, reschedule_token_created_at = ?, title = ?, scheduled_for = ?, timezone = ?, guest_timezone = ?,
                        join_url = ?, status = ?, confirmation_status = ?, reminder_status = ?,
                        reminder_sent_at = ?, notes = ?, owner = ?, row_version = row_version + 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND row_version = ?
                    """,
                    fields + (existing_row["id"], int(interview_data.get("row_version") or existing_row["row_version"])),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Interview was changed by another request")
                updated_row = dict(conn.execute("SELECT * FROM interviews WHERE id = ?", (existing_row["id"],)).fetchone())
                event_type = (
                    "status_changed"
                    if (existing_row["status"], existing_row["confirmation_status"])
                    != (updated_row["status"], updated_row["confirmation_status"])
                    else "updated"
                )
                self._append_audit_event_conn(
                    conn,
                    entity_type="interview",
                    entity_id=existing_row["id"],
                    event_type=event_type,
                    actor=str(interview_data.get("actor") or "operator"),
                    source=str(interview_data.get("source") or "operations"),
                    reason=str(interview_data.get("reason") or ""),
                    correlation_id=str(interview_data.get("correlation_id") or ""),
                    before=dict(existing_row),
                    after=updated_row,
                )
                conn.commit()
                return existing_row["id"], "updated"

            cursor = conn.execute(
                """
                INSERT INTO interviews (
                    guest_id, guest_name, guest_email, calendar_event_id, calendar_source, event_updated_at,
                    last_synced_at, reschedule_token, reschedule_token_created_at, title, scheduled_for, timezone, guest_timezone, join_url, status, confirmation_status,
                    reminder_status, reminder_sent_at, notes, updated_at
                    , owner
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
                """,
                fields,
            )
            interview_id = int(cursor.lastrowid)
            created_row = dict(conn.execute("SELECT * FROM interviews WHERE id = ?", (interview_id,)).fetchone())
            self._append_audit_event_conn(
                conn, entity_type="interview", entity_id=interview_id, event_type="created",
                actor=str(interview_data.get("actor") or "operator"),
                source=str(interview_data.get("source") or "operations"),
                reason=str(interview_data.get("reason") or ""),
                correlation_id=str(interview_data.get("correlation_id") or ""), after=created_row
            )
            conn.commit()
            return interview_id, "created"

    def list_interviews(self) -> List[Dict]:
        """Return all interviews, newest scheduled items first."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT * FROM interviews ORDER BY datetime(scheduled_for) DESC, id DESC"
            )
            return [dict(row) for row in cursor.fetchall()]

    def update_interview(self, interview_id: int, interview_data: Dict[str, Any]) -> None:
        """Update an interview record."""
        current = self.get_interview_by_id(interview_id)
        if not current:
            raise ValueError("Interview not found")

        merged = dict(current)
        merged.update(interview_data)
        self.upsert_interview(merged)

    def get_interview_by_id(self, interview_id: int) -> Optional[Dict]:
        """Fetch a single interview by id."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM interviews WHERE id = ?", (interview_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_interview_by_calendar_event_id(self, calendar_event_id: str) -> Optional[Dict]:
        """Fetch a single interview by Google Calendar event id."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT * FROM interviews WHERE calendar_event_id = ? LIMIT 1",
                (calendar_event_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_interview_by_reschedule_token(self, reschedule_token: str) -> Optional[Dict]:
        """Fetch a single interview by reschedule token."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT * FROM interviews WHERE reschedule_token = ? LIMIT 1",
                (reschedule_token,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def create_interview_reschedule_proposal(
        self,
        *,
        interview_id: int,
        mode: str,
        timezone_name: str,
        options: List[str],
        subject: str,
        body: str,
        created_by: str = "operator",
    ) -> Dict[str, Any]:
        """Record the exact proposal sent to a guest without changing their booked slot."""
        if mode not in {"open_calendar", "specific", "alternatives"}:
            raise ValueError("Unsupported reschedule proposal mode")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            if not conn.execute("SELECT 1 FROM interviews WHERE id = ?", (interview_id,)).fetchone():
                raise ValueError("Interview not found")
            conn.execute(
                "UPDATE interview_reschedule_proposals SET status = 'superseded' "
                "WHERE interview_id = ? AND status = 'sent'",
                (interview_id,),
            )
            cursor = conn.execute(
                """INSERT INTO interview_reschedule_proposals
                   (interview_id, mode, timezone, options_json, subject, body, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (interview_id, mode, timezone_name, dumps(options), subject, body, created_by or "operator"),
            )
            proposal_id = int(cursor.lastrowid)
            proposal = dict(conn.execute(
                "SELECT * FROM interview_reschedule_proposals WHERE id = ?", (proposal_id,)
            ).fetchone())
            self._append_audit_event_conn(
                conn,
                entity_type="interview_reschedule_proposal",
                entity_id=proposal_id,
                event_type="sent",
                actor=created_by or "operator",
                source="operations",
                reason="Reschedule options emailed to guest",
                after=proposal,
            )
            conn.commit()
            proposal["options"] = loads(proposal.pop("options_json") or "[]")
            return proposal

    def list_interview_reschedule_proposals(self, interview_id: int) -> List[Dict[str, Any]]:
        """Return newest proposals first for audit and operational context."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM interview_reschedule_proposals WHERE interview_id = ? ORDER BY id DESC",
                (interview_id,),
            ).fetchall()
            results = []
            for row in rows:
                item = dict(row)
                item["options"] = loads(item.pop("options_json") or "[]")
                results.append(item)
            return results

    def get_active_interview_reschedule_proposal(self, interview_id: int) -> Optional[Dict[str, Any]]:
        """Return the latest proposal that the guest can still act on."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """SELECT * FROM interview_reschedule_proposals
                   WHERE interview_id = ? AND status = 'sent'
                   ORDER BY id DESC LIMIT 1""",
                (interview_id,),
            ).fetchone()
            if not row:
                return None
            proposal = dict(row)
            proposal["options"] = loads(proposal.pop("options_json") or "[]")
            return proposal

    def mark_interview_reschedule_proposal_accepted(self, proposal_id: int) -> None:
        """Mark an offered proposal accepted after the interview update succeeds."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE interview_reschedule_proposals SET status = 'accepted' WHERE id = ? AND status = 'sent'",
                (proposal_id,),
            )
            conn.commit()

    def delete_interview(
        self,
        interview_id: int,
        *,
        actor: str = "operator",
        source: str = "operations",
        reason: str = "",
    ) -> None:
        """Delete an interview while retaining an audit snapshot."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            before = conn.execute("SELECT * FROM interviews WHERE id = ?", (interview_id,)).fetchone()
            if not before:
                return
            self._append_audit_event_conn(
                conn,
                entity_type="interview",
                entity_id=interview_id,
                event_type="deleted",
                actor=actor,
                source=source,
                reason=reason,
                before=dict(before),
            )
            conn.execute("DELETE FROM interviews WHERE id = ?", (interview_id,))
            conn.commit()

    def upsert_episode(self, episode_data: Dict[str, Any]) -> tuple[int, str]:
        """Insert or update an episode using interview id when available."""
        interview_id = episode_data.get("interview_id")
        episode_id = episode_data.get("id")

        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            # Serialize episode writers so the availability check and schedule
            # write form one atomic operation.  Without this, two operators can
            # accept recommendations generated from the same planning snapshot.
            conn.execute("BEGIN IMMEDIATE")

            existing_row = None
            if episode_id:
                cursor = conn.execute(
                    "SELECT id FROM episodes WHERE id = ? LIMIT 1",
                    (episode_id,),
                )
                existing_row = cursor.fetchone()
            elif interview_id:
                cursor = conn.execute(
                    "SELECT id FROM episodes WHERE interview_id = ? LIMIT 1",
                    (interview_id,),
                )
                existing_row = cursor.fetchone()
            elif episode_data.get("legacy_episode_number"):
                # Episode numbers are sequencing metadata, not identity. They can
                # collide temporarily while future releases are being renumbered,
                # so only reuse a numbered row when a guest identity signal also
                # agrees. A number-only match previously overwrote unrelated
                # scheduled episodes and silently lost their title and metadata.
                cursor = conn.execute(
                    """
                    SELECT id FROM episodes
                    WHERE legacy_episode_number = ?
                      AND (
                        (TRIM(COALESCE(?, '')) <> '' AND LOWER(TRIM(COALESCE(guest_email, ''))) = LOWER(TRIM(?)))
                        OR
                        (TRIM(COALESCE(?, '')) <> '' AND LOWER(TRIM(COALESCE(guest_name, ''))) = LOWER(TRIM(?)))
                      )
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (
                        episode_data.get("legacy_episode_number"),
                        episode_data.get("guest_email"),
                        episode_data.get("guest_email"),
                        episode_data.get("guest_name"),
                        episode_data.get("guest_name"),
                    ),
                )
                existing_row = cursor.fetchone()
            elif episode_data.get("guest_name") and episode_data.get("topic") and episode_data.get("interview_date"):
                cursor = conn.execute(
                    """
                    SELECT id FROM episodes
                    WHERE guest_name = ? AND COALESCE(topic, '') = ? AND COALESCE(interview_date, '') = ?
                    LIMIT 1
                    """,
                    (
                        episode_data.get("guest_name"),
                        episode_data.get("topic"),
                        episode_data.get("interview_date"),
                    ),
                )
                existing_row = cursor.fetchone()

            if not existing_row:
                existing_row = self._find_existing_episode_row(conn, episode_data)

            requested_release_status = str(episode_data.get("release_status") or "unplanned").strip().lower()
            requested_release_date = str(episode_data.get("release_date") or "").strip()
            if requested_release_status == "scheduled" and requested_release_date:
                current_episode_id = int(existing_row["id"]) if existing_row else 0
                occupied = conn.execute(
                    """SELECT id, guest_name, episode_title, release_date
                       FROM episodes
                       WHERE release_status = 'scheduled'
                         AND date(release_date) = date(?)
                         AND id <> ?
                       ORDER BY id
                       LIMIT 1""",
                    (requested_release_date, current_episode_id),
                ).fetchone()
                if occupied:
                    occupied_title = str(occupied["episode_title"] or occupied["guest_name"] or "another episode").strip()
                    occupied_day = str(occupied["release_date"] or requested_release_date).split("T", 1)[0].split(" ", 1)[0]
                    raise ValueError(
                        f'Release slot {occupied_day} is already taken by "{occupied_title}". '
                        "Refresh planning to use the next available recommendation."
                    )

            release_status = validate_state("release", episode_data.get("release_status", "unplanned"))
            production_status = validate_state("production", episode_data.get("production_status", "idea"))
            promotion_status = validate_state("promotion", episode_data.get("promotion_status", "unknown"))
            if existing_row:
                existing_row = conn.execute(
                    "SELECT * FROM episodes WHERE id = ?", (existing_row["id"],)
                ).fetchone()
                release_status = validate_transition("release", existing_row["release_status"], release_status)
                production_status = validate_transition(
                    "production", existing_row["production_status"], production_status
                )
                promotion_status = validate_transition(
                    "promotion", existing_row["promotion_status"], promotion_status
                )

            original_planned_release_date = episode_data.get("original_planned_release_date")
            if not original_planned_release_date and existing_row:
                original_planned_release_date = existing_row["original_planned_release_date"]
            if not original_planned_release_date and release_status == "scheduled":
                original_planned_release_date = episode_data.get("release_date")

            fields = (
                episode_data.get("guest_id"),
                interview_id,
                episode_data.get("guest_name"),
                episode_data.get("guest_email"),
                episode_data.get("website"),
                episode_data.get("episode_title"),
                episode_data.get("working_title") or episode_data.get("episode_title"),
                episode_data.get("published_title"),
                episode_data.get("topic"),
                episode_data.get("category"),
                episode_data.get("interview_date"),
                episode_data.get("recording_date"),
                episode_data.get("release_date"),
                release_status,
                production_status,
                promotion_status,
                episode_data.get("priority_score", 0),
                episode_data.get("recommendation_reason"),
                episode_data.get("legacy_episode_number"),
                episode_data.get("riverside_status"),
                episode_data.get("source_file_name"),
                episode_data.get("source_type"),
                episode_data.get("show_notes_url"),
                episode_data.get("release_files_url"),
                episode_data.get("transcript_text"),
                episode_data.get("transcript_source_id"),
                episode_data.get("transcript_synced_at"),
                episode_data.get("transcript_match_method"),
                episode_data.get("transcript_match_score"),
                _normalize_outreach_plan_storage(episode_data.get("outreach_plan")),
                episode_data.get("ai_monthly_angle_state"),
                episode_data.get("ai_monthly_angle_theme"),
                episode_data.get("notes"),
                episode_data.get("content_class", "unclassified"),
                episode_data.get("format_type"),
                episode_data.get("primary_pillar"),
                episode_data.get("secondary_pillar"),
                episode_data.get("governance_version"),
                episode_data.get("governance_exception_reason"),
                episode_data.get("owner"),
                episode_data.get("editorial_disposition", "active"),
                original_planned_release_date,
            )

            if existing_row:
                release_notice_facts_changed = any(
                    str(existing_row[field] or "").strip().casefold()
                    != str(episode_data.get(field) or "").strip().casefold()
                    for field in ("release_date", "release_status", "guest_email")
                )
                if release_notice_facts_changed:
                    sending_notice = conn.execute(
                        """SELECT 1 FROM email_outbox
                           WHERE correlation_id = ? AND email_type = 'episode_release_heads_up'
                             AND status = 'sending' LIMIT 1""",
                        (f"episode:{existing_row['id']}",),
                    ).fetchone()
                    if sending_notice:
                        raise RuntimeError(
                            "Release heads-up delivery is in progress; retry the episode change shortly"
                        )
                cursor = conn.execute(
                    """
                    UPDATE episodes SET
                        guest_id = ?, interview_id = ?, guest_name = ?, guest_email = ?, website = ?, episode_title = ?, working_title = ?, published_title = ?,
                        topic = ?, category = ?, interview_date = ?, recording_date = ?, release_date = ?,
                        release_status = ?, production_status = ?, promotion_status = ?, priority_score = ?, recommendation_reason = ?,
                        legacy_episode_number = ?, riverside_status = ?, source_file_name = ?, source_type = ?,
                        show_notes_url = ?, release_files_url = ?, transcript_text = ?, transcript_source_id = ?, transcript_synced_at = ?, transcript_match_method = ?, transcript_match_score = ?, outreach_plan = ?,
                        ai_monthly_angle_state = ?, ai_monthly_angle_theme = ?, notes = ?, content_class = ?, format_type = ?, primary_pillar = ?, secondary_pillar = ?, governance_version = ?, governance_exception_reason = ?, owner = ?, editorial_disposition = ?, original_planned_release_date = ?,
                        row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND row_version = ?
                    """,
                    fields + (existing_row["id"], int(episode_data.get("row_version") or existing_row["row_version"])),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Episode was changed by another request")
                updated_row = dict(conn.execute("SELECT * FROM episodes WHERE id = ?", (existing_row["id"],)).fetchone())
                if release_notice_facts_changed:
                    stale_notices = conn.execute(
                        """SELECT * FROM email_outbox
                           WHERE correlation_id = ? AND email_type = 'episode_release_heads_up'
                             AND status IN ('pending', 'retrying', 'failed', 'dead_letter')""",
                        (f"episode:{existing_row['id']}",),
                    ).fetchall()
                    for stale_row in stale_notices:
                        stale_before = dict(stale_row)
                        conn.execute(
                            """UPDATE email_outbox
                               SET status = 'cancelled', last_error = ?, lease_owner = NULL,
                                   lease_until = NULL, row_version = row_version + 1,
                                   updated_at = CURRENT_TIMESTAMP
                               WHERE id = ?""",
                            ("Episode schedule or recipient changed after approval.", stale_before["id"]),
                        )
                        stale_after = dict(conn.execute(
                            "SELECT * FROM email_outbox WHERE id = ?", (stale_before["id"],)
                        ).fetchone())
                        self._append_audit_event_conn(
                            conn, entity_type="communication", entity_id=stale_before["id"],
                            event_type="approved_notice_invalidated", actor=str(episode_data.get("actor") or "operator"),
                            source=str(episode_data.get("source") or "planning"),
                            reason="Episode schedule or recipient changed after approval.",
                            correlation_id=str(episode_data.get("correlation_id") or ""),
                            before=stale_before, after=stale_after,
                        )
                event_type = (
                    "status_changed"
                    if (
                        existing_row["release_status"],
                        existing_row["production_status"],
                        existing_row["promotion_status"],
                    )
                    != (
                        updated_row["release_status"],
                        updated_row["production_status"],
                        updated_row["promotion_status"],
                    )
                    else "updated"
                )
                self._append_audit_event_conn(
                    conn,
                    entity_type="episode",
                    entity_id=existing_row["id"],
                    event_type=event_type,
                    actor=str(episode_data.get("actor") or "operator"),
                    source=str(episode_data.get("source") or "planning"),
                    reason=str(episode_data.get("reason") or ""),
                    correlation_id=str(episode_data.get("correlation_id") or ""),
                    before=dict(existing_row),
                    after=updated_row,
                )
                conn.commit()
                return existing_row["id"], "updated"

            insert_columns = """
                    guest_id, interview_id, guest_name, guest_email, website, episode_title, working_title, published_title, topic, category,
                    interview_date, recording_date, release_date, release_status, production_status,
                    promotion_status, priority_score, recommendation_reason, legacy_episode_number, riverside_status,
                    source_file_name, source_type, show_notes_url, release_files_url, transcript_text,
                    transcript_source_id, transcript_synced_at, transcript_match_method, transcript_match_score, outreach_plan,
                    ai_monthly_angle_state, ai_monthly_angle_theme, notes, content_class, format_type, primary_pillar, secondary_pillar, governance_version, governance_exception_reason, owner, editorial_disposition,
                    original_planned_release_date
            """
            cursor = conn.execute(
                f"INSERT INTO episodes ({insert_columns}) VALUES ({', '.join('?' for _ in fields)})",
                fields,
            )
            episode_id = int(cursor.lastrowid)
            created_row = dict(conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone())
            self._append_audit_event_conn(
                conn, entity_type="episode", entity_id=episode_id, event_type="created",
                actor=str(episode_data.get("actor") or "operator"),
                source=str(episode_data.get("source") or "planning"),
                reason=str(episode_data.get("reason") or ""),
                correlation_id=str(episode_data.get("correlation_id") or ""), after=created_row
            )
            conn.commit()
            return episode_id, "created"

    def update_episode_sequence_numbers(
        self,
        updates: List[tuple[int, str, Optional[int]]],
    ) -> int:
        """Atomically renumber episodes without rewriting unrelated record fields."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            changed = 0
            for episode_id, legacy_episode_number, expected_row_version in updates:
                existing_row = conn.execute(
                    "SELECT * FROM episodes WHERE id = ? LIMIT 1",
                    (episode_id,),
                ).fetchone()
                if not existing_row:
                    raise ValueError("Episode not found")
                before = dict(existing_row)
                if str(before.get("legacy_episode_number") or "") == str(legacy_episode_number or ""):
                    continue

                row_version = int(expected_row_version or before.get("row_version") or 1)
                cursor = conn.execute(
                    """UPDATE episodes
                       SET legacy_episode_number = ?, row_version = row_version + 1,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ? AND row_version = ?""",
                    (legacy_episode_number, episode_id, row_version),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Episode was changed by another request")
                after = dict(
                    conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
                )
                self._append_audit_event_conn(
                    conn,
                    entity_type="episode",
                    entity_id=episode_id,
                    event_type="sequence_renumbered",
                    actor="system",
                    source="planning_sequence",
                    reason="Keep future scheduled episode numbers aligned to release order.",
                    before=before,
                    after=after,
                )
                changed += 1
            conn.commit()
        return changed

    def confirm_episode_release_from_rss(
        self,
        episode_id: int,
        *,
        published_title: str,
        published_at: str,
        published_description: str,
        public_episode_url: str,
        audio_enclosure_url: str,
        duration_seconds: int | None,
        artwork_url: str,
        season_number: int | None,
        episode_number: int | None,
        feed_position: int,
        actor: str,
        correlation_id: str,
    ) -> Dict[str, Any]:
        """Apply approved public RSS metadata and, when needed, confirm release."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            current_row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
            if not current_row:
                raise ValueError("Episode not found")
            before = dict(current_row)
            already_released = str(before.get("release_status") or "").strip().lower() == "released"
            release_status = before.get("release_status")
            production_status = before.get("production_status")
            promotion_status = before.get("promotion_status")
            original_planned_release_date = before.get("original_planned_release_date")
            if not already_released:
                release_status = validate_transition("release", before.get("release_status"), "released")
                production_status = validate_transition("production", before.get("production_status"), "released")
                # The authoritative feed proves publication and completion of production,
                # but it does not prove that the promotion workflow was completed.
                original_planned_release_date = before.get("original_planned_release_date") or before.get("release_date")
            metadata_targets = {
                "published_title": published_title,
                "release_date": published_at,
                "published_description": published_description,
                "public_episode_url": public_episode_url,
                "audio_enclosure_url": audio_enclosure_url,
                "rss_duration_seconds": duration_seconds,
                "rss_artwork_url": artwork_url,
                "rss_season_number": season_number,
                "rss_episode_number": episode_number,
                "rss_feed_position": feed_position,
            }
            if already_released and before.get("rss_metadata_synced_at") and all(
                before.get(field) == value for field, value in metadata_targets.items()
            ):
                return before
            release_notice_facts_changed = (
                str(before.get("release_status") or "").strip().casefold()
                != str(release_status or "").strip().casefold()
                or str(before.get("release_date") or "").strip() != str(published_at or "").strip()
            )
            if release_notice_facts_changed:
                sending_notice = conn.execute(
                    """SELECT 1 FROM email_outbox
                       WHERE correlation_id = ? AND email_type = 'episode_release_heads_up'
                         AND status = 'sending' LIMIT 1""",
                    (f"episode:{episode_id}",),
                ).fetchone()
                if sending_notice:
                    raise RuntimeError(
                        "Release heads-up delivery is in progress; retry RSS reconciliation shortly"
                    )
            row_version = int(before.get("row_version") or 1)
            cursor = conn.execute(
                """UPDATE episodes
                   SET published_title = ?, release_date = ?, release_status = ?,
                       production_status = ?, promotion_status = ?,
                       original_planned_release_date = ?, published_description = ?,
                       public_episode_url = ?, audio_enclosure_url = ?, rss_duration_seconds = ?,
                       rss_artwork_url = ?, rss_season_number = ?, rss_episode_number = ?,
                       rss_feed_position = ?, rss_metadata_synced_at = CURRENT_TIMESTAMP,
                       row_version = row_version + 1,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (
                    published_title,
                    published_at,
                    release_status,
                    production_status,
                    promotion_status,
                    original_planned_release_date,
                    published_description,
                    public_episode_url,
                    audio_enclosure_url,
                    duration_seconds,
                    artwork_url,
                    season_number,
                    episode_number,
                    feed_position,
                    episode_id,
                    row_version,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Episode was changed during RSS reconciliation")
            after = dict(conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone())
            if release_notice_facts_changed:
                stale_notices = conn.execute(
                    """SELECT * FROM email_outbox
                       WHERE correlation_id = ? AND email_type = 'episode_release_heads_up'
                         AND status IN ('pending', 'retrying', 'failed', 'dead_letter')""",
                    (f"episode:{episode_id}",),
                ).fetchall()
                for stale_row in stale_notices:
                    stale_before = dict(stale_row)
                    conn.execute(
                        """UPDATE email_outbox
                           SET status = 'cancelled', last_error = ?, lease_owner = NULL,
                               lease_until = NULL, row_version = row_version + 1,
                               updated_at = CURRENT_TIMESTAMP
                           WHERE id = ?""",
                        ("Episode was confirmed released after notice approval.", stale_before["id"]),
                    )
                    stale_after = dict(conn.execute(
                        "SELECT * FROM email_outbox WHERE id = ?", (stale_before["id"],)
                    ).fetchone())
                    self._append_audit_event_conn(
                        conn, entity_type="communication", entity_id=stale_before["id"],
                        event_type="approved_notice_invalidated", actor=actor,
                        source="podcast_rss", reason="Episode was confirmed released after notice approval.",
                        correlation_id=correlation_id, before=stale_before, after=stale_after,
                    )
            audit_before: Any = before
            audit_after: Any = after
            if already_released:
                changed_fields = sorted(
                    key for key in set(before) | set(after)
                    if before.get(key) != after.get(key)
                )
                audit_before = {key: before.get(key) for key in changed_fields}
                audit_after = {key: after.get(key) for key in changed_fields}
            self._append_audit_event_conn(
                conn,
                entity_type="episode",
                entity_id=episode_id,
                event_type="rss_metadata_synced" if already_released else "status_changed",
                actor=actor,
                source="podcast_rss",
                reason=(
                    "Canonical RSS feed metadata was synchronized."
                    if already_released else "Canonical RSS feed confirmed publication."
                ),
                correlation_id=correlation_id,
                before=audit_before,
                after=audit_after,
            )
            conn.commit()
            return after

    def synchronize_episode_transcript(
        self,
        episode_id: int,
        *,
        transcript_text: str,
        source_id: str,
        source_version: str = "",
        match_method: str,
        match_score: int,
        published_title: str = "",
        approve_source: bool = False,
        overwrite_existing: bool = False,
        source: str = "ask_mirror_talk",
        actor: str,
        correlation_id: str,
    ) -> Dict[str, Any]:
        """Persist transcript provenance atomically without touching editorial fields."""
        normalized_text = str(transcript_text or "").strip()
        normalized_source_id = str(source_id or "").strip()
        if not normalized_source_id:
            raise ValueError("Transcript source identity is required")
        content_hash = hashlib.sha256(normalized_text.encode("utf-8")).hexdigest() if normalized_text else ""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            current_row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
            if not current_row:
                raise ValueError("Episode not found")
            before = dict(current_row)
            existing_text = str(before.get("transcript_text") or "").strip()
            existing_source = str(before.get("transcript_source_id") or "").strip()
            if existing_text and normalized_text and not overwrite_existing and existing_text != normalized_text:
                raise ValueError("Existing transcript is preserved; explicit overwrite approval is required")
            if existing_source and existing_source != normalized_source_id:
                raise ValueError("Transcript source identity changed and requires review")
            next_text = normalized_text or existing_text
            next_hash = content_hash or str(before.get("transcript_content_hash") or "")
            approved_at = before.get("transcript_source_approved_at")
            if approve_source and not approved_at:
                approved_at = datetime.now(timezone.utc).isoformat()
            row_version = int(before.get("row_version") or 1)
            cursor = conn.execute(
                """UPDATE episodes
                   SET transcript_text = ?, transcript_source_id = ?, transcript_synced_at = CURRENT_TIMESTAMP,
                       transcript_match_method = ?, transcript_match_score = ?, transcript_content_hash = ?,
                       transcript_source_version = ?, transcript_source_approved_at = ?,
                       published_title = CASE WHEN TRIM(?) <> '' THEN ? ELSE published_title END,
                       row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (
                    next_text, normalized_source_id, match_method, int(match_score or 0), next_hash,
                    str(source_version or "").strip(), approved_at, published_title, published_title,
                    episode_id, row_version,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Episode was changed during transcript synchronization")
            after = dict(conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone())
            event_type = "transcript_source_approved" if approve_source and not before.get(
                "transcript_source_approved_at"
            ) else "transcript_synced"
            self._append_audit_event_conn(
                conn, entity_type="episode", entity_id=episode_id, event_type=event_type,
                actor=actor, source=str(source or "transcript_sync").strip(),
                reason="Transcript provenance synchronized.",
                correlation_id=correlation_id, before=before, after=after,
            )
            conn.commit()
            return after

    def _find_existing_episode_row(self, conn: sqlite3.Connection, episode_data: Dict[str, Any]) -> Optional[sqlite3.Row]:
        """Find an existing episode using normalized archive/import identity fields."""
        guest_name = _normalized_episode_identity(episode_data.get("guest_name"))
        guest_email = _normalized_episode_identity(episode_data.get("guest_email"))
        topic = _normalized_episode_identity(episode_data.get("topic"))
        episode_title = _normalized_episode_identity(episode_data.get("episode_title"))
        release_date = _normalized_episode_identity(episode_data.get("release_date"))
        interview_date = _normalized_episode_identity(episode_data.get("interview_date"))
        source_file_name = _normalized_episode_identity(episode_data.get("source_file_name"))

        lookup_paths = [
            (
                guest_name and release_date,
                """
                SELECT id FROM episodes
                WHERE LOWER(COALESCE(guest_name, '')) = ?
                  AND LOWER(COALESCE(release_date, '')) = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (guest_name, release_date),
            ),
            (
                guest_email and release_date,
                """
                SELECT id FROM episodes
                WHERE LOWER(COALESCE(guest_email, '')) = ?
                  AND LOWER(COALESCE(release_date, '')) = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (guest_email, release_date),
            ),
            (
                guest_name and topic and interview_date,
                """
                SELECT id FROM episodes
                WHERE LOWER(COALESCE(guest_name, '')) = ?
                  AND LOWER(COALESCE(topic, '')) = ?
                  AND LOWER(COALESCE(interview_date, '')) = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (guest_name, topic, interview_date),
            ),
            (
                guest_name and episode_title and interview_date,
                """
                SELECT id FROM episodes
                WHERE LOWER(COALESCE(guest_name, '')) = ?
                  AND LOWER(COALESCE(episode_title, '')) = ?
                  AND LOWER(COALESCE(interview_date, '')) = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (guest_name, episode_title, interview_date),
            ),
            (
                source_file_name and guest_name and release_date,
                """
                SELECT id FROM episodes
                WHERE LOWER(COALESCE(source_file_name, '')) = ?
                  AND LOWER(COALESCE(guest_name, '')) = ?
                  AND LOWER(COALESCE(release_date, '')) = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (source_file_name, guest_name, release_date),
            ),
            (
                source_file_name and guest_name and topic and interview_date,
                """
                SELECT id FROM episodes
                WHERE LOWER(COALESCE(source_file_name, '')) = ?
                  AND LOWER(COALESCE(guest_name, '')) = ?
                  AND LOWER(COALESCE(topic, '')) = ?
                  AND LOWER(COALESCE(interview_date, '')) = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (source_file_name, guest_name, topic, interview_date),
            ),
        ]

        for should_run, query, params in lookup_paths:
            if not should_run:
                continue
            cursor = conn.execute(query, params)
            row = cursor.fetchone()
            if row:
                return row

        return None

    def _episode_duplicate_key_groups(self, episode_rows: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        """Group likely duplicate episodes using strong import/archive identity keys."""
        active_rows = list(episode_rows)
        groups: List[List[Dict[str, Any]]] = []

        def normalized_key(parts: List[Optional[str]]) -> tuple[str, ...]:
            return tuple(_normalized_episode_identity(part) for part in parts)

        for key_builder in (
            lambda row: ("legacy",) + normalized_key([row.get("legacy_episode_number")]),
            lambda row: ("guest_release",) + normalized_key([row.get("guest_name"), row.get("release_date")]),
            lambda row: ("email_interview",) + normalized_key([row.get("guest_email"), row.get("interview_date")]),
            lambda row: ("guest_topic_interview",) + normalized_key([row.get("guest_name"), row.get("topic"), row.get("interview_date")]),
            lambda row: ("guest_title_interview",) + normalized_key([row.get("guest_name"), row.get("episode_title"), row.get("interview_date")]),
            lambda row: ("guest_interview",) + normalized_key([row.get("guest_name"), row.get("interview_date")]),
        ):
            grouped: Dict[tuple[str, ...], List[Dict[str, Any]]] = {}
            for row in active_rows:
                key = key_builder(row)
                if any(not part for part in key[1:]):
                    continue
                grouped.setdefault(key, []).append(row)

            duplicate_ids: set[int] = set()
            for key, rows in grouped.items():
                if len(rows) > 1:
                    if key[0] == "guest_interview" and not any(_episode_title_is_placeholder(row) for row in rows):
                        continue
                    groups.append(rows)
                    duplicate_ids.update(int(row["id"]) for row in rows)

            if duplicate_ids:
                active_rows = [row for row in active_rows if int(row["id"]) not in duplicate_ids]

        return groups

    def _episode_canonical_score(self, row: Dict[str, Any]) -> tuple[int, int]:
        """Score episode rows so cleanup keeps the strongest canonical record."""
        score = 0
        if _episode_row_text(row, "legacy_episode_number"):
            score += 100
        if _episode_row_text(row, "guest_email"):
            score += 12
        if _episode_row_text(row, "website"):
            score += 6
        if _episode_row_text(row, "topic"):
            score += 12
        if _episode_row_text(row, "category"):
            score += 8
        if _episode_row_text(row, "interview_date"):
            score += 6
        if _episode_row_text(row, "release_date"):
            score += 6
        if _episode_row_text(row, "show_notes_url"):
            score += 10
        if _episode_row_text(row, "release_files_url"):
            score += 10
        if _episode_row_text(row, "transcript_text"):
            score += 18
        if _episode_row_text(row, "source_file_name"):
            score += 4
        if _episode_row_text(row, "episode_title") and not _episode_title_is_placeholder(row):
            score += 5
        if _normalized_episode_identity(row.get("source_type")) in {"released_archive", "release_queue"}:
            score += 8
        score += _episode_status_rank(_episode_row_text(row, "release_status"), kind="release") * 3
        score += _episode_status_rank(_episode_row_text(row, "production_status"), kind="production") * 2
        score += _episode_status_rank(_episode_row_text(row, "promotion_status"), kind="promotion")
        return score, -int(row["id"])

    def _best_episode_text_value(self, rows: List[Dict[str, Any]], key: str) -> str:
        """Pick the most trustworthy non-empty text value for a merged episode field."""
        sorted_rows = sorted(rows, key=self._episode_canonical_score, reverse=True)
        for row in sorted_rows:
            value = _episode_row_text(row, key)
            if value:
                return value
        return ""

    def _best_episode_long_text_value(self, rows: List[Dict[str, Any]], key: str) -> str:
        """Pick the richest long-form value while keeping the strongest row as tiebreaker."""
        candidates = []
        for row in rows:
            value = _episode_row_text(row, key)
            if value:
                score, inverse_id = self._episode_canonical_score(row)
                candidates.append((len(value), score, inverse_id, value))
        if not candidates:
            return ""
        candidates.sort(reverse=True)
        return candidates[0][3]

    def _merge_duplicate_episode_rows(self, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Merge duplicate episode rows into a single conservative canonical record."""
        canonical = dict(max(rows, key=self._episode_canonical_score))
        canonical["guest_id"] = canonical.get("guest_id")
        canonical["interview_id"] = canonical.get("interview_id")
        canonical["guest_name"] = self._best_episode_text_value(rows, "guest_name")
        canonical["guest_email"] = self._best_episode_text_value(rows, "guest_email")
        canonical["website"] = self._best_episode_text_value(rows, "website")
        canonical["episode_title"] = self._best_episode_text_value(rows, "episode_title")
        canonical["working_title"] = self._best_episode_text_value(rows, "working_title") or canonical["episode_title"]
        canonical["published_title"] = self._best_episode_text_value(rows, "published_title")
        canonical["topic"] = self._best_episode_text_value(rows, "topic")
        canonical["category"] = self._best_episode_text_value(rows, "category")
        canonical["interview_date"] = self._best_episode_text_value(rows, "interview_date")
        canonical["recording_date"] = self._best_episode_text_value(rows, "recording_date")
        canonical["release_date"] = self._best_episode_text_value(rows, "release_date")
        canonical["legacy_episode_number"] = self._best_episode_text_value(rows, "legacy_episode_number")
        canonical["riverside_status"] = self._best_episode_text_value(rows, "riverside_status")
        canonical["source_file_name"] = self._best_episode_text_value(rows, "source_file_name")
        canonical["source_type"] = self._best_episode_text_value(rows, "source_type")
        canonical["show_notes_url"] = self._best_episode_text_value(rows, "show_notes_url")
        canonical["release_files_url"] = self._best_episode_text_value(rows, "release_files_url")
        canonical["transcript_text"] = self._best_episode_long_text_value(rows, "transcript_text")
        canonical["transcript_source_id"] = self._best_episode_text_value(rows, "transcript_source_id")
        canonical["transcript_synced_at"] = self._best_episode_text_value(rows, "transcript_synced_at")
        canonical["transcript_match_method"] = self._best_episode_text_value(rows, "transcript_match_method")
        canonical["transcript_match_score"] = max(float(row.get("transcript_match_score") or 0) for row in rows)
        canonical["outreach_plan"] = self._best_episode_long_text_value(rows, "outreach_plan")
        canonical["notes"] = self._best_episode_long_text_value(rows, "notes")
        canonical["recommendation_reason"] = self._best_episode_long_text_value(rows, "recommendation_reason")
        canonical["priority_score"] = max(float(row.get("priority_score") or 0) for row in rows)

        canonical["release_status"] = max(
            (_episode_row_text(row, "release_status") for row in rows),
            key=lambda value: _episode_status_rank(value, kind="release"),
            default="unplanned",
        )
        canonical["production_status"] = max(
            (_episode_row_text(row, "production_status") for row in rows),
            key=lambda value: _episode_status_rank(value, kind="production"),
            default="idea",
        )
        canonical["promotion_status"] = max(
            (_episode_row_text(row, "promotion_status") for row in rows),
            key=lambda value: _episode_status_rank(value, kind="promotion"),
            default="unknown",
        )
        return canonical

    def list_episodes(self) -> List[Dict]:
        """Return all episodes ordered by planned release date."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                """
                SELECT * FROM episodes
                ORDER BY
                    CASE WHEN release_date IS NULL THEN 1 ELSE 0 END,
                    datetime(release_date) ASC,
                    id DESC
                """
            )
            return [dict(row) for row in cursor.fetchall()]

    def list_episode_categories(self) -> List[str]:
        """Return known episode categories ordered by how often they appear."""
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT category, COUNT(*) AS usage_count
                FROM episodes
                WHERE TRIM(COALESCE(category, '')) <> ''
                GROUP BY category
                ORDER BY usage_count DESC, LOWER(category) ASC
                """
            )
            return [row[0] for row in cursor.fetchall()]

    def get_episode_by_id(self, episode_id: int) -> Optional[Dict]:
        """Fetch a single episode by id."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_episode_by_interview_id(self, interview_id: int) -> Optional[Dict]:
        """Fetch the episode linked to an interview, if one exists."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("SELECT * FROM episodes WHERE interview_id = ? LIMIT 1", (interview_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def delete_episode(self, episode_id: int) -> None:
        """Delete an episode from the database."""
        with self._connect() as conn:
            conn.execute("DELETE FROM episodes WHERE id = ?", (episode_id,))
            conn.commit()

    def log_reminder(self, interview_id: int, reminder_type: str, sent_to: str, status: str, provider: str = "", notes: str = "") -> int:
        """Record a reminder attempt for an interview."""
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO reminder_log (interview_id, reminder_type, sent_to, provider, status, notes)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (interview_id, reminder_type, sent_to, provider, status, notes),
            )
            conn.execute(
                """
                UPDATE interviews
                SET reminder_status = ?, reminder_sent_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status, interview_id),
            )
            conn.commit()
            return cursor.lastrowid

    def log_interview_email(self, interview_id: int, email_type: str, sent_to: str, status: str, provider: str = "", notes: str = "") -> int:
        """Record a non-reminder interview email without mutating reminder status."""
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO reminder_log (interview_id, reminder_type, sent_to, provider, status, notes)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (interview_id, email_type, sent_to, provider, status, notes),
            )
            conn.commit()
            return cursor.lastrowid

    def enqueue_email_outbox(
        self,
        *,
        interview_id: Optional[int],
        email_type: str,
        sent_to: str,
        subject: str,
        body: str,
        attachments_json: str = "",
        provider: str = "",
        max_attempts: int = 5,
        next_attempt_at: Optional[str] = None,
        status: str = "pending",
        last_error: str = "",
        idempotency_key: str = "",
        correlation_id: str = "",
        cc_recipients: Optional[Sequence[str]] = None,
    ) -> int:
        """Store an email for later retry when delivery is temporarily unavailable."""
        status = validate_state("communication", status)
        idempotency_key = str(idempotency_key or f"generated:{uuid4().hex}").strip()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO email_outbox (
                    interview_id, email_type, sent_to, subject, body, attachments_json,
                    provider, status, attempts, max_attempts, next_attempt_at, last_error,
                    idempotency_key, correlation_id, cc_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT(idempotency_key) DO NOTHING
                """,
                (
                    interview_id,
                    email_type,
                    sent_to,
                    subject,
                    body,
                    attachments_json or None,
                    provider,
                    status,
                    0,
                    max(1, int(max_attempts)),
                    next_attempt_at or None,
                    last_error or "",
                    idempotency_key,
                    correlation_id or None,
                    dumps(list(cc_recipients or []), ensure_ascii=False) if cc_recipients else None,
                ),
            )
            if cursor.rowcount == 0:
                existing = conn.execute(
                    "SELECT id FROM email_outbox WHERE idempotency_key = ?", (idempotency_key,)
                ).fetchone()
                if not existing:
                    raise RuntimeError("Idempotent outbox insert could not be resolved")
                conn.commit()
                return int(existing[0])
            conn.commit()
            return int(cursor.lastrowid)

    def claim_due_email_outbox(
        self,
        *,
        worker_id: str,
        limit: int = 20,
        lease_seconds: int = 120,
    ) -> List[Dict]:
        """Atomically lease due messages so only one worker can deliver them."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """SELECT * FROM email_outbox
                   WHERE (
                         status IN ('pending', 'retrying')
                         AND COALESCE(next_attempt_at, CURRENT_TIMESTAMP) <= CURRENT_TIMESTAMP
                         AND (lease_until IS NULL OR lease_until <= CURRENT_TIMESTAMP)
                       ) OR (
                         status = 'sending' AND lease_until <= CURRENT_TIMESTAMP
                       )
                   ORDER BY next_attempt_at ASC, id ASC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
            claimed: List[Dict] = []
            for row in rows:
                validate_transition("communication", row["status"], "sending")
                cursor = conn.execute(
                    """UPDATE email_outbox
                       SET status = 'sending', lease_owner = ?,
                           lease_until = datetime('now', ?), row_version = row_version + 1,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ? AND row_version = ?
                         AND (
                           status IN ('pending', 'retrying')
                           OR (status = 'sending' AND lease_until <= CURRENT_TIMESTAMP)
                         )""",
                    (worker_id, f"+{max(1, int(lease_seconds))} seconds", row["id"], row["row_version"]),
                )
                if cursor.rowcount == 1:
                    claimed.append(
                        dict(conn.execute("SELECT * FROM email_outbox WHERE id = ?", (row["id"],)).fetchone())
                    )
            conn.commit()
            return claimed

    def claim_email_outbox_by_id(
        self, outbox_id: int, *, worker_id: str, lease_seconds: int = 120
    ) -> List[Dict]:
        """Atomically lease one due message for an immediate request-triggered attempt."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()
            if not row or row["status"] not in {"pending", "retrying"}:
                conn.commit()
                return []
            if row["next_attempt_at"] and str(row["next_attempt_at"]) > datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"):
                conn.commit()
                return []
            validate_transition("communication", row["status"], "sending")
            cursor = conn.execute(
                """UPDATE email_outbox
                   SET status = 'sending', lease_owner = ?, lease_until = datetime('now', ?),
                       row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ? AND status IN ('pending', 'retrying')""",
                (worker_id, f"+{max(1, int(lease_seconds))} seconds", outbox_id, row["row_version"]),
            )
            claimed = []
            if cursor.rowcount == 1:
                claimed.append(dict(conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()))
            conn.commit()
            return claimed

    def get_due_email_outbox(self, limit: int = 20) -> List[Dict]:
        """Return queued emails that are ready for another delivery attempt."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                """
                SELECT *
                FROM email_outbox
                WHERE status IN ('pending', 'retrying')
                  AND COALESCE(next_attempt_at, CURRENT_TIMESTAMP) <= CURRENT_TIMESTAMP
                ORDER BY next_attempt_at ASC, id ASC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            )
            return [dict(row) for row in cursor.fetchall()]

    def get_email_outbox_by_id(self, outbox_id: int) -> Optional[Dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()
            return dict(row) if row else None

    def mark_email_outbox_sent(
        self, outbox_id: int, *, worker_id: str = "", provider_message_id: str = ""
    ) -> None:
        """Mark a queued email as delivered."""
        with self._connect() as conn:
            current = conn.execute("SELECT status FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()
            if not current:
                raise ValueError("Outbox message not found")
            validate_transition("communication", current[0], "sent")
            conn.execute(
                """
                UPDATE email_outbox
                SET status = 'sent',
                    attempts = attempts + 1,
                    last_error = NULL,
                    sent_at = CURRENT_TIMESTAMP,
                    provider_message_id = NULLIF(?, ''),
                    delivery_status = 'accepted',
                    last_event_at = CURRENT_TIMESTAMP,
                    lease_owner = NULL,
                    lease_until = NULL,
                    row_version = row_version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND (? = '' OR lease_owner = ?)
                """,
                (provider_message_id, outbox_id, worker_id, worker_id),
            )
            attempt_number = int(conn.execute("SELECT attempts FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()[0])
            conn.execute(
                """INSERT INTO email_outbox_attempts
                   (outbox_id, attempt_number, worker_id, status) VALUES (?, ?, ?, 'sent')""",
                (outbox_id, attempt_number, worker_id or None),
            )
            conn.commit()

    def record_email_delivery_event(
        self, *, provider: str, provider_event_id: str, provider_message_id: str,
        event_type: str, recipient: str = "", detail: str = "", event_at: str,
    ) -> Dict[str, Any]:
        """Idempotently record a verified provider event and update its outbox message."""
        status_by_event = {
            "email.sent": "accepted",
            "email.delivered": "delivered",
            "email.delivery_delayed": "delayed",
            "email.bounced": "bounced",
            "email.complained": "complained",
        }
        delivery_status = status_by_event.get(event_type)
        if not delivery_status:
            raise ValueError("Unsupported email delivery event")
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                """INSERT INTO email_delivery_events
                   (provider, provider_event_id, provider_message_id, event_type,
                    recipient, detail, event_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(provider, provider_event_id) DO NOTHING""",
                (provider, provider_event_id, provider_message_id, event_type,
                 recipient or None, detail or None, event_at),
            )
            matched = conn.execute(
                "SELECT id, sent_to, delivery_status FROM email_outbox WHERE provider = ? AND provider_message_id = ?",
                (provider, provider_message_id),
            ).fetchone()
            primary_event = bool(
                matched and (not recipient or str(matched["sent_to"]).casefold() == recipient.casefold())
            )
            rank = {"queued": 0, "accepted": 1, "delayed": 2, "delivered": 3,
                    "bounced": 4, "complained": 5}
            should_advance = bool(
                primary_event
                and rank.get(delivery_status, 0) >= rank.get(str(matched["delivery_status"]), 0)
            )
            if cursor.rowcount and should_advance:
                conn.execute(
                    """UPDATE email_outbox
                       SET delivery_status = ?, delivery_detail = NULLIF(?, ''),
                           delivered_at = CASE WHEN ? = 'delivered' THEN ? ELSE delivered_at END,
                           last_event_at = ?, updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (delivery_status, detail, delivery_status, event_at, event_at, matched[0]),
                )
            conn.commit()
            return {"duplicate": cursor.rowcount == 0, "matched": bool(matched),
                    "delivery_status": delivery_status}

    def cancel_claimed_email_outbox(self, outbox_id: int, *, worker_id: str, reason: str) -> None:
        """Cancel a leased message whose underlying approved facts are now stale."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            current_row = conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()
            if not current_row:
                raise ValueError("Outbox message not found")
            current = dict(current_row)
            validate_transition("communication", current["status"], "cancelled")
            cursor = conn.execute(
                """UPDATE email_outbox
                   SET status = 'cancelled', last_error = ?, lease_owner = NULL, lease_until = NULL,
                       row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND status = 'sending' AND lease_owner = ?""",
                (reason, outbox_id, worker_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Outbox message lease changed before cancellation")
            updated = dict(conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone())
            self._append_audit_event_conn(
                conn, entity_type="communication", entity_id=outbox_id,
                event_type="stale_email_cancelled", actor="system", source="email_outbox",
                reason=reason, before=current, after=updated,
            )
            conn.commit()

    def reactivate_terminal_email_outbox(
        self,
        outbox_id: int,
        *,
        sent_to: str,
        subject: str,
        body: str,
        provider: str,
        next_attempt_at: str,
        actor: str,
        cc_recipients: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Reactivate a failed or cancelled message only after explicit operator review."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            current_row = conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()
            if not current_row:
                raise ValueError("Outbox message not found")
            current = dict(current_row)
            if current["status"] not in {"failed", "dead_letter", "cancelled"}:
                return current
            validate_transition("communication", current["status"], "retrying")
            cursor = conn.execute(
                """UPDATE email_outbox
                   SET sent_to = ?, subject = ?, body = ?, provider = ?, cc_json = ?, status = 'retrying',
                       attempts = 0, next_attempt_at = ?, last_error = NULL, dead_letter_at = NULL,
                       sent_at = NULL, lease_owner = NULL, lease_until = NULL,
                       row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (
                    sent_to, subject, body, provider,
                    dumps(list(cc_recipients or []), ensure_ascii=False) if cc_recipients else None,
                    next_attempt_at, outbox_id, current["row_version"],
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Outbox message changed before reapproval")
            updated = dict(conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone())
            self._append_audit_event_conn(
                conn, entity_type="communication", entity_id=outbox_id,
                event_type="terminal_email_reapproved", actor=actor or "operator", source="planning",
                reason="Operator reviewed and reapproved the guest release notice.",
                before=current, after=updated,
            )
            conn.commit()
            return updated

    def mark_email_outbox_retry(
        self,
        outbox_id: int,
        *,
        attempts: int,
        next_attempt_at: str,
        last_error: str,
        status: str = "retrying",
        worker_id: str = "",
    ) -> None:
        """Update a queued email after a failed attempt."""
        with self._connect() as conn:
            current = conn.execute("SELECT status FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()
            if not current:
                raise ValueError("Outbox message not found")
            status = validate_transition("communication", current[0], status)
            conn.execute(
                """
                UPDATE email_outbox
                SET status = ?,
                    attempts = ?,
                    next_attempt_at = ?,
                    last_error = ?,
                    dead_letter_at = CASE WHEN ? = 'dead_letter' THEN CURRENT_TIMESTAMP ELSE dead_letter_at END,
                    lease_owner = NULL,
                    lease_until = NULL,
                    row_version = row_version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND (? = '' OR lease_owner = ?)
                """,
                (status, attempts, next_attempt_at, last_error, status, outbox_id, worker_id, worker_id),
            )
            conn.execute(
                """INSERT INTO email_outbox_attempts
                   (outbox_id, attempt_number, worker_id, status, error)
                   VALUES (?, ?, ?, ?, ?)""",
                (outbox_id, attempts, worker_id or None, status, last_error or None),
            )
            conn.commit()

    def get_email_outbox_health(self) -> Dict[str, int]:
        """Return operator-facing queue health counts."""
        with self._connect() as conn:
            rows = conn.execute("SELECT status, COUNT(*) FROM email_outbox GROUP BY status").fetchall()
            health = {str(status): int(count) for status, count in rows}
            health["overdue"] = int(
                conn.execute(
                    """SELECT COUNT(*) FROM email_outbox
                       WHERE status IN ('pending', 'retrying') AND next_attempt_at < datetime('now', '-5 minutes')"""
                ).fetchone()[0]
            )
            return health

    def list_email_outbox_failures(self, limit: int = 50) -> List[Dict]:
        """Return delivery metadata for operator review without message bodies."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT id, interview_id, email_type, sent_to, subject, provider,
                          status, attempts, max_attempts, last_error, created_at,
                          updated_at, dead_letter_at, correlation_id, row_version
                   FROM email_outbox
                   WHERE status IN ('failed', 'dead_letter')
                   ORDER BY COALESCE(dead_letter_at, updated_at) DESC, id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_recent_email_deliveries(self, limit: int = 50) -> List[Dict]:
        """Return message metadata and real provider delivery state for Operations."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT id, email_type, sent_to, subject, provider, status, delivery_status,
                          provider_message_id, delivery_detail, attempts, created_at, sent_at,
                          delivered_at, last_event_at
                   FROM email_outbox
                   ORDER BY COALESCE(last_event_at, updated_at, created_at) DESC, id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_booking_confirmation_preflight_failures(self, limit: int = 50) -> List[Dict]:
        """Return booking emails that could not enter the delivery pipeline.

        An outbox item without a usable recipient must never be retried
        automatically. A later successful manual confirmation clears this alert.
        """
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT log.id, log.interview_id, log.reminder_type AS email_type,
                          log.sent_to, '' AS subject, log.provider, log.status,
                          0 AS attempts, 0 AS max_attempts, log.notes AS last_error,
                          log.sent_at AS created_at, log.sent_at AS updated_at,
                          NULL AS dead_letter_at, NULL AS correlation_id,
                          0 AS row_version, 'preflight' AS failure_source
                   FROM reminder_log AS log
                   WHERE log.reminder_type = 'booking_confirmation'
                     AND log.status = 'unavailable'
                     AND NOT EXISTS (
                         SELECT 1 FROM reminder_log AS later
                         WHERE later.interview_id = log.interview_id
                           AND later.reminder_type = 'booking_confirmation'
                           AND later.status = 'sent'
                           AND later.id > log.id
                     )
                   ORDER BY log.id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_public_bookings_missing_confirmation(
        self, *, grace_minutes: int = 5, limit: int = 50, include_historical: bool = False
    ) -> List[Dict]:
        """Return confirmed public bookings that never entered the email pipeline.

        The grace period avoids racing the live booking request between the
        interview commit and its confirmation delivery record.
        """
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT interview.*
                   FROM interviews AS interview
                   WHERE interview.notes LIKE '%through the Mirror Talk guest booking flow.%'
                     AND (? = 1 OR datetime(interview.created_at) >= COALESCE(
                         (SELECT datetime(applied_at) FROM schema_migrations WHERE version = 34),
                         datetime(interview.created_at)
                     ))
                     AND datetime(interview.created_at) <= datetime('now', ?)
                     AND datetime(interview.scheduled_for) >= datetime('now')
                     AND LOWER(COALESCE(interview.status, '')) != 'cancelled'
                     AND NOT EXISTS (
                         SELECT 1 FROM reminder_log AS log
                         WHERE log.interview_id = interview.id
                           AND log.reminder_type = 'booking_confirmation'
                     )
                     AND NOT EXISTS (
                         SELECT 1 FROM email_outbox AS outbox
                         WHERE outbox.interview_id = interview.id
                           AND outbox.email_type = 'booking_confirmation'
                     )
                   ORDER BY datetime(interview.scheduled_for), interview.id
                   LIMIT ?""",
                (int(include_historical), f"-{max(0, int(grace_minutes))} minutes", max(1, int(limit))),
            ).fetchall()
            return [dict(row) for row in rows]

    def retry_dead_letter_email(self, outbox_id: int) -> Dict[str, Any]:
        """Return one terminal failure to the retry queue after operator review."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            current_row = conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone()
            if not current_row:
                raise ValueError("Outbox message not found")
            current = dict(current_row)
            validate_transition("communication", current["status"], "retrying")
            cursor = conn.execute(
                """UPDATE email_outbox
                   SET status = 'retrying', next_attempt_at = CURRENT_TIMESTAMP,
                       last_error = NULL, dead_letter_at = NULL,
                       lease_owner = NULL, lease_until = NULL,
                       row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND row_version = ?""",
                (outbox_id, current["row_version"]),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Outbox message was changed by another request")
            updated = dict(conn.execute("SELECT * FROM email_outbox WHERE id = ?", (outbox_id,)).fetchone())
            self._append_audit_event_conn(
                conn,
                entity_type="communication",
                entity_id=outbox_id,
                event_type="dead_letter_retried",
                actor="operator",
                source="operations",
                before=current,
                after=updated,
            )
            conn.commit()
            return updated

    def start_automation_run(self, automation_type: str, *, worker_id: str = "", correlation_id: str = "") -> int:
        """Record the start of an observable automation execution."""
        with self._connect() as conn:
            cursor = conn.execute(
                """INSERT INTO automation_runs (automation_type, correlation_id, worker_id, status)
                   VALUES (?, ?, ?, 'running')""",
                (automation_type, correlation_id or None, worker_id or None),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def finish_automation_run(
        self,
        run_id: int,
        *,
        status: str,
        checked: int = 0,
        succeeded: int = 0,
        failed: int = 0,
        details: Any = None,
    ) -> None:
        """Finalize automation metrics for operational review."""
        with self._connect() as conn:
            cursor = conn.execute(
                """UPDATE automation_runs
                   SET status = ?, checked_count = ?, succeeded_count = ?, failed_count = ?,
                       details_json = ?, finished_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND finished_at IS NULL""",
                (
                    status,
                    int(checked),
                    int(succeeded),
                    int(failed),
                    dumps(details, ensure_ascii=False, default=str, sort_keys=True) if details is not None else None,
                    run_id,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Automation run was already finalized or does not exist")

    def latest_automation_run(self, automation_type: str) -> Optional[Dict[str, Any]]:
        """Return the most recent run for one automation type, including parsed details."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM automation_runs WHERE automation_type = ? ORDER BY id DESC LIMIT 1",
                (automation_type,),
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            raw_details = result.pop("details_json", None)
            if raw_details:
                try:
                    result["details"] = loads(raw_details)
                except (TypeError, ValueError):
                    result["details"] = {}
            else:
                result["details"] = {}
            return result
            conn.commit()

    def get_email_outbox_count(self) -> int:
        """Return the number of pending or retryable queued emails."""
        with self._connect() as conn:
            cursor = conn.execute(
                "SELECT COUNT(*) FROM email_outbox WHERE status IN ('pending', 'retrying')"
            )
            return int(cursor.fetchone()[0])

    def list_release_heads_up_outbox(self) -> Dict[str, Dict[str, Any]]:
        """Return the latest pre-release notice for each episode correlation key."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT * FROM email_outbox
                   WHERE email_type = 'episode_release_heads_up'
                     AND correlation_id LIKE 'episode:%'
                   ORDER BY id DESC"""
            ).fetchall()
        latest: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            item = dict(row)
            latest.setdefault(str(item.get("correlation_id") or ""), item)
        return latest

    def get_reminder_log(self, interview_id: Optional[int] = None) -> List[Dict]:
        """Return reminder log entries, optionally for a single interview."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            if interview_id is None:
                cursor = conn.execute("SELECT * FROM reminder_log ORDER BY sent_at DESC, id DESC")
            else:
                cursor = conn.execute(
                    "SELECT * FROM reminder_log WHERE interview_id = ? ORDER BY sent_at DESC, id DESC",
                    (interview_id,),
                )
            return [dict(row) for row in cursor.fetchall()]

    def get_operations_stats(self) -> Dict[str, int]:
        """Return a small summary of podcast operations records."""
        with self._connect() as conn:
            interviews_total = conn.execute("SELECT COUNT(*) FROM interviews").fetchone()[0]
            interviews_pending_confirmation = conn.execute(
                "SELECT COUNT(*) FROM interviews WHERE confirmation_status = 'pending'"
            ).fetchone()[0]
            episodes_total = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            episodes_scheduled = conn.execute(
                "SELECT COUNT(*) FROM episodes WHERE release_status = 'scheduled'"
            ).fetchone()[0]
            reminders_sent = conn.execute("SELECT COUNT(*) FROM reminder_log").fetchone()[0]

        return {
            "interviews_total": interviews_total,
            "interviews_pending_confirmation": interviews_pending_confirmation,
            "episodes_total": episodes_total,
            "episodes_scheduled": episodes_scheduled,
            "reminders_sent": reminders_sent,
        }
    
    # ==================== Status Management ====================
    
    def mark_guest_processed(self, guest_id: int) -> None:
        """Mark a guest as processed."""
        self._update_guest_lifecycle(guest_id, is_processed=True, event_type="marked_processed")
    
    def mark_guest_unprocessed(self, guest_id: int) -> None:
        """Mark a guest as unprocessed."""
        self._update_guest_lifecycle(guest_id, is_processed=False, event_type="marked_unprocessed")
    
    def accept_guest_with_email(self, guest_id: int, custom_message: str = "") -> None:
        """Mark guest as accepted and record email sent."""
        self._update_guest_lifecycle(
            guest_id,
            is_processed=True,
            email_status="accepted",
            email_sent_at=datetime.now(timezone.utc).isoformat(),
            event_type="accepted_email_sent",
            reason=custom_message,
        )
    
    def reject_guest_with_email(self, guest_id: int, custom_message: str = "") -> None:
        """Mark guest as rejected and record email sent."""
        self._update_guest_lifecycle(
            guest_id,
            is_processed=True,
            email_status="rejected",
            email_sent_at=datetime.now(timezone.utc).isoformat(),
            event_type="declined_email_sent",
            reason=custom_message,
        )

    def accept_guest_without_email(self, guest_id: int) -> None:
        """Mark guest as accepted without sending an email."""
        self._update_guest_lifecycle(
            guest_id, is_processed=True, email_status="accepted", email_sent_at=None, event_type="accepted"
        )

    def reject_guest_without_email(self, guest_id: int) -> None:
        """Mark guest as rejected without sending an email."""
        self._update_guest_lifecycle(
            guest_id, is_processed=True, email_status="rejected", email_sent_at=None, event_type="declined"
        )
    
    def skip_guest(self, guest_id: int, reason: str = "") -> None:
        """Mark guest as skipped without sending email."""
        self._update_guest_lifecycle(
            guest_id, is_processed=True, email_status="skipped", skip_reason=reason, event_type="skipped", reason=reason
        )

    def _update_guest_lifecycle(
        self,
        guest_id: int,
        *,
        is_processed: bool,
        event_type: str,
        email_status: Any = ...,
        email_sent_at: Any = ...,
        skip_reason: Any = ...,
        reason: str = "",
    ) -> None:
        """Apply an attributed, optimistic guest lifecycle projection update."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM guests WHERE id = ?", (guest_id,)).fetchone()
            if not row:
                raise ValueError("Guest not found")
            before = dict(row)
            updates = {"is_processed": bool(is_processed)}
            if email_status is not ...:
                updates["email_status"] = email_status
            if email_sent_at is not ...:
                updates["email_sent_at"] = email_sent_at
            if skip_reason is not ...:
                updates["skip_reason"] = skip_reason
            assignments = ", ".join(f"{column} = ?" for column in updates)
            cursor = conn.execute(
                f"""UPDATE guests SET {assignments}, row_version = row_version + 1,
                       updated_at = CURRENT_TIMESTAMP WHERE id = ? AND row_version = ?""",
                (*updates.values(), guest_id, before["row_version"]),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Guest was changed by another request")
            after = dict(conn.execute("SELECT * FROM guests WHERE id = ?", (guest_id,)).fetchone())
            self._append_audit_event_conn(
                conn,
                entity_type="guest",
                entity_id=guest_id,
                event_type=event_type,
                actor="operator",
                source="guest_dashboard",
                reason=reason,
                before=before,
                after=after,
            )
            conn.commit()
    
    # ==================== Statistics ====================
    
    def get_stats(self) -> Dict[str, int]:
        """Get guest statistics."""
        with self._connect() as conn:
            cursor = conn.execute("""
                SELECT 
                    COUNT(*) as total,
                    SUM(CASE WHEN is_processed = 1 THEN 1 ELSE 0 END) as processed,
                    SUM(CASE WHEN is_processed = 0 THEN 1 ELSE 0 END) as unprocessed
                FROM guests
            """)
            row = cursor.fetchone()
            return {
                "total": row[0] or 0,
                "processed": row[1] or 0,
                "unprocessed": row[2] or 0
            }
    
    def get_email_stats(self) -> Dict[str, int]:
        """Get email-related statistics."""
        with self._connect() as conn:
            cursor = conn.execute("""
                SELECT 
                    COUNT(CASE WHEN email_status IS NOT NULL THEN 1 END) as total_emails,
                    COUNT(CASE WHEN email_status = 'accepted' THEN 1 END) as accepted_emails,
                    COUNT(CASE WHEN email_status = 'rejected' THEN 1 END) as rejected_emails,
                    COUNT(CASE WHEN email_status = 'skipped' THEN 1 END) as skipped_guests
                FROM guests
            """)
            row = cursor.fetchone()
            return {
                "total_emails": row[0] or 0,
                "accepted_emails": row[1] or 0,
                "rejected_emails": row[2] or 0,
                "skipped_guests": row[3] or 0
            }
    
    # ==================== Import Operations ====================
    
    def import_from_file(self, file_path: str, encoding: str = 'utf-8', source_name: Optional[str] = None) -> Dict[str, int]:
        """
        Import guest data from CSV or Excel file.
        
        Args:
            file_path: Path to the file
            encoding: Encoding for CSV files
            
        Returns:
            Dictionary with import statistics
        """
        stats = {'imported': 0, 'updated': 0, 'skipped': 0, 'errors': 0}
        
        # Read file
        df = self.file_reader.read_file(file_path, encoding)
        if df is None or df.empty:
            logger.error("Could not read file or file is empty")
            stats['errors'] += 1
            return stats
        
        logger.info("Read file with %d rows and columns: %s", len(df), list(df.columns))
        
        # Process each row
        for index, row in df.iterrows():
            try:
                if not _row_has_non_empty_values(row):
                    logger.info("Row %d: Skipped blank row", index + 1)
                    stats['skipped'] += 1
                    continue

                guest_data = self.mapper.clean_guest_data(row)
                guest_data['original_file_name'] = Path(source_name or file_path).name
                guest_data['original_data'] = dumps(
                    _clean_import_row_dict(row.fillna("").to_dict()),
                    ensure_ascii=False,
                    default=str,
                )
                
                # Validate data
                is_valid, error_msg = self.mapper.validate_guest_data(guest_data)
                if not is_valid:
                    logger.warning("Row %d: %s", index + 1, error_msg)
                    stats['skipped'] += 1
                    continue
                
                # Check if guest exists
                existing_guest = self.find_existing_guest(guest_data)
                
                if existing_guest:
                    # Update existing guest while preserving status
                    if guest_data.get("marketing_opt_in") is None:
                        guest_data["marketing_opt_in"] = existing_guest.get("marketing_opt_in", False)
                    guest_data['is_processed'] = existing_guest['is_processed']
                    guest_data['email_status'] = existing_guest.get('email_status')
                    guest_data['email_sent_at'] = existing_guest.get('email_sent_at')
                    guest_data['skip_reason'] = existing_guest.get('skip_reason')
                    guest_data['original_file_name'] = _prefer_existing_metadata(
                        existing_guest.get('original_file_name'),
                        guest_data.get('original_file_name'),
                    )
                    guest_data['original_data'] = _prefer_existing_metadata(
                        existing_guest.get('original_data'),
                        guest_data.get('original_data'),
                    )
                    
                    # Update email if new one is better
                    if self.mapper.should_update_email(existing_guest['email'], guest_data['email']):
                        logger.info("Row %d: Updating email for %s", index + 1, guest_data['full_name'])
                    
                    self.update_guest_by_id(existing_guest['id'], guest_data)
                    stats['updated'] += 1
                    logger.info("Row %d: Updated guest %s", index + 1, guest_data['full_name'])
                else:
                    guest_id, action = self.upsert_guest(guest_data)
                    if action == "updated":
                        stats['updated'] += 1
                        logger.info("Row %d: Matched and updated guest %s (id=%s)", index + 1, guest_data['full_name'], guest_id)
                    else:
                        stats['imported'] += 1
                        logger.info("Row %d: Imported new guest %s", index + 1, guest_data['full_name'])
                    
            except Exception as e:
                logger.error("Row %d: Error processing row - %s", index + 1, e)
                stats['errors'] += 1
                continue
        
        logger.info("Import completed. Stats: %s", stats)
        return stats
    
    # Legacy method names for compatibility
    def import_from_csv(self, file_path: str, encoding: str = 'utf-8') -> Dict[str, int]:
        """Import from CSV (legacy method, calls import_from_file)."""
        return self.import_from_file(file_path, encoding)
    
    def import_from_excel(self, file_path: str) -> Dict[str, int]:
        """Import from Excel (legacy method, calls import_from_file)."""
        return self.import_from_file(file_path)
    
    def add_guest_from_csv(self, file_path: str, encoding: str = 'utf-8') -> Dict[str, int]:
        """Add guests from CSV (legacy method, calls import_from_file)."""
        return self.import_from_file(file_path, encoding)
    
    def get_guest_stats(self) -> Dict[str, int]:
        """Get guest statistics (legacy method, calls get_stats)."""
        return self.get_stats()
    
    def clean_database(self) -> Dict[str, int]:
        """
        Clean database by removing duplicates and fixing data issues.
        
        Returns:
            Dictionary with cleanup statistics
        """
        stats = {'removed': 0, 'fixed': 0, 'episodes_removed': 0, 'episodes_merged': 0}
        
        with self._connect() as conn:
            # Find and remove duplicate guests (same name and email)
            cursor = conn.execute("""
                SELECT full_name, email, COUNT(*) as count, GROUP_CONCAT(id) as ids
                FROM guests
                WHERE full_name IS NOT NULL AND email IS NOT NULL
                GROUP BY LOWER(full_name), LOWER(email)
                HAVING count > 1
            """)
            
            for row in cursor.fetchall():
                ids = [int(id_str) for id_str in row[3].split(',')]
                # Keep the first one (oldest), delete the rest
                for guest_id in ids[1:]:
                    conn.execute("DELETE FROM guests WHERE id = ?", (guest_id,))
                    stats['removed'] += 1
            
            # Fix any NULL values in critical fields
            conn.execute("""
                UPDATE guests 
                SET is_processed = FALSE 
                WHERE is_processed IS NULL
            """)
            stats['fixed'] += conn.total_changes

            conn.row_factory = sqlite3.Row
            episode_rows = [dict(row) for row in conn.execute("SELECT * FROM episodes ORDER BY id ASC").fetchall()]
            for group in self._episode_duplicate_key_groups(episode_rows):
                merged = self._merge_duplicate_episode_rows(group)
                keep_id = int(merged["id"])
                fields = (
                    merged.get("guest_id"),
                    merged.get("interview_id"),
                    merged.get("guest_name"),
                    merged.get("guest_email"),
                    merged.get("website"),
                    merged.get("episode_title"),
                    merged.get("working_title") or merged.get("episode_title"),
                    merged.get("published_title"),
                    merged.get("topic"),
                    merged.get("category"),
                    merged.get("interview_date"),
                    merged.get("recording_date"),
                    merged.get("release_date"),
                    merged.get("release_status", "unplanned"),
                    merged.get("production_status", "idea"),
                    merged.get("promotion_status", "unknown"),
                    merged.get("priority_score", 0),
                    merged.get("recommendation_reason"),
                    merged.get("legacy_episode_number"),
                    merged.get("riverside_status"),
                    merged.get("source_file_name"),
                    merged.get("source_type"),
                    merged.get("show_notes_url"),
                    merged.get("release_files_url"),
                    merged.get("transcript_text"),
                    merged.get("transcript_source_id"),
                    merged.get("transcript_synced_at"),
                    merged.get("transcript_match_method"),
                    merged.get("transcript_match_score"),
                    merged.get("outreach_plan"),
                    merged.get("ai_monthly_angle_state"),
                    merged.get("ai_monthly_angle_theme"),
                    merged.get("notes"),
                    merged.get("owner"),
                    merged.get("editorial_disposition", "active"),
                    merged.get("original_planned_release_date"),
                    keep_id,
                )
                conn.execute(
                    """
                    UPDATE episodes SET
                        guest_id = ?, interview_id = ?, guest_name = ?, guest_email = ?, website = ?, episode_title = ?, working_title = ?, published_title = ?,
                        topic = ?, category = ?, interview_date = ?, recording_date = ?, release_date = ?,
                        release_status = ?, production_status = ?, promotion_status = ?, priority_score = ?, recommendation_reason = ?,
                        legacy_episode_number = ?, riverside_status = ?, source_file_name = ?, source_type = ?,
                        show_notes_url = ?, release_files_url = ?, transcript_text = ?, transcript_source_id = ?, transcript_synced_at = ?,
                        transcript_match_method = ?, transcript_match_score = ?, outreach_plan = ?, ai_monthly_angle_state = ?,
                        ai_monthly_angle_theme = ?, notes = ?, owner = ?, editorial_disposition = ?, original_planned_release_date = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    fields,
                )
                duplicate_ids = [int(row["id"]) for row in group if int(row["id"]) != keep_id]
                for duplicate_id in duplicate_ids:
                    conn.execute("DELETE FROM episodes WHERE id = ?", (duplicate_id,))
                    stats["episodes_removed"] += 1
                if duplicate_ids:
                    stats["episodes_merged"] += 1

            conn.commit()

        logger.info("Database cleaned. Stats: %s", stats)
        return stats
