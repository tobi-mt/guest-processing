"""Owned-audience newsletter subscribers, imports, suppressions and campaigns."""

from __future__ import annotations

import csv
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from html import escape, unescape
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote, urlencode, urlsplit

from guest_database_manager.db_connection import connect_database
from guest_database_manager.social_funnel import (
    FunnelStore,
    is_bot_user_agent,
    is_valid_subscriber_email,
    normalize_email,
)
from guest_database_manager.social_text import plain_line
from guest_database_manager.newsletter_editorial import (
    build_issue_plan,
    render_issue_html,
    render_issue_text,
)
from guest_database_manager.resend_broadcasts import (
    DEFAULT_SEGMENT_NAME as DEFAULT_BROADCAST_SEGMENT_NAME,
    ResendBroadcastsClient,
    ResendBroadcastsError,
    ResendBroadcastsPermissionError,
)
from guest_database_manager.newsletter_seasons import seasonal_calendar

logger = logging.getLogger(__name__)
_DEV_TRACKING_SECRET = secrets.token_urlsafe(32)

MAX_IMPORT_ROWS = 50_000
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_CAMPAIGN_BODY = 50_000
PUBLIC_URL_ENV = "MIRROR_TALK_PUBLIC_URL"
DEFAULT_PUBLIC_URL = "https://go.mirrortalkpodcast.com"
SEND_DELAY_ENV = "MIRROR_TALK_NEWSLETTER_SEND_DELAY_SECONDS"
TRACKING_SECRET_ENV = "MIRROR_TALK_NEWSLETTER_TRACKING_SECRET"
RESEND_WEBHOOK_SECRET_ENV = "MIRROR_TALK_RESEND_WEBHOOK_SECRET"
SEND_MODE_ENV = "MIRROR_TALK_NEWSLETTER_SEND_MODE"
AUTOMATION_CATCHUP_HOURS_ENV = "MIRROR_TALK_NEWSLETTER_CATCHUP_HOURS"
DEFAULT_AUTOMATION_CATCHUP_HOURS = 48.0
AUTOMATION_LOCK_LEASE_SECONDS = 1800
NEWSLETTER_LEARNING_MIN_IMPRESSIONS = 20
NEWSLETTER_LEARNING_MAX_BOOST = 0.25
BROADCAST_API_KEY_ENV = "MIRROR_TALK_RESEND_BROADCASTS_API_KEY"
BROADCAST_SEGMENT_ID_ENV = "MIRROR_TALK_RESEND_SEGMENT_ID"
BROADCAST_SEGMENT_NAME_ENV = "MIRROR_TALK_RESEND_SEGMENT_NAME"
_LINK_HREF_RE = re.compile(r'(<a\b[^>]*?\bhref\s*=\s*)(["\'])(.*?)\2', re.IGNORECASE | re.DOTALL)
_URL_RE = re.compile(r'https?://[^\s<>"\']+')

WORDPRESS_ACTIVE_STATUSES = {"subscribed", "subscriber", "active"}
WORDPRESS_SUPPRESSION_STATUSES = {
    "not subscribed": "wordpress_not_subscribed",
    "unsubscribed": "wordpress_unsubscribed",
    "opted out": "wordpress_opted_out",
    "bounced": "wordpress_bounced",
    "hard bounced": "wordpress_hard_bounced",
    "emails paused": "wordpress_emails_paused",
    "paused": "wordpress_emails_paused",
    "not sending": "wordpress_not_sending",
}


class NewsletterError(ValueError):
    """A safe operator-facing newsletter validation error."""


def _stamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _new_unsubscribe_token() -> str:
    return secrets.token_urlsafe(32)


class NewsletterService:
    """Manage subscriber consent, permanent suppression, imports and campaigns."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        email_manager_factory: Optional[Callable[[], Any]] = None,
        public_url: Optional[Callable[[], str]] = None,
        send_delay_seconds: Optional[float] = None,
        broadcast_client_factory: Optional[Callable[[], Any]] = None,
    ):
        self.db_path = str(db_path)
        self._email_manager_factory = email_manager_factory
        self._public_url = public_url
        self._broadcast_client_factory = broadcast_client_factory
        if send_delay_seconds is None:
            try:
                send_delay_seconds = float(os.environ.get(SEND_DELAY_ENV, "0.55") or 0.55)
            except (TypeError, ValueError):
                send_delay_seconds = 0.55
        self._send_delay_seconds = max(0.0, float(send_delay_seconds))

    # ------------------------------------------------------------------ helpers
    def _base_url(self) -> str:
        if self._public_url is not None:
            try:
                value = str(self._public_url() or "").strip().rstrip("/")
                if value:
                    return value
            except Exception:
                pass
        return (os.environ.get(PUBLIC_URL_ENV, "").strip().rstrip("/") or DEFAULT_PUBLIC_URL)

    def _email_manager(self):
        if self._email_manager_factory is None:
            return None
        try:
            return self._email_manager_factory()
        except Exception:
            return None

    @staticmethod
    def _audit(
        conn, *, entity_type: str, entity_id: Any, event_type: str, actor: str,
        reason: str = "", before: Any = None, after: Any = None,
    ) -> None:
        conn.execute(
            """INSERT INTO audit_events
               (entity_type, entity_id, event_type, actor, source, reason, before_json, after_json)
               VALUES (?, ?, ?, ?, 'newsletter', ?, ?, ?)""",
            (
                entity_type, str(entity_id), event_type, actor or "system", reason or None,
                json.dumps(before, ensure_ascii=False, sort_keys=True) if before is not None else None,
                json.dumps(after, ensure_ascii=False, sort_keys=True) if after is not None else None,
            ),
        )

    @staticmethod
    def _suppression_reason(conn, normalized_email: str) -> str:
        row = conn.execute(
            "SELECT reason FROM newsletter_suppressions WHERE normalized_email = ?",
            (normalized_email,),
        ).fetchone()
        return str(row[0]) if row else ""

    @staticmethod
    def _ensure_subscriber_token(conn, subscriber_id: int, current_token: str = "") -> str:
        token = str(current_token or "").strip()
        if token:
            return token
        token = _new_unsubscribe_token()
        conn.execute(
            "UPDATE newsletter_subscribers SET unsubscribe_token = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (token, int(subscriber_id)),
        )
        return token

    @staticmethod
    def _suppress_conn(
        conn, *, email: str, normalized: str, reason: str, source: str, actor: str,
    ) -> bool:
        created = conn.execute(
            "SELECT 1 FROM newsletter_suppressions WHERE normalized_email = ?",
            (normalized,),
        ).fetchone() is None
        conn.execute(
            """INSERT INTO newsletter_suppressions
               (normalized_email, email, reason, source, actor)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(normalized_email) DO UPDATE SET
                   updated_at = CURRENT_TIMESTAMP,
                   email = excluded.email,
                   source = CASE WHEN newsletter_suppressions.source = '' THEN excluded.source ELSE newsletter_suppressions.source END""",
            (normalized, email[:254], reason[:120], source[:120], actor[:120]),
        )
        conn.execute(
            """UPDATE newsletter_subscribers
               SET status = 'unsubscribed', updated_at = CURRENT_TIMESTAMP
               WHERE normalized_email = ?""",
            (normalized,),
        )
        return created

    # --------------------------------------------------------------- audience
    def sync_guest_opt_ins(self, *, actor: str = "newsletter-sync") -> Dict[str, Any]:
        """Bring explicit guest newsletter opt-ins into the subscriber audience.

        Guests without ``marketing_opt_in=1`` are never enrolled. Suppressed and
        previously unsubscribed addresses are never re-subscribed.
        """
        added = updated = skipped_suppressed = skipped_unsubscribed = invalid = 0
        seen: set[str] = set()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            guests = conn.execute(
                """SELECT id, COALESCE(NULLIF(TRIM(full_name), ''), TRIM(COALESCE(name, ''))) AS full_name,
                          email
                   FROM guests
                   WHERE marketing_opt_in = 1 AND TRIM(COALESCE(email, '')) != ''
                   ORDER BY id"""
            ).fetchall()
            for guest in guests:
                email = str(guest["email"] or "").strip()
                normalized = normalize_email(email)
                if not is_valid_subscriber_email(email) or normalized in seen:
                    if not is_valid_subscriber_email(email):
                        invalid += 1
                    continue
                seen.add(normalized)
                if self._suppression_reason(conn, normalized):
                    skipped_suppressed += 1
                    continue
                existing = conn.execute(
                    "SELECT id, status, unsubscribe_token, name FROM newsletter_subscribers WHERE normalized_email = ?",
                    (normalized,),
                ).fetchone()
                name = plain_line(guest["full_name"])[:160]
                if existing:
                    if str(existing["status"]) != "subscribed":
                        skipped_unsubscribed += 1
                        continue
                    token = self._ensure_subscriber_token(conn, int(existing["id"]), existing["unsubscribe_token"])
                    if name and not str(existing["name"] or "").strip():
                        conn.execute(
                            "UPDATE newsletter_subscribers SET name = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                            (name, int(existing["id"])),
                        )
                    if token and (not existing["unsubscribe_token"] or (name and not existing["name"])):
                        updated += 1
                    continue
                conn.execute(
                    """INSERT INTO newsletter_subscribers
                       (email, normalized_email, name, source, status, consent_basis, unsubscribe_token)
                       VALUES (?, ?, ?, 'guest-opt-in', 'subscribed', 'guest_marketing_opt_in', ?)""",
                    (email[:254], normalized, name, _new_unsubscribe_token()),
                )
                added += 1
            conn.commit()
        return {
            "status": "ok",
            "added": added,
            "updated": updated,
            "skipped_suppressed": skipped_suppressed,
            "skipped_unsubscribed": skipped_unsubscribed,
            "invalid": invalid,
        }

    def sync_guest_profiles(
        self, *, actor: str = "newsletter-sync", confirm: bool = False,
    ) -> Dict[str, Any]:
        """Add every active guest profile with a valid email to the audience.

        Every newsletter already carries a one-click unsubscribe link and
        List-Unsubscribe headers. Permanent suppressions and prior unsubscribes
        are never overridden, invalid or missing addresses are skipped, and
        merged duplicate identities are ignored.
        """
        if not confirm:
            raise NewsletterError(
                "Confirm adding all active guest profiles to the newsletter audience."
            )
        added = updated = skipped_suppressed = skipped_unsubscribed = 0
        invalid = skipped_duplicate = skipped_merged = 0
        seen: set[str] = set()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            guests = conn.execute(
                """SELECT id,
                          COALESCE(NULLIF(TRIM(full_name), ''), TRIM(COALESCE(name, ''))) AS full_name,
                          email, identity_status
                   FROM guests
                   ORDER BY id"""
            ).fetchall()
            for guest in guests:
                identity_status = str(guest["identity_status"] or "active").strip().casefold()
                if identity_status in {"merged", "deleted"}:
                    skipped_merged += 1
                    continue
                email = str(guest["email"] or "").strip()
                normalized = normalize_email(email)
                if not is_valid_subscriber_email(email):
                    invalid += 1
                    continue
                if normalized in seen:
                    skipped_duplicate += 1
                    continue
                seen.add(normalized)
                if self._suppression_reason(conn, normalized):
                    skipped_suppressed += 1
                    continue
                existing = conn.execute(
                    "SELECT id, email, status, unsubscribe_token, name FROM newsletter_subscribers WHERE normalized_email = ?",
                    (normalized,),
                ).fetchone()
                name = plain_line(guest["full_name"])[:160]
                if existing:
                    if str(existing["status"]) != "subscribed":
                        skipped_unsubscribed += 1
                        continue
                    self._ensure_subscriber_token(conn, int(existing["id"]), existing["unsubscribe_token"])
                    next_name = name if name and not str(existing["name"] or "").strip() else str(existing["name"] or "")
                    next_email = email[:254] if email[:254] != str(existing["email"] or "") else str(existing["email"] or "")
                    if next_name != str(existing["name"] or "") or next_email != str(existing["email"] or ""):
                        conn.execute(
                            "UPDATE newsletter_subscribers SET email = ?, name = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                            (next_email, next_name, int(existing["id"])),
                        )
                        updated += 1
                    continue
                conn.execute(
                    """INSERT INTO newsletter_subscribers
                       (email, normalized_email, name, source, status, consent_basis, unsubscribe_token)
                       VALUES (?, ?, ?, 'guest-profile', 'subscribed', 'guest_relationship_opt_out', ?)""",
                    (email[:254], normalized, name, _new_unsubscribe_token()),
                )
                added += 1
            result: Dict[str, Any] = {
                "status": "ok",
                "added": added,
                "updated": updated,
                "skipped_suppressed": skipped_suppressed,
                "skipped_unsubscribed": skipped_unsubscribed,
                "skipped_duplicate": skipped_duplicate,
                "skipped_merged": skipped_merged,
                "invalid": invalid,
                "unique_valid_guests": len(seen),
            }
            if added or updated:
                cursor = conn.execute(
                    """INSERT INTO newsletter_imports
                       (filename, list_kind, actor, total_rows, summary_json)
                       VALUES ('Guest profiles', 'guest-profiles', ?, ?, ?)""",
                    (
                        actor[:120], len(guests),
                        json.dumps(result, ensure_ascii=False, sort_keys=True),
                    ),
                )
                import_id = int(cursor.lastrowid)
                self._audit(
                    conn, entity_type="newsletter_import", entity_id=import_id,
                    event_type="guest_profiles_synced", actor=actor,
                    after={**result, "import_id": import_id},
                )
                result["import_id"] = import_id
            conn.commit()
        return result

    def import_wordpress_csv(
        self, csv_text: str, *, filename: str = "", actor: str = "operator",
    ) -> Dict[str, Any]:
        """Import a WordPress subscriber export with permanent suppression rules.

        Only rows whose status is explicitly ``Subscribed`` become sendable.
        Unsubscribed, bounced, paused and not-sending rows are added to the
        permanent do-not-send list, and existing suppressions are never overridden
        by a later CSV import.
        """
        if not isinstance(csv_text, str) or not csv_text.strip():
            raise NewsletterError("Choose a non-empty WordPress subscriber CSV file.")
        if len(csv_text.encode("utf-8")) > MAX_IMPORT_BYTES:
            raise NewsletterError("The CSV file is larger than 5 MB; export a smaller list first.")
        text = csv_text.lstrip("\ufeff")
        try:
            reader = csv.DictReader(StringIO(text))
            headers = list(reader.fieldnames or [])
        except csv.Error as exc:
            raise NewsletterError("The uploaded file was not a valid CSV.") from exc
        if not headers:
            raise NewsletterError("The CSV file needs a header row.")
        header_map = {str(name or "").strip().casefold(): name for name in headers}
        email_key = header_map.get("email")
        status_key = header_map.get("email subscription") or header_map.get("subscription status") or header_map.get("status")
        name_key = header_map.get("name") or header_map.get("display name") or header_map.get("display_name") or header_map.get("first name")
        if not email_key or not status_key:
            raise NewsletterError("The CSV needs Email and Email subscription columns.")
        rows = list(reader)
        if len(rows) > MAX_IMPORT_ROWS:
            raise NewsletterError("The CSV contains more than 50,000 rows; split it into smaller imports.")

        stats: Dict[str, Any] = {
            "status": "ok",
            "filename": plain_line(filename)[:200],
            "total_rows": len(rows),
            "subscribed_added": 0,
            "subscribed_updated": 0,
            "suppressed_added": 0,
            "suppressed_existing": 0,
            "skipped_suppressed": 0,
            "skipped_unsubscribed": 0,
            "skipped_invalid_email": 0,
            "skipped_unknown_status": 0,
            "status_counts": {},
        }
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            for row in rows:
                email = str(row.get(email_key) or "").strip()
                raw_status = str(row.get(status_key) or "").strip()
                status = " ".join(raw_status.casefold().split())
                stats["status_counts"][status or "(blank)"] = int(stats["status_counts"].get(status or "(blank)", 0)) + 1
                if not is_valid_subscriber_email(email):
                    stats["skipped_invalid_email"] += 1
                    continue
                normalized = normalize_email(email)
                name = plain_line(row.get(name_key) or "")[:160] if name_key else ""
                if status in WORDPRESS_ACTIVE_STATUSES:
                    if self._suppression_reason(conn, normalized):
                        stats["skipped_suppressed"] += 1
                        continue
                    existing = conn.execute(
                        "SELECT id, status, unsubscribe_token FROM newsletter_subscribers WHERE normalized_email = ?",
                        (normalized,),
                    ).fetchone()
                    if existing:
                        if str(existing["status"]) != "subscribed":
                            self._suppress_conn(
                                conn, email=email, normalized=normalized,
                                reason="previously_unsubscribed", source="wordpress-import", actor=actor,
                            )
                            stats["skipped_suppressed"] += 1
                            continue
                        self._ensure_subscriber_token(conn, int(existing["id"]), existing["unsubscribe_token"])
                        conn.execute(
                            """UPDATE newsletter_subscribers
                               SET email = ?, name = CASE WHEN ? != '' THEN ? ELSE name END,
                                   source = 'wordpress-import', updated_at = CURRENT_TIMESTAMP
                               WHERE id = ?""",
                            (email[:254], name, name, int(existing["id"])),
                        )
                        stats["subscribed_updated"] += 1
                    else:
                        conn.execute(
                            """INSERT INTO newsletter_subscribers
                               (email, normalized_email, name, source, status, consent_basis, unsubscribe_token)
                               VALUES (?, ?, ?, 'wordpress-import', 'subscribed', 'wordpress_subscribed_export', ?)""",
                            (email[:254], normalized, name, _new_unsubscribe_token()),
                        )
                        stats["subscribed_added"] += 1
                    continue
                reason = WORDPRESS_SUPPRESSION_STATUSES.get(status)
                if reason:
                    created = self._suppress_conn(
                        conn, email=email, normalized=normalized,
                        reason=reason, source="wordpress-import", actor=actor,
                    )
                    if created:
                        stats["suppressed_added"] += 1
                    else:
                        stats["suppressed_existing"] += 1
                    continue
                stats["skipped_unknown_status"] += 1
            cursor = conn.execute(
                """INSERT INTO newsletter_imports
                   (filename, list_kind, actor, total_rows, summary_json)
                   VALUES (?, 'wordpress', ?, ?, ?)""",
                (
                    stats["filename"], actor[:120], len(rows),
                    json.dumps(stats, ensure_ascii=False, sort_keys=True),
                ),
            )
            import_id = int(cursor.lastrowid)
            self._audit(
                conn, entity_type="newsletter_import", entity_id=import_id,
                event_type="wordpress_csv_imported", actor=actor,
                after={key: value for key, value in stats.items() if key not in {"status_counts"}},
            )
            conn.commit()
        stats["import_id"] = import_id
        stats["guest_sync"] = self.sync_guest_opt_ins(actor=actor)
        return stats

    def suppress_email(
        self, email: str, *, reason: str = "manual_do_not_send",
        actor: str = "operator", source: str = "dashboard",
    ) -> Dict[str, Any]:
        address = str(email or "").strip()
        if not is_valid_subscriber_email(address):
            raise NewsletterError("Enter a valid email address to suppress.")
        normalized = normalize_email(address)
        safe_reason = plain_line(reason)[:120] or "manual_do_not_send"
        safe_source = plain_line(source)[:80] or "dashboard"
        with connect_database(self.db_path) as conn:
            created = self._suppress_conn(
                conn, email=address, normalized=normalized,
                reason=safe_reason, source=safe_source, actor=actor,
            )
            self._audit(
                conn, entity_type="newsletter_suppression", entity_id=normalized,
                event_type="suppressed", actor=actor, after={"reason": safe_reason, "created": created},
            )
            conn.commit()
        return {"status": "ok", "created": created, "reason": safe_reason}

    def unsubscribe_preview(self, token: str) -> Dict[str, Any]:
        """Return the subscriber shown on the unsubscribe confirmation page."""
        raw_token = str(token or "").strip()
        if not raw_token or len(raw_token) > 200:
            raise NewsletterError("This unsubscribe link is invalid or has expired.")
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            row = conn.execute(
                """SELECT email, name, status FROM newsletter_subscribers
                   WHERE unsubscribe_token = ?""",
                (raw_token,),
            ).fetchone()
        if not row:
            raise NewsletterError("This unsubscribe link is invalid or has expired.")
        email = str(row["email"] or "")
        local, _, domain = email.partition("@")
        masked = f"{local[:1]}***@{domain}" if domain else "***"
        return {
            "email": email,
            "masked_email": masked,
            "name": str(row["name"] or ""),
            "status": str(row["status"] or ""),
        }

    def unsubscribe_token(self, token: str, *, source: str = "unsubscribe-link") -> Dict[str, Any]:
        raw_token = str(token or "").strip()
        if not raw_token or len(raw_token) > 200:
            raise NewsletterError("This unsubscribe link is invalid or has expired.")
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            subscriber = conn.execute(
                "SELECT id, email, normalized_email, name, unsubscribe_token FROM newsletter_subscribers WHERE unsubscribe_token = ?",
                (raw_token,),
            ).fetchone()
            if not subscriber:
                raise NewsletterError("This unsubscribe link is invalid or has expired.")
            created = self._suppress_conn(
                conn, email=str(subscriber["email"]), normalized=str(subscriber["normalized_email"]),
                reason="unsubscribe", source=source, actor="subscriber",
            )
            self._audit(
                conn, entity_type="newsletter_subscriber", entity_id=int(subscriber["id"]),
                event_type="unsubscribed", actor="subscriber",
                after={"source": source, "suppression_created": created},
            )
            conn.commit()
        return {
            "status": "unsubscribed",
            "email": str(subscriber["email"]),
            "name": str(subscriber["name"] or ""),
        }

    # -------------------------------------------------------------- dashboards
    @staticmethod
    def _eligible_emails_conn(conn) -> set[str]:
        """Return active subscriber and guest opt-in emails not suppressed."""
        suppressed = {
            str(row[0]) for row in conn.execute("SELECT normalized_email FROM newsletter_suppressions")
        }
        emails: set[str] = set()
        for row in conn.execute(
            "SELECT normalized_email FROM newsletter_subscribers WHERE status = 'subscribed'"
        ):
            value = str(row[0] or "")
            if value and value not in suppressed:
                emails.add(value)
        for row in conn.execute(
            """SELECT email FROM guests
               WHERE marketing_opt_in = 1 AND TRIM(COALESCE(email, '')) != ''"""
        ):
            address = str(row[0] or "").strip()
            if is_valid_subscriber_email(address):
                normalized = normalize_email(address)
                if normalized not in suppressed:
                    emails.add(normalized)
        return emails

    def summary(self) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            subscriber_counts = {
                str(row["status"]): int(row["count"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS count FROM newsletter_subscribers GROUP BY status"
                )
            }
            source_counts = {
                str(row["source"]): int(row["count"])
                for row in conn.execute(
                    """SELECT source, COUNT(*) AS count FROM newsletter_subscribers
                       WHERE status = 'subscribed' GROUP BY source ORDER BY count DESC"""
                )
            }
            suppression_total = int(conn.execute("SELECT COUNT(*) FROM newsletter_suppressions").fetchone()[0])
            suppression_reasons = {
                str(row["reason"]): int(row["count"])
                for row in conn.execute(
                    "SELECT reason, COUNT(*) AS count FROM newsletter_suppressions GROUP BY reason ORDER BY count DESC"
                )
            }
            guest_total = int(conn.execute("SELECT COUNT(*) FROM guests").fetchone()[0])
            guest_with_email = int(conn.execute(
                "SELECT COUNT(*) FROM guests WHERE TRIM(COALESCE(email, '')) != ''"
            ).fetchone()[0])
            guest_opt_in = int(conn.execute(
                "SELECT COUNT(*) FROM guests WHERE marketing_opt_in = 1 AND TRIM(COALESCE(email, '')) != ''"
            ).fetchone()[0])
            eligible = len(self._eligible_emails_conn(conn))
            campaign_counts = {
                str(row["status"]): int(row["count"])
                for row in conn.execute("SELECT status, COUNT(*) AS count FROM newsletter_campaigns GROUP BY status")
            }
        manager = self._email_manager()
        sender_configured = bool(manager and manager.is_configured())
        return {
            "generated_at": _stamp(),
            "subscribers_total": int(subscriber_counts.get("subscribed", 0)) + int(subscriber_counts.get("unsubscribed", 0)),
            "subscribers_active": int(subscriber_counts.get("subscribed", 0)),
            "subscribers_unsubscribed": int(subscriber_counts.get("unsubscribed", 0)),
            "active_by_source": source_counts,
            "suppressed_total": suppression_total,
            "suppression_reasons": suppression_reasons,
            "eligible_recipients": eligible,
            "guests_total": guest_total,
            "guests_with_email": guest_with_email,
            "guests_opted_in": guest_opt_in,
            "guests_without_marketing_opt_in": max(0, guest_with_email - guest_opt_in),
            "campaign_counts": campaign_counts,
            "sender_configured": sender_configured,
        }

    def list_subscribers(self, *, limit: int = 500) -> list[Dict[str, Any]]:
        safe_limit = max(1, min(2000, int(limit)))
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT s.id, s.email, s.name, s.source, s.status, s.consent_basis,
                          s.created_at, s.updated_at, COALESCE(x.reason, '') AS suppression_reason
                   FROM newsletter_subscribers s
                   LEFT JOIN newsletter_suppressions x ON x.normalized_email = s.normalized_email
                   ORDER BY s.updated_at DESC, s.id DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_suppressions(self, *, limit: int = 500) -> list[Dict[str, Any]]:
        safe_limit = max(1, min(2000, int(limit)))
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT email, reason, source, actor, created_at, updated_at
                   FROM newsletter_suppressions ORDER BY updated_at DESC, normalized_email LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_imports(self, *, limit: int = 25) -> list[Dict[str, Any]]:
        safe_limit = max(1, min(100, int(limit)))
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT id, filename, list_kind, actor, total_rows, summary_json, created_at
                   FROM newsletter_imports ORDER BY id DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            try:
                item["summary"] = json.loads(item.pop("summary_json") or "{}")
            except (TypeError, ValueError):
                item["summary"] = {}
            items.append(item)
        return items

    def list_campaigns(self, *, limit: int = 25) -> list[Dict[str, Any]]:
        safe_limit = max(1, min(100, int(limit)))
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT id, name, subject, preview_text, status, created_by, created_at,
                          updated_at, approved_by, approved_at, total_recipients,
                          sent_count, failed_count, skipped_count, last_error,
                          send_provider, broadcast_id, scheduled_at, theme_slug
                   FROM newsletter_campaigns ORDER BY id DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _episode_engagement_stats(conn) -> Dict[int, Dict[str, Any]]:
        """Aggregate newsletter click signals per episode with bounded learning boost."""
        conn.row_factory = __import__("sqlite3").Row
        clicks: Dict[int, Dict[str, Any]] = {}
        for row in conn.execute(
            """SELECT target_url, recipient_id, subscriber_id
               FROM newsletter_email_events
               WHERE event_type = 'click' AND target_url LIKE '%/l/%/newsletter%'"""
        ).fetchall():
            match = re.search(r"/l/(\d+)/newsletter(?:[/?#]|$)", str(row["target_url"] or ""))
            if not match:
                continue
            episode_id = int(match.group(1))
            item = clicks.setdefault(episode_id, {"total_clicks": 0, "actors": set()})
            item["total_clicks"] += 1
            actor = row["recipient_id"] if row["recipient_id"] is not None else row["subscriber_id"]
            item["actors"].add(int(actor) if actor is not None else 0)
        impressions: Dict[int, int] = {}
        for row in conn.execute(
            """SELECT body_html, sent_count FROM newsletter_campaigns
               WHERE status IN ('sent', 'completed_with_failures') AND sent_count > 0
               ORDER BY id DESC LIMIT 50"""
        ).fetchall():
            episode_ids = {
                int(value)
                for value in re.findall(r"/l/(\d+)/newsletter", str(row["body_html"] or ""))
            }
            for episode_id in episode_ids:
                impressions[episode_id] = (
                    impressions.get(episode_id, 0) + int(row["sent_count"] or 0)
                )
        stats: Dict[int, Dict[str, Any]] = {}
        for episode_id in sorted(set(clicks) | set(impressions)):
            click_info = clicks.get(episode_id, {})
            unique_clicks = len(click_info.get("actors") or ())
            impression_count = int(impressions.get(episode_id, 0))
            ctr = (
                round(unique_clicks * 100.0 / impression_count, 1)
                if impression_count > 0 else None
            )
            if impression_count >= NEWSLETTER_LEARNING_MIN_IMPRESSIONS:
                boost = min(
                    NEWSLETTER_LEARNING_MAX_BOOST,
                    (unique_clicks / impression_count) * 5.0,
                )
            else:
                boost = 0.0
            stats[episode_id] = {
                "episode_id": episode_id,
                "unique_clicks": unique_clicks,
                "total_clicks": int(click_info.get("total_clicks", 0)),
                "impressions": impression_count,
                "click_through_rate_pct": ctr,
                "selection_boost": round(boost, 4),
                "selection_boost_pct": round(boost * 100.0, 1),
            }
        return stats

    def analytics(self) -> Dict[str, Any]:
        """Return aggregate newsletter audience, delivery, and funnel analytics."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            subscriber_counts = {
                str(row["status"]): int(row["count"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS count FROM newsletter_subscribers GROUP BY status"
                )
            }
            source_counts = {
                str(row["source"]): int(row["count"])
                for row in conn.execute(
                    """SELECT source, COUNT(*) AS count FROM newsletter_subscribers
                       WHERE status = 'subscribed' GROUP BY source ORDER BY count DESC"""
                )
            }
            suppression_reasons = {
                str(row["reason"]): int(row["count"])
                for row in conn.execute(
                    "SELECT reason, COUNT(*) AS count FROM newsletter_suppressions GROUP BY reason ORDER BY count DESC"
                )
            }
            suppressed_emails = {
                str(row[0] or "")
                for row in conn.execute("SELECT normalized_email FROM newsletter_suppressions")
            }
            subscriber_status = {
                str(row["normalized_email"]): str(row["status"] or "")
                for row in conn.execute(
                    "SELECT normalized_email, status FROM newsletter_subscribers"
                )
            }
            new_7_days = int(conn.execute(
                "SELECT COUNT(*) FROM newsletter_subscribers WHERE status = 'subscribed' AND created_at >= datetime('now', '-7 days')"
            ).fetchone()[0])
            new_30_days = int(conn.execute(
                "SELECT COUNT(*) FROM newsletter_subscribers WHERE status = 'subscribed' AND created_at >= datetime('now', '-30 days')"
            ).fetchone()[0])
            unsubscribed_last_30_days = int(conn.execute(
                "SELECT COUNT(*) FROM newsletter_subscribers WHERE status = 'unsubscribed' AND updated_at >= datetime('now', '-30 days')"
            ).fetchone()[0])
            eligible = len(self._eligible_emails_conn(conn))

            guest_rows = conn.execute(
                """SELECT email FROM guests
                   WHERE COALESCE(NULLIF(TRIM(identity_status), ''), 'active') NOT IN ('merged', 'deleted')"""
            ).fetchall()
            active_guests = len(guest_rows)
            valid_guest_rows = 0
            valid_guest_emails: set[str] = set()
            for row in guest_rows:
                address = str(row["email"] or "").strip()
                if not is_valid_subscriber_email(address):
                    continue
                valid_guest_rows += 1
                valid_guest_emails.add(normalize_email(address))
            enrolled_guests = 0
            suppressed_guests = 0
            for normalized in valid_guest_emails:
                if normalized in suppressed_emails or subscriber_status.get(normalized) == "unsubscribed":
                    suppressed_guests += 1
                elif subscriber_status.get(normalized) == "subscribed":
                    enrolled_guests += 1

            campaign_status_counts = {
                str(row["status"]): int(row["count"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS count FROM newsletter_campaigns GROUP BY status"
                )
            }
            recipient_counts = {
                "pending": 0, "sent": 0, "failed": 0, "skipped_suppressed": 0,
            }
            for row in conn.execute(
                "SELECT status, COUNT(*) AS count FROM newsletter_campaign_recipients GROUP BY status"
            ):
                key = str(row["status"])
                if key in recipient_counts:
                    recipient_counts[key] = int(row["count"])
            attempted = recipient_counts["sent"] + recipient_counts["failed"]

            def rate(numerator: int, denominator: int) -> Optional[float]:
                if denominator <= 0:
                    return None
                return round(numerator * 100.0 / denominator, 1)

            event_totals = {
                "open": {"total": 0, "unique": 0},
                "click": {"total": 0, "unique": 0},
                "bounce": {"total": 0, "unique": 0},
                "complaint": {"total": 0, "unique": 0},
            }
            for row in conn.execute(
                """SELECT event_type, COUNT(*) AS total,
                          COUNT(DISTINCT recipient_id) AS unique_recipients
                   FROM newsletter_email_events GROUP BY event_type"""
            ):
                key = str(row["event_type"])
                if key in event_totals:
                    event_totals[key] = {
                        "total": int(row["total"] or 0),
                        "unique": int(row["unique_recipients"] or 0),
                    }
            campaign_events: Dict[int, Dict[str, Dict[str, int]]] = {}
            for row in conn.execute(
                """SELECT campaign_id, event_type, COUNT(*) AS total,
                          COUNT(DISTINCT recipient_id) AS unique_recipients
                   FROM newsletter_email_events
                   WHERE campaign_id IS NOT NULL
                   GROUP BY campaign_id, event_type"""
            ):
                campaign_id_value = int(row["campaign_id"])
                campaign_events.setdefault(campaign_id_value, {})[str(row["event_type"])] = {
                    "total": int(row["total"] or 0),
                    "unique": int(row["unique_recipients"] or 0),
                }
            campaign_delivery: Dict[int, Dict[str, int]] = {}
            for row in conn.execute(
                """SELECT campaign_id, event_type, COUNT(DISTINCT recipient_email) AS unique_recipients
                   FROM newsletter_delivery_events
                   WHERE campaign_id IS NOT NULL
                   GROUP BY campaign_id, event_type"""
            ):
                campaign_delivery.setdefault(int(row["campaign_id"]), {})[str(row["event_type"])] = int(
                    row["unique_recipients"] or 0
                )
            delivered_total = sum(
                values.get("delivered", 0) for values in campaign_delivery.values()
            )
            top_links = [
                {
                    "url": str(row["target_url"]),
                    "clicks": int(row["clicks"] or 0),
                    "unique_clickers": int(row["unique_clickers"] or 0),
                }
                for row in conn.execute(
                    """SELECT target_url, COUNT(*) AS clicks,
                              COUNT(DISTINCT COALESCE(recipient_id, subscriber_id)) AS unique_clickers
                       FROM newsletter_email_events
                       WHERE event_type = 'click' AND TRIM(target_url) != ''
                       GROUP BY target_url
                       ORDER BY clicks DESC, target_url
                       LIMIT 10"""
                )
            ]
            episode_stats = self._episode_engagement_stats(conn)

            recent_campaigns = []
            for row in conn.execute(
                """SELECT id, name, subject, status, kind, issue_key, total_recipients,
                          sent_count, failed_count, skipped_count, created_at, updated_at,
                          send_provider, broadcast_id, scheduled_at, theme_slug
                   FROM newsletter_campaigns ORDER BY id DESC LIMIT 10"""
            ).fetchall():
                item = dict(row)
                sent_count = int(item.get("sent_count") or 0)
                campaign_attempted = sent_count + int(item.get("failed_count") or 0)
                item["delivery_rate_pct"] = rate(sent_count, campaign_attempted)
                events = campaign_events.get(int(item["id"]), {})
                opens_unique = int((events.get("open") or {}).get("unique", 0))
                clicks_unique = int((events.get("click") or {}).get("unique", 0))
                opens_total = int((events.get("open") or {}).get("total", 0))
                clicks_total = int((events.get("click") or {}).get("total", 0))
                delivered = int((campaign_delivery.get(int(item["id"])) or {}).get("delivered", 0))
                bounces = int((events.get("bounce") or {}).get("total", 0))
                complaints = int((events.get("complaint") or {}).get("total", 0))
                item["unique_opens"] = opens_unique
                item["total_opens"] = opens_total
                item["unique_clicks"] = clicks_unique
                item["total_clicks"] = clicks_total
                item["delivered"] = delivered
                item["bounces"] = bounces
                item["complaints"] = complaints
                item["inbox_delivery_rate_pct"] = rate(delivered, sent_count)
                item["open_rate_pct"] = rate(opens_unique, sent_count)
                item["click_rate_pct"] = rate(clicks_unique, sent_count)
                item["click_to_open_rate_pct"] = rate(clicks_unique, opens_unique)
                item["bounce_rate_pct"] = rate(bounces, sent_count)
                item["complaint_rate_pct"] = rate(complaints, sent_count)
                recent_campaigns.append(item)

            theme_buckets: Dict[str, Dict[str, Any]] = {}
            for row in conn.execute(
                """SELECT id, theme_slug, sent_count FROM newsletter_campaigns
                   WHERE theme_slug != '' AND status IN ('sent', 'completed_with_failures')"""
            ).fetchall():
                slug = str(row["theme_slug"] or "")
                if not slug:
                    continue
                bucket = theme_buckets.setdefault(slug, {
                    "theme_slug": slug, "campaigns": 0, "sent": 0, "delivered": 0,
                    "unique_opens": 0, "unique_clicks": 0, "bounces": 0, "complaints": 0,
                })
                campaign_id = int(row["id"])
                sent = int(row["sent_count"] or 0)
                bucket["campaigns"] += 1
                bucket["sent"] += sent
                events = campaign_events.get(campaign_id, {})
                bucket["unique_opens"] += int((events.get("open") or {}).get("unique", 0))
                bucket["unique_clicks"] += int((events.get("click") or {}).get("unique", 0))
                bucket["bounces"] += int((events.get("bounce") or {}).get("total", 0))
                bucket["complaints"] += int((events.get("complaint") or {}).get("total", 0))
                bucket["delivered"] += int(
                    (campaign_delivery.get(campaign_id) or {}).get("delivered", 0)
                )
            for bucket in theme_buckets.values():
                sent = int(bucket["sent"])
                bucket["open_rate_pct"] = rate(bucket["unique_opens"], sent)
                bucket["click_rate_pct"] = rate(bucket["unique_clicks"], sent)
                bucket["click_to_open_rate_pct"] = rate(bucket["unique_clicks"], bucket["unique_opens"])
                bucket["inbox_delivery_rate_pct"] = rate(bucket["delivered"], sent)
                bucket["bounce_rate_pct"] = rate(bucket["bounces"], sent)
                bucket["complaint_rate_pct"] = rate(bucket["complaints"], sent)
            by_theme = sorted(
                theme_buckets.values(),
                key=lambda item: (-int(item["sent"]), str(item["theme_slug"])),
            )

            issue_by_type: Dict[str, int] = {}
            issue_by_status: Dict[str, int] = {}
            for row in conn.execute(
                "SELECT issue_type, status, COUNT(*) AS count FROM newsletter_issues GROUP BY issue_type, status"
            ):
                issue_type = str(row["issue_type"] or "")
                status = str(row["status"] or "")
                issue_by_type[issue_type] = issue_by_type.get(issue_type, 0) + int(row["count"])
                issue_by_status[status] = issue_by_status.get(status, 0) + int(row["count"])
            issue_total = sum(issue_by_type.values())

        funnel = FunnelStore(self.db_path).summary()
        active_subscribers = int(subscriber_counts.get("subscribed", 0))
        unsubscribed = int(subscriber_counts.get("unsubscribed", 0))
        suppressed_total = len(suppressed_emails)
        identified_total = active_subscribers + unsubscribed
        return {
            "generated_at": _stamp(),
            "audience": {
                "active_subscribers": active_subscribers,
                "unsubscribed_subscribers": unsubscribed,
                "suppressed_total": suppressed_total,
                "eligible_recipients": eligible,
                "active_by_source": source_counts,
                "new_last_7_days": new_7_days,
                "new_last_30_days": new_30_days,
                "unsubscribed_last_30_days": unsubscribed_last_30_days,
                "net_subscriber_growth_30d": new_30_days - unsubscribed_last_30_days,
                "unsubscribe_rate_pct": rate(unsubscribed, identified_total),
                "suppression_reasons": suppression_reasons,
            },
            "guest_profiles": {
                "total_active": active_guests,
                "with_valid_email_rows": valid_guest_rows,
                "unique_valid_emails": len(valid_guest_emails),
                "enrolled_active": enrolled_guests,
                "suppressed_or_unsubscribed": suppressed_guests,
                "invalid_or_missing_email": max(0, active_guests - valid_guest_rows),
                "not_synced": max(0, len(valid_guest_emails) - enrolled_guests - suppressed_guests),
            },
            "campaigns": {
                "status_counts": campaign_status_counts,
                "total": sum(campaign_status_counts.values()),
                "completed": int(campaign_status_counts.get("sent", 0))
                + int(campaign_status_counts.get("completed_with_failures", 0)),
                "recipients": recipient_counts,
                "delivery_rate_pct": rate(recipient_counts["sent"], attempted),
                "failure_rate_pct": rate(recipient_counts["failed"], attempted),
                "engagement": {
                    "unique_opens": event_totals["open"]["unique"],
                    "total_opens": event_totals["open"]["total"],
                    "unique_clicks": event_totals["click"]["unique"],
                    "total_clicks": event_totals["click"]["total"],
                    "delivered": delivered_total,
                    "bounces": event_totals["bounce"]["total"],
                    "complaints": event_totals["complaint"]["total"],
                    "inbox_delivery_rate_pct": rate(delivered_total, recipient_counts["sent"]),
                    "open_rate_pct": rate(event_totals["open"]["unique"], recipient_counts["sent"]),
                    "click_rate_pct": rate(event_totals["click"]["unique"], recipient_counts["sent"]),
                    "click_to_open_rate_pct": rate(event_totals["click"]["unique"], event_totals["open"]["unique"]),
                    "bounce_rate_pct": rate(event_totals["bounce"]["total"], recipient_counts["sent"]),
                    "complaint_rate_pct": rate(event_totals["complaint"]["total"], recipient_counts["sent"]),
                },
                "by_theme": by_theme,
                "recent": recent_campaigns,
            },
            "learning": {
                "episode_signals": sorted(
                    episode_stats.values(),
                    key=lambda item: (
                        -int(item["unique_clicks"]), -int(item["total_clicks"]),
                        int(item["episode_id"]),
                    ),
                )[:20],
                "top_links": top_links,
                "selection_boost_max_pct": round(NEWSLETTER_LEARNING_MAX_BOOST * 100),
                "selection_min_impressions": NEWSLETTER_LEARNING_MIN_IMPRESSIONS,
                "guardrail_note": (
                    "Newsletter click performance applies at most a 25% ranking boost to "
                    "non-fresh episode picks; freshness, diversity, and seasonal theme matches "
                    "still take priority."
                ),
            },
            "issues": {
                "total": issue_total,
                "by_type": issue_by_type,
                "by_status": issue_by_status,
            },
            "funnel": funnel,
            "tracking": {
                "resend_webhook_configured": self.resend_webhook_configured(),
                "resend_broadcasts_configured": self.broadcasts_configured(),
                "newsletter_send_mode": self._send_mode(),
            },
            "notes": (
                "Audience and delivery metrics are aggregate only; no subscriber email addresses are "
                "included. Funnel events are unique, first-party, and bot-filtered. Newsletter opens "
                "and clicks are first-party; image-blocking or prefetching clients can affect open counts. "
                "Delivered, bounced, and complained events are recorded from verified Resend webhooks. "
                "Newsletter click performance feeds a bounded editorial ranking signal and growth metrics."
            ),
        }

    def dashboard(self) -> Dict[str, Any]:
        return {
            "summary": self.summary(),
            "analytics": self.analytics(),
            "subscribers": self.list_subscribers(),
            "suppressions": self.list_suppressions(),
            "imports": self.list_imports(),
            "campaigns": self.list_campaigns(),
            "automation": self.automation_settings(),
            "seasonal": seasonal_calendar(datetime.now(timezone.utc)),
            "issues": self.list_issues(),
        }

    # --------------------------------------------------------------- autopilot
    @staticmethod
    def _next_occurrence(now: datetime, *, weekday: int, hour: int, first_of_month: bool) -> datetime:
        if first_of_month:
            year, month = now.year, now.month
            while True:
                first = datetime(year, month, 1, tzinfo=timezone.utc)
                candidate = first + timedelta(days=(weekday - first.weekday()) % 7)
                candidate = candidate.replace(hour=hour, minute=0, second=0, microsecond=0)
                if candidate > now:
                    return candidate
                month += 1
                if month > 12:
                    month, year = 1, year + 1
        candidate = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        candidate += timedelta(days=(weekday - now.weekday()) % 7)
        if candidate <= now:
            candidate += timedelta(days=7)
        return candidate

    def automation_settings(self) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            row = conn.execute(
                "SELECT * FROM newsletter_automation_settings WHERE id = 1"
            ).fetchone()
            if not row:
                conn.execute("INSERT OR IGNORE INTO newsletter_automation_settings (id) VALUES (1)")
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM newsletter_automation_settings WHERE id = 1"
                ).fetchone()
            settings = dict(row or {})
        now = datetime.now(timezone.utc)
        weekly_next = self._next_occurrence(
            now,
            weekday=int(settings.get("weekly_weekday", 1)),
            hour=int(settings.get("weekly_hour_utc", 14)),
            first_of_month=False,
        )
        monthly_next = self._next_occurrence(
            now,
            weekday=int(settings.get("monthly_weekday", 1)),
            hour=int(settings.get("monthly_hour_utc", 14)),
            first_of_month=True,
        )
        if settings.get("monthly_enabled") and settings.get("weekly_enabled"):
            first_monthly = monthly_next
            if first_monthly.date() == weekly_next.date():
                weekly_next += timedelta(days=7)
        weekday_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        return {
            "weekly_enabled": bool(settings.get("weekly_enabled")),
            "monthly_enabled": bool(settings.get("monthly_enabled")),
            "weekly_weekday": int(settings.get("weekly_weekday", 1)),
            "weekly_hour_utc": int(settings.get("weekly_hour_utc", 14)),
            "monthly_weekday": int(settings.get("monthly_weekday", 1)),
            "monthly_hour_utc": int(settings.get("monthly_hour_utc", 14)),
            "updated_by": str(settings.get("updated_by") or ""),
            "updated_at": str(settings.get("updated_at") or ""),
            "next_weekly_at": weekly_next.isoformat().replace("+00:00", "Z"),
            "next_monthly_at": monthly_next.isoformat().replace("+00:00", "Z"),
            "catch_up_hours": self._automation_catchup_hours(),
            "summary": f"Weekly: {weekday_names[int(settings.get('weekly_weekday', 1))]} "
                       f"{int(settings.get('weekly_hour_utc', 14)):02d}:00 UTC · "
                       f"Monthly: first {weekday_names[int(settings.get('monthly_weekday', 1))]} "
                       f"{int(settings.get('monthly_hour_utc', 14)):02d}:00 UTC",
        }

    def update_automation_settings(self, payload: Dict[str, Any], *, actor: str = "operator") -> Dict[str, Any]:
        def flag(name: str) -> int:
            value = payload.get(name)
            if isinstance(value, str):
                return 1 if value.strip().lower() in {"1", "true", "yes", "on"} else 0
            return 1 if bool(value) else 0

        def bounded_int(name: str, default: int, low: int, high: int) -> int:
            try:
                value = int(payload.get(name, default))
            except (TypeError, ValueError) as exc:
                raise NewsletterError(f"{name} must be a whole number.") from exc
            if not low <= value <= high:
                raise NewsletterError(f"{name} must be between {low} and {high}.")
            return value
        weekly_enabled = flag("weekly_enabled")
        monthly_enabled = flag("monthly_enabled")
        weekly_weekday = bounded_int("weekly_weekday", 1, 0, 6)
        weekly_hour = bounded_int("weekly_hour_utc", 14, 0, 23)
        monthly_weekday = bounded_int("monthly_weekday", 1, 0, 6)
        monthly_hour = bounded_int("monthly_hour_utc", 14, 0, 23)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            conn.execute("INSERT OR IGNORE INTO newsletter_automation_settings (id) VALUES (1)")
            before_row = conn.execute(
                "SELECT * FROM newsletter_automation_settings WHERE id = 1"
            ).fetchone()
            before = dict(before_row) if before_row else {}
            conn.execute(
                """UPDATE newsletter_automation_settings
                   SET weekly_enabled = ?, monthly_enabled = ?, weekly_weekday = ?,
                       weekly_hour_utc = ?, monthly_weekday = ?, monthly_hour_utc = ?,
                       updated_by = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = 1""",
                (
                    weekly_enabled, monthly_enabled, weekly_weekday, weekly_hour,
                    monthly_weekday, monthly_hour, actor[:120],
                ),
            )
            after_row = conn.execute(
                "SELECT * FROM newsletter_automation_settings WHERE id = 1"
            ).fetchone()
            self._audit(
                conn, entity_type="newsletter_automation", entity_id=1,
                event_type="settings_updated", actor=actor,
                before=before, after=dict(after_row) if after_row else {},
            )
            conn.commit()
        return self.automation_settings()

    def list_issues(self, *, limit: int = 12) -> list[Dict[str, Any]]:
        safe_limit = max(1, min(100, int(limit)))
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT i.id, i.issue_type, i.issue_key, i.campaign_id, i.subject,
                          i.status, i.picks_json, i.generated_at, i.sent_at,
                          c.status AS campaign_status, c.sent_count, c.failed_count,
                          c.skipped_count, c.total_recipients
                   FROM newsletter_issues i
                   LEFT JOIN newsletter_campaigns c ON c.id = i.campaign_id
                   ORDER BY i.id DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        issues = []
        for row in rows:
            item = dict(row)
            try:
                item["picks"] = json.loads(item.pop("picks_json") or "{}")
            except (TypeError, ValueError):
                item["picks"] = {}
            issues.append(item)
        return issues

    @staticmethod
    def _recent_issue_pick_ids(conn, issue_type: str, limit: int) -> set[int]:
        rows = conn.execute(
            """SELECT picks_json FROM newsletter_issues
               WHERE issue_type = ? ORDER BY id DESC LIMIT ?""",
            (issue_type, int(limit)),
        ).fetchall()
        picked: set[int] = set()
        for row in rows:
            try:
                payload = json.loads(str(row[0] or "{}"))
            except (TypeError, ValueError):
                continue
            if isinstance(payload, dict):
                for values in payload.values():
                    if isinstance(values, list):
                        for value in values:
                            try:
                                picked.add(int(value))
                            except (TypeError, ValueError):
                                continue
        return picked

    @staticmethod
    def _issue_key(issue_type: str, now: datetime) -> str:
        if issue_type == "monthly":
            return now.strftime("%Y-%m")
        iso = now.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"

    def _build_issue_payload(self, conn, *, issue_type: str, issue_key: str, now: datetime) -> tuple[Dict[str, Any], Dict[str, str]]:
        recent_limit = 4 if issue_type == "weekly" else 2
        recent_ids = self._recent_issue_pick_ids(conn, issue_type, recent_limit)
        engagement_scores = {
            int(episode_id): float(item.get("selection_boost") or 0.0)
            for episode_id, item in self._episode_engagement_stats(conn).items()
        }
        plan = build_issue_plan(
            conn,
            issue_type=issue_type,
            issue_key=issue_key,
            now=now,
            base_url=self._base_url(),
            recently_featured_ids=recent_ids,
            engagement_scores=engagement_scores,
        )
        body_text = render_issue_text(plan)
        body_html = render_issue_html(plan, base_url=self._base_url())
        return plan, {"body_text": body_text, "body_html": body_html}

    def preview_issue(self, issue_type: str = "weekly", *, now: Optional[datetime] = None) -> Dict[str, Any]:
        issue_type = str(issue_type or "weekly").strip().casefold()
        if issue_type not in {"weekly", "monthly"}:
            raise NewsletterError("Preview type must be weekly or monthly.")
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        issue_key = self._issue_key(issue_type, current)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            plan, rendered = self._build_issue_payload(
                conn, issue_type=issue_type, issue_key=issue_key, now=current
            )
            recipient_count = len(self._eligible_emails_conn(conn))
        preview_unsubscribe = f"{self._base_url()}/newsletter/unsubscribe?token=preview-token"
        preview_text = self._render_body(
            rendered["body_text"], name="", unsubscribe_url=preview_unsubscribe
        )
        preview_html = self._render_html(
            rendered["body_html"], name="", unsubscribe_url=preview_unsubscribe
        )
        return {
            "issue_type": issue_type,
            "issue_key": issue_key,
            "subject": plan["subject"],
            "preview_text": plan["preview_text"],
            "headline": plan["headline"],
            "seasonal_theme": plan.get("seasonal_theme"),
            "picks": plan["picks"],
            "all_episode_ids": plan["all_episode_ids"],
            "recipient_count": recipient_count,
            "body_text": preview_text,
            "body_html": preview_html,
        }

    def send_test_issue(
        self, issue_type: str = "weekly", *, to_email: str, actor: str = "operator",
    ) -> Dict[str, Any]:
        """Send one rendered test issue to an operator address without creating a campaign."""
        address = str(to_email or "").strip()
        if not is_valid_subscriber_email(address):
            raise NewsletterError("Enter a valid email address for the test send.")
        issue_type = str(issue_type or "weekly").strip().casefold()
        if issue_type not in {"weekly", "monthly"}:
            raise NewsletterError("Test issue type must be weekly or monthly.")
        manager = self._email_manager()
        if not manager or not manager.is_configured():
            raise NewsletterError("Email delivery is not configured on the server.")
        manager.cc_email = None
        manager.bcc_email = None
        preview = self.preview_issue(issue_type)
        subject = "[TEST] " + self._clean_subject(preview.get("subject") or "Mirror Talk newsletter")[:190]
        try:
            sent = bool(manager.send_email(
                address,
                subject,
                str(preview.get("body_text") or ""),
                html_body=str(preview.get("body_html") or "") or None,
                idempotency_key=f"newsletter-test:{issue_type}:{secrets.token_hex(8)}",
            ))
            error = "" if sent else str(getattr(manager, "last_error", "") or "Provider rejected the test email.")
            provider_message_id = str(getattr(manager, "last_provider_message_id", "") or "") if sent else ""
        except Exception as exc:  # noqa: BLE001 - provider errors are reported safely
            sent = False
            provider_message_id = ""
            error = str(exc).strip()[:300] or exc.__class__.__name__
        local, _, domain = address.partition("@")
        masked = f"{local[:1]}***@{domain}" if domain else "***"
        with connect_database(self.db_path) as conn:
            self._audit(
                conn, entity_type="newsletter_automation", entity_id=1,
                event_type="test_issue_sent" if sent else "test_issue_failed",
                actor=actor, reason=error,
                after={
                    "issue_type": issue_type,
                    "issue_key": preview.get("issue_key"),
                    "to_email": masked,
                    "provider_message_id": provider_message_id,
                },
            )
            conn.commit()
        if not sent:
            raise NewsletterError(error or "The test email could not be sent.")
        return {
            "status": "sent",
            "to_email": address,
            "issue_type": issue_type,
            "issue_key": preview.get("issue_key"),
            "subject": subject,
            "provider_message_id": provider_message_id,
        }

    def prepare_christmas_eve_special(
        self, *, issue_date: datetime, actor: str = "operator",
        refresh_draft: bool = False,
    ) -> Dict[str, Any]:
        """Create a draft Christmas Eve special campaign without sending anything."""
        current = issue_date.astimezone(timezone.utc)
        if current.month != 12 or current.day != 24:
            raise NewsletterError("Christmas Eve specials must be dated December 24.")
        issue_key = f"{current.date().isoformat()}-christmas-eve"
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            existing = conn.execute(
                """SELECT * FROM newsletter_campaigns
                   WHERE kind = 'seasonal' AND issue_key = ?
                   ORDER BY id DESC LIMIT 1""",
                (issue_key,),
            ).fetchone()
            existing_campaign = dict(existing) if existing else None
            if existing_campaign and (
                str(existing_campaign.get("status") or "") != "draft" or not refresh_draft
            ):
                return {
                    "status": "exists", "campaign": existing_campaign,
                    "summary": self.summary(),
                }
            recent_ids = self._recent_issue_pick_ids(conn, "weekly", 4)
            try:
                plan = build_issue_plan(
                    conn, issue_type="weekly", issue_key=issue_key, now=current,
                    base_url=self._base_url(), recently_featured_ids=recent_ids,
                )
            except ValueError as exc:
                raise NewsletterError(str(exc)) from exc
            plan["fresh"] = plan["fresh"][:1]
            plan["recommended"] = plan["recommended"][:2]
            plan["loved"] = plan["loved"][:1]
            plan["picks"] = {
                "fresh": [card["episode_id"] for card in plan["fresh"]],
                "recommended": [card["episode_id"] for card in plan["recommended"]],
                "loved": [card["episode_id"] for card in plan["loved"]],
            }
            plan["all_episode_ids"] = [
                card["episode_id"]
                for card in plan["fresh"] + plan["recommended"] + plan["loved"]
            ]
            lead_title = ""
            for group in ("fresh", "recommended", "loved"):
                if plan[group]:
                    lead_title = str(plan[group][0]["short_title"])
                    break
            subject = f"Merry Christmas Eve from Mirror Talk: {lead_title or 'A quiet Christmas Eve'}"
            if len(subject) > 118:
                subject = subject[:117].rsplit(" ", 1)[0] + "…"
            plan["subject"] = subject
            date_label = f"{current.strftime('%B')} {current.day}, {current.year}"
            plan["eyebrow"] = f"THE CHRISTMAS EVE EDIT · {date_label.upper()}"
            plan["headline"] = "A quiet Christmas Eve, with room for what matters"
            plan["greeting"] = "Merry Christmas, {{first_name}},"
            plan["intro"] = (
                "Before the candles are lit and the house settles, here is one fresh "
                "conversation, two listens for the quiet hours, and a line to carry into "
                "Christmas morning. Thank you for spending part of your year with us — "
                "we are glad you are here."
            )
            plan["preview_text"] = plan["intro"].split(". ", 1)[0].strip()[:150]
            plan["recommended_overline"] = "Christmas Eve listening"
            plan["recommended_heading"] = "Two listens for the quiet hours"
            plan["seasonal_theme"] = {
                "slug": "christmas_eve",
                "label": "Christmas Eve",
                "window_start": current.date().isoformat(),
                "window_end": current.date().isoformat(),
            }
            body_text = render_issue_text(plan)
            body_html = render_issue_html(plan, base_url=self._base_url())
            eligible = len(self._eligible_emails_conn(conn))
            if eligible <= 0:
                raise NewsletterError("There are no eligible subscribers for the Christmas Eve special.")
            campaign_name = f"Christmas Eve special · {current.date().isoformat()}"
            theme_slug = str((plan.get("seasonal_theme") or {}).get("slug") or "christmas_eve")[:80]
            if existing_campaign:
                conn.execute(
                    """UPDATE newsletter_campaigns
                       SET name = ?, subject = ?, preview_text = ?, body_text = ?,
                           body_html = ?, total_recipients = ?, theme_slug = ?,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (
                        campaign_name, plan["subject"], plan["preview_text"], body_text,
                        body_html, eligible, theme_slug, int(existing_campaign["id"]),
                    ),
                )
                campaign_id = int(existing_campaign["id"])
                event_type = "seasonal_special_refreshed"
            else:
                cursor = conn.execute(
                    """INSERT INTO newsletter_campaigns
                       (name, subject, preview_text, body_text, body_html, status,
                        created_by, total_recipients, kind, issue_key, theme_slug)
                       VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, 'seasonal', ?, ?)""",
                    (
                        campaign_name, plan["subject"], plan["preview_text"], body_text,
                        body_html, actor[:120], eligible, issue_key, theme_slug,
                    ),
                )
                campaign_id = int(cursor.lastrowid)
                event_type = "seasonal_special_prepared"
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=campaign_id,
                event_type=event_type, actor=actor,
                after={
                    "issue_key": issue_key,
                    "subject": plan["subject"],
                    "recipient_count": eligible,
                    "scheduled_date": current.date().isoformat(),
                    "episode_ids": plan["all_episode_ids"],
                },
            )
            conn.commit()
            campaign = self._campaign_row(conn, campaign_id)
        return {
            "status": "updated" if existing_campaign else "created",
            "campaign": campaign, "summary": self.summary(),
        }

    def _create_autonomous_issue(
        self, conn, *, plan: Dict[str, Any], rendered: Dict[str, str], now: datetime, actor: str,
    ) -> int:
        eligible = len(self._eligible_emails_conn(conn))
        theme_label = str((plan.get("seasonal_theme") or {}).get("label") or "").strip()
        theme_slug = str((plan.get("seasonal_theme") or {}).get("slug") or "")[:80]
        campaign_name = f"{plan['issue_type'].title()} edit · {plan['issue_key']}"
        if theme_label:
            campaign_name = f"{campaign_name} · {theme_label}"
        cursor = conn.execute(
            """INSERT INTO newsletter_campaigns
               (name, subject, preview_text, body_text, body_html, status,
                created_by, approved_by, approved_at, total_recipients, kind, issue_key, theme_slug)
               VALUES (?, ?, ?, ?, ?, 'approved', ?, ?, CURRENT_TIMESTAMP, ?, 'autonomous', ?, ?)""",
            (
                campaign_name[:160],
                plan["subject"], plan["preview_text"], rendered["body_text"], rendered["body_html"],
                actor[:120], actor[:120], eligible, plan["issue_key"], theme_slug,
            ),
        )
        campaign_id = int(cursor.lastrowid)
        conn.execute(
            """INSERT INTO newsletter_issues
               (issue_type, issue_key, campaign_id, subject, status, picks_json)
               VALUES (?, ?, ?, ?, 'approved', ?)""",
            (
                plan["issue_type"], plan["issue_key"], campaign_id,
                plan["subject"], json.dumps(plan["picks"], ensure_ascii=False, sort_keys=True),
            ),
        )
        self._audit(
            conn, entity_type="newsletter_campaign", entity_id=campaign_id,
            event_type="autonomous_issue_created", actor=actor,
            after={
                "issue_type": plan["issue_type"], "issue_key": plan["issue_key"],
                "subject": plan["subject"], "recipient_count": eligible,
                "scheduled_at": plan.get("scheduled_at", ""),
                "catch_up": bool(plan.get("catch_up")),
            },
        )
        return campaign_id

    def _update_issue_status(self, campaign_id: int, *, campaign_status: str) -> None:
        mapping = {
            "sent": "sent",
            "completed_with_failures": "completed_with_failures",
            "sending": "sending",
            "approved": "approved",
        }
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE newsletter_issues
                   SET status = ?, updated_at = CURRENT_TIMESTAMP,
                       sent_at = CASE WHEN ? IN ('sent', 'completed_with_failures')
                                      THEN COALESCE(sent_at, CURRENT_TIMESTAMP) ELSE sent_at END
                   WHERE campaign_id = ?""",
                (mapping.get(campaign_status, campaign_status), campaign_status, int(campaign_id)),
            )
            conn.commit()

    @staticmethod
    def _automation_catchup_hours() -> float:
        raw = str(os.environ.get(AUTOMATION_CATCHUP_HOURS_ENV, "") or "").strip()
        if not raw:
            return DEFAULT_AUTOMATION_CATCHUP_HOURS
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_AUTOMATION_CATCHUP_HOURS
        return max(1.0, min(168.0, value))

    def _acquire_automation_lock(self, owner: str) -> bool:
        """Claim a bounded database lease so concurrent runs cannot overlap."""
        now = int(time.time())
        expires = now + AUTOMATION_LOCK_LEASE_SECONDS
        with connect_database(self.db_path) as conn:
            cursor = conn.execute(
                """INSERT OR IGNORE INTO newsletter_automation_locks
                   (lock_name, owner, acquired_at, lease_until, updated_at)
                   VALUES ('run_automation', ?, ?, ?, CURRENT_TIMESTAMP)""",
                (owner, now, expires),
            )
            if cursor.rowcount == 0:
                cursor = conn.execute(
                    """UPDATE newsletter_automation_locks
                       SET owner = ?, acquired_at = ?, lease_until = ?,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE lock_name = 'run_automation'
                         AND (lease_until <= ? OR owner = ?)""",
                    (owner, now, expires, now, owner),
                )
                if cursor.rowcount == 0:
                    conn.rollback()
                    return False
            conn.commit()
            return True

    def _release_automation_lock(self, owner: str) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute(
                """DELETE FROM newsletter_automation_locks
                   WHERE lock_name = 'run_automation' AND owner = ?""",
                (owner,),
            )
            conn.commit()

    @staticmethod
    def _monthly_slot(current: datetime, weekday: int, hour: int) -> datetime:
        first = current.replace(day=1, hour=int(hour), minute=0, second=0, microsecond=0)
        offset = (int(weekday) - first.weekday()) % 7
        return first + timedelta(days=offset)

    @staticmethod
    def _weekly_slot(current: datetime, weekday: int, hour: int) -> datetime:
        candidate = current.replace(hour=int(hour), minute=0, second=0, microsecond=0)
        candidate -= timedelta(days=(current.weekday() - int(weekday)) % 7)
        if candidate > current:
            candidate -= timedelta(days=7)
        return candidate

    def _send_due_scheduled_campaigns_locked(
        self, current: datetime, actor: str,
    ) -> list[Dict[str, Any]]:
        grace = timedelta(hours=self._automation_catchup_hours())
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT id, scheduled_at FROM newsletter_campaigns
                   WHERE status IN ('approved', 'sending')
                     AND scheduled_at IS NOT NULL
                     AND TRIM(CAST(scheduled_at AS TEXT)) != ''
                   ORDER BY id"""
            ).fetchall()
        results: list[Dict[str, Any]] = []
        for row in rows:
            try:
                scheduled = self._parse_schedule_time(row["scheduled_at"])
            except NewsletterError:
                continue
            if scheduled > current or (current - scheduled) > grace:
                continue
            campaign_id = int(row["id"])
            scheduled_label = scheduled.isoformat().replace("+00:00", "Z")
            try:
                result = self.send_campaign(
                    campaign_id, actor=actor, confirm=True, batch_limit=50,
                )
                results.append({
                    "campaign_id": campaign_id,
                    "scheduled_at": scheduled_label,
                    "catch_up": (current - scheduled) > timedelta(minutes=10),
                    "status": result.get("status"),
                })
            except Exception as exc:  # noqa: BLE001 - scheduled send failures are reported safely
                logger.warning("Scheduled newsletter campaign %s failed: %s", campaign_id, exc)
                results.append({
                    "campaign_id": campaign_id,
                    "scheduled_at": scheduled_label,
                    "status": "failed",
                    "error": str(exc)[:300],
                })
        return results

    def sync_learning_metrics(self, *, actor: str = "newsletter-learning") -> Dict[str, Any]:
        """Persist current aggregate newsletter metrics into Growth Intelligence."""
        analytics = self.analytics()
        engagement = analytics.get("campaigns", {}).get("engagement", {})
        recipients = analytics.get("campaigns", {}).get("recipients", {})
        audience = analytics.get("audience", {})
        today = datetime.now(timezone.utc).date()
        period_start = today - timedelta(days=30)
        metric_values = {
            "newsletter_emails_sent": recipients.get("sent"),
            "newsletter_delivered": engagement.get("delivered"),
            "newsletter_open_rate_pct": engagement.get("open_rate_pct"),
            "newsletter_click_rate_pct": engagement.get("click_rate_pct"),
            "newsletter_click_to_open_rate_pct": engagement.get("click_to_open_rate_pct"),
            "newsletter_bounce_rate_pct": engagement.get("bounce_rate_pct"),
            "newsletter_complaint_rate_pct": engagement.get("complaint_rate_pct"),
            "newsletter_unsubscribed_30d": audience.get("unsubscribed_last_30_days"),
        }
        rows = []
        for metric_name, value in metric_values.items():
            if value is None:
                continue
            rows.append({
                "provider": "newsletter",
                "metric_name": metric_name,
                "metric_value": value,
                "traffic_scope": "all",
                "period_start": period_start.isoformat(),
                "period_end": today.isoformat(),
                "source_reference": "newsletter_analytics",
                "source_class": "system_derived",
                "overlap_group": "newsletter_owned_audience",
            })
        if not rows:
            return {"status": "no_data", "submitted": 0, "inserted": 0}
        from guest_database_manager.growth_intelligence import GrowthIntelligence

        result = GrowthIntelligence(self.db_path).record_observations(
            rows, actor=actor, correlation_id=f"newsletter:{today.isoformat()}",
        )
        return {"status": "ok", **result}

    def run_automation(
        self, *, now: Optional[datetime] = None, actor: str = "newsletter-autopilot",
        catchup_hours: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Generate and send a due weekly/monthly issue, respecting schedule and suppression."""
        owner = f"{os.getpid()}:{time.time_ns()}:{secrets.token_hex(4)}"
        if not self._acquire_automation_lock(owner):
            return {"status": "busy", "action": "none", "reason": "automation_already_running"}
        try:
            result = self._run_automation_locked(
                now=now, actor=actor, catchup_hours=catchup_hours,
            )
        finally:
            self._release_automation_lock(owner)
        try:
            self.sync_learning_metrics(actor=actor)
        except Exception:
            logger.exception("Newsletter learning metric sync failed")
        return result

    def _run_automation_locked(
        self, *, now: Optional[datetime], actor: str,
        catchup_hours: Optional[float],
    ) -> Dict[str, Any]:
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        scheduled_results = self._send_due_scheduled_campaigns_locked(current, actor)
        settings = self.automation_settings()
        if not settings["weekly_enabled"] and not settings["monthly_enabled"]:
            if scheduled_results:
                return {
                    "status": "scheduled_processed", "action": "scheduled",
                    "scheduled_campaigns": scheduled_results,
                }
            return {"status": "disabled", "action": "none"}
        try:
            effective_catchup = float(
                catchup_hours if catchup_hours is not None else self._automation_catchup_hours()
            )
        except (TypeError, ValueError):
            effective_catchup = DEFAULT_AUTOMATION_CATCHUP_HOURS
        grace = timedelta(hours=max(1.0, min(168.0, effective_catchup)))
        monthly_slot = None
        weekly_slot = None
        if settings["monthly_enabled"]:
            monthly_slot = self._monthly_slot(
                current, settings["monthly_weekday"], settings["monthly_hour_utc"],
            )
            if current < monthly_slot and monthly_slot.date() == current.date():
                return {
                    "status": "waiting", "issue_type": "monthly", "reason": "before_schedule",
                    "scheduled_at": monthly_slot.isoformat().replace("+00:00", "Z"),
                }
        if settings["weekly_enabled"]:
            weekly_slot = self._weekly_slot(
                current, settings["weekly_weekday"], settings["weekly_hour_utc"],
            )
        monthly_due = bool(
            monthly_slot is not None and current >= monthly_slot
            and (current - monthly_slot) <= grace
        )
        weekly_due = bool(
            weekly_slot is not None and current >= weekly_slot
            and (current - weekly_slot) <= grace
        )
        if not monthly_due and not weekly_due:
            next_weekly = self._next_occurrence(
                current, weekday=settings["weekly_weekday"],
                hour=settings["weekly_hour_utc"], first_of_month=False,
            )
            if (
                settings["weekly_enabled"]
                and current < next_weekly
                and next_weekly.date() == current.date()
            ):
                return {
                    "status": "waiting", "issue_type": "weekly", "reason": "before_schedule",
                    "scheduled_at": next_weekly.isoformat().replace("+00:00", "Z"),
                }
            return {"status": "not_due", "action": "none"}

        candidates: list[tuple[str, datetime]] = []
        if monthly_due and monthly_slot is not None:
            candidates.append(("monthly", monthly_slot))
        if weekly_due and weekly_slot is not None:
            candidates.append(("weekly", weekly_slot))
        processed_result: Optional[Dict[str, Any]] = None
        issue_type = ""
        scheduled_at_slot: Optional[datetime] = None
        issue_key = ""
        for candidate_type, candidate_slot in candidates:
            candidate_key = self._issue_key(candidate_type, candidate_slot)
            scheduled_label = candidate_slot.isoformat().replace("+00:00", "Z")
            catch_up = (current - candidate_slot) > timedelta(minutes=10)
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                existing = conn.execute(
                    "SELECT * FROM newsletter_issues WHERE issue_type = ? AND issue_key = ?",
                    (candidate_type, candidate_key),
                ).fetchone()
                existing_campaign = None
                if existing and existing["campaign_id"]:
                    existing_campaign = self._campaign_row(conn, int(existing["campaign_id"]))
            if existing_campaign or existing:
                status = str((existing_campaign or {}).get("status") or "")
                if existing_campaign and status in {"approved", "sending"}:
                    result = self.send_campaign(
                        int(existing_campaign["id"]), actor=actor, confirm=True, batch_limit=50,
                    )
                    campaign_status = str((result.get("campaign") or {}).get("status") or status)
                    self._update_issue_status(
                        int(existing_campaign["id"]), campaign_status=campaign_status,
                    )
                    return {
                        "status": "resumed", "issue_type": candidate_type,
                        "issue_key": candidate_key, "scheduled_at": scheduled_label,
                        "catch_up": catch_up, **result,
                    }
                processed_result = {
                    "status": "already_processed", "issue_type": candidate_type,
                    "issue_key": candidate_key, "campaign_status": status,
                    "scheduled_at": scheduled_label, "catch_up": catch_up,
                }
                # Monthly replaces the weekly issue when both slots share a date.
                if candidate_type == "monthly" and any(
                    other_type == "weekly" and other_slot.date() == candidate_slot.date()
                    for other_type, other_slot in candidates
                ):
                    return processed_result
                continue
            issue_type = candidate_type
            scheduled_at_slot = candidate_slot
            issue_key = candidate_key
            break
        if not issue_type or scheduled_at_slot is None:
            return processed_result or {"status": "not_due", "action": "none"}

        scheduled_label = scheduled_at_slot.isoformat().replace("+00:00", "Z")
        catch_up = (current - scheduled_at_slot) > timedelta(minutes=10)
        manager = self._email_manager()
        if not manager or not manager.is_configured():
            return {
                "status": "sender_not_configured", "issue_type": issue_type,
                "issue_key": issue_key, "scheduled_at": scheduled_label,
                "catch_up": catch_up,
            }
        self.sync_guest_profiles(actor=actor, confirm=True)
        try:
            with connect_database(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                if len(self._eligible_emails_conn(conn)) <= 0:
                    return {
                        "status": "no_recipients", "issue_type": issue_type,
                        "issue_key": issue_key, "scheduled_at": scheduled_label,
                        "catch_up": catch_up,
                    }
                try:
                    plan, rendered = self._build_issue_payload(
                        conn, issue_type=issue_type, issue_key=issue_key,
                        now=scheduled_at_slot,
                    )
                except (ValueError, NewsletterError) as exc:
                    return {
                        "status": "no_content", "issue_type": issue_type,
                        "issue_key": issue_key, "error": str(exc),
                        "scheduled_at": scheduled_label, "catch_up": catch_up,
                    }
                plan["scheduled_at"] = scheduled_label
                plan["catch_up"] = catch_up
                campaign_id = self._create_autonomous_issue(
                    conn, plan=plan, rendered=rendered, now=scheduled_at_slot, actor=actor,
                )
                conn.commit()
        except sqlite3.IntegrityError:
            return {
                "status": "already_processed", "issue_type": issue_type,
                "issue_key": issue_key, "reason": "concurrent_run",
                "scheduled_at": scheduled_label, "catch_up": catch_up,
            }
        result = self.send_campaign(campaign_id, actor=actor, confirm=True, batch_limit=50)
        campaign_status = str((result.get("campaign") or {}).get("status") or "sending")
        self._update_issue_status(campaign_id, campaign_status=campaign_status)
        return {
            "status": "sent" if campaign_status in {"sent", "completed_with_failures"} else "sending",
            "issue_type": issue_type, "issue_key": issue_key,
            "scheduled_at": scheduled_label, "catch_up": catch_up, **result,
        }

    # ---------------------------------------------------------------- campaigns
    @staticmethod
    def _clean_body(value: Any) -> str:
        text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            raise NewsletterError("Write the newsletter message before saving a draft.")
        if len(text) > MAX_CAMPAIGN_BODY:
            raise NewsletterError("The newsletter message is too long.")
        if "\x00" in text:
            raise NewsletterError("The newsletter message contains invalid characters.")
        return text

    @staticmethod
    def _clean_subject(value: Any) -> str:
        subject = " ".join(str(value or "").split()).strip()
        if not subject:
            raise NewsletterError("Enter a newsletter subject.")
        if len(subject) > 200:
            raise NewsletterError("Keep the newsletter subject under 200 characters.")
        return subject

    def _campaign_row(self, conn, campaign_id: int) -> Optional[Dict[str, Any]]:
        conn.row_factory = __import__("sqlite3").Row
        row = conn.execute("SELECT * FROM newsletter_campaigns WHERE id = ?", (int(campaign_id),)).fetchone()
        return dict(row) if row else None

    def create_campaign(self, *, subject: str, body_text: str, actor: str = "operator", name: str = "") -> Dict[str, Any]:
        clean_subject = self._clean_subject(subject)
        clean_body = self._clean_body(body_text)
        preview = " ".join(clean_body.split())[:180]
        with connect_database(self.db_path) as conn:
            cursor = conn.execute(
                """INSERT INTO newsletter_campaigns
                   (name, subject, preview_text, body_text, status, created_by)
                   VALUES (?, ?, ?, ?, 'draft', ?)""",
                (plain_line(name)[:160], clean_subject, preview, clean_body, actor[:120]),
            )
            campaign_id = int(cursor.lastrowid)
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=campaign_id,
                event_type="created", actor=actor, after={"subject": clean_subject},
            )
            conn.commit()
            campaign = self._campaign_row(conn, campaign_id)
        return {"campaign": campaign, "summary": self.summary()}

    def update_campaign(self, campaign_id: int, *, subject: str, body_text: str, actor: str = "operator") -> Dict[str, Any]:
        clean_subject = self._clean_subject(subject)
        clean_body = self._clean_body(body_text)
        with connect_database(self.db_path) as conn:
            campaign = self._campaign_row(conn, campaign_id)
            if not campaign:
                raise NewsletterError("Campaign not found.")
            if campaign["status"] != "draft":
                raise NewsletterError("Only draft campaigns can be edited.")
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET subject = ?, body_text = ?, preview_text = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (clean_subject, clean_body, " ".join(clean_body.split())[:180], int(campaign_id)),
            )
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                event_type="updated", actor=actor, after={"subject": clean_subject},
            )
            conn.commit()
            updated = self._campaign_row(conn, int(campaign_id))
        return {"campaign": updated, "summary": self.summary()}

    def _render_body(self, body_text: str, *, name: str, unsubscribe_url: str) -> str:
        display_name = plain_line(name) or "there"
        first_name = display_name.split(" ", 1)[0] if display_name else "there"
        rendered = (
            body_text.replace("{{name}}", display_name)
            .replace("{{first_name}}", first_name)
            .replace("{{unsubscribe_url}}", unsubscribe_url)
        )
        if "{{unsubscribe_url}}" in body_text:
            return rendered.rstrip() + "\n"
        return (
            rendered.rstrip() + "\n\n---\n"
            "You are receiving this because you subscribed to Mirror Talk updates, opted in for newsletter updates, or shared your email with Mirror Talk through our guest or listener forms. You can unsubscribe at any time.\n"
            f"Unsubscribe: {unsubscribe_url}"
        )

    def _render_html(
        self, html_body: str, *, name: str, unsubscribe_url: str,
    ) -> str:
        if not str(html_body or "").strip():
            return ""
        display_name = plain_line(name) or "there"
        first_name = display_name.split(" ", 1)[0] if display_name else "there"
        return (
            str(html_body)
            .replace("{{name}}", display_name)
            .replace("{{first_name}}", first_name)
            .replace("{{unsubscribe_url}}", unsubscribe_url)
        )

    # --------------------------------------------------------- Resend Broadcasts
    @staticmethod
    def _send_mode() -> str:
        mode = str(os.environ.get(SEND_MODE_ENV, "auto") or "auto").strip().lower()
        return mode if mode in {"auto", "broadcasts", "transactional"} else "auto"

    def _broadcast_client(self, manager: Any = None) -> Any:
        if self._broadcast_client_factory is not None:
            try:
                return self._broadcast_client_factory()
            except ResendBroadcastsError:
                return None
        if self._send_mode() == "transactional":
            return None
        manager = manager or self._email_manager()
        api_key = (
            os.environ.get(BROADCAST_API_KEY_ENV, "").strip()
            or str(getattr(manager, "resend_api_key", "") or "").strip()
            or os.environ.get("MIRROR_TALK_RESEND_API_KEY", "").strip()
        )
        from_email = (
            str(getattr(manager, "from_email", "") or "").strip()
            or os.environ.get("MIRROR_TALK_FROM_EMAIL", "").strip()
        )
        if not api_key or not from_email:
            return None
        from_name = (
            str(getattr(manager, "from_name", "") or "").strip()
            or os.environ.get("MIRROR_TALK_FROM_NAME", "").strip()
            or "Mirror Talk Podcast"
        )
        try:
            return ResendBroadcastsClient(
                api_key,
                from_email,
                from_name=from_name,
                segment_id=os.environ.get(BROADCAST_SEGMENT_ID_ENV, "").strip(),
                segment_name=(os.environ.get(BROADCAST_SEGMENT_NAME_ENV, "").strip()
                              or DEFAULT_BROADCAST_SEGMENT_NAME),
            )
        except ResendBroadcastsError:
            return None

    def broadcasts_configured(self) -> bool:
        if self._broadcast_client_factory is not None:
            return True
        return self._send_mode() != "transactional" and bool(
            os.environ.get(BROADCAST_API_KEY_ENV, "").strip()
            or os.environ.get("MIRROR_TALK_RESEND_API_KEY", "").strip()
        )

    def _broadcast_templates(self, campaign: Dict[str, Any], manager: Any) -> tuple[str, str]:
        first_name_var = "{{{contact.first_name|there}}}"
        unsubscribe_var = "{{{RESEND_UNSUBSCRIBE_URL}}}"

        def convert(value: Any) -> str:
            return (
                str(value or "")
                .replace("{{name}}", first_name_var)
                .replace("{{first_name}}", first_name_var)
                .replace("{{unsubscribe_url}}", unsubscribe_var)
            )

        plain_body = convert(campaign.get("body_text") or "")
        if unsubscribe_var not in plain_body:
            plain_body = (
                plain_body.rstrip() + "\n\n---\n"
                "You are receiving this because you subscribed to Mirror Talk updates, opted in for newsletter updates, "
                "or shared your email with Mirror Talk through our guest or listener forms. You can unsubscribe at any time.\n"
                f"Unsubscribe: {unsubscribe_var}"
            )
        raw_html = convert(campaign.get("body_html") or "")
        if not raw_html.strip():
            raw_html = self._manual_html(plain_body, manager)
            raw_html = raw_html.replace(
                f"Unsubscribe: {unsubscribe_var}",
                f'<a href="{unsubscribe_var}" style="color:#b45309;">Unsubscribe</a>',
            )
        if f'href="{unsubscribe_var}"' not in raw_html and f"href='{unsubscribe_var}'" not in raw_html:
            footer = (
                '<p style="margin:16px 0 0;font-size:12px;line-height:1.6;color:#7a665c;">'
                'You are receiving this Mirror Talk newsletter because you subscribed or shared your email with us. '
                f'<a href="{unsubscribe_var}" style="color:#b45309;">Unsubscribe</a></p>'
            )
            lower = raw_html.lower()
            insert_at = lower.rfind("</body>")
            raw_html = (
                raw_html[:insert_at] + footer + raw_html[insert_at:]
                if insert_at >= 0 else raw_html + footer
            )
        return raw_html, plain_body

    def _sync_broadcast_audience(self, client: Any, *, actor: str) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            subscribers = [dict(row) for row in conn.execute(
                """SELECT s.id, s.email, s.name
                   FROM newsletter_subscribers s
                   WHERE s.status = 'subscribed'
                     AND NOT EXISTS (
                         SELECT 1 FROM newsletter_suppressions x
                         WHERE x.normalized_email = s.normalized_email
                     )
                   ORDER BY s.id"""
            ).fetchall()]
            suppressed = [
                str(row[0]) for row in conn.execute(
                    """SELECT normalized_email FROM newsletter_suppressions
                       UNION
                       SELECT normalized_email FROM newsletter_subscribers WHERE status != 'subscribed'"""
                ).fetchall()
            ]
        sync = client.sync_audience(subscribers, suppressed_emails=suppressed)
        self._apply_remote_unsubscribes(sync, actor=actor)
        with connect_database(self.db_path) as conn:
            self._audit(
                conn, entity_type="newsletter_audience", entity_id=0,
                event_type="resend_broadcasts_synced", actor=actor,
                after={
                    "segment_id": sync.get("segment_id", ""),
                    "desired_subscribers": sync.get("desired_subscribers", 0),
                    "created": sync.get("created", 0),
                    "updated": sync.get("updated", 0),
                    "added_to_segment": sync.get("added_to_segment", 0),
                    "removed_from_segment": sync.get("removed_from_segment", 0),
                    "remote_unsubscribed": len(sync.get("remote_unsubscribed") or []),
                },
            )
            conn.commit()
        return sync

    def _apply_remote_unsubscribes(self, sync: Dict[str, Any], *, actor: str) -> None:
        for email in sync.get("remote_unsubscribed") or []:
            try:
                self.suppress_email(
                    str(email), reason="resend_unsubscribed", actor=actor,
                    source="resend-broadcast",
                )
            except NewsletterError:
                continue

    def sync_resend_audience(self, *, actor: str = "operator") -> Dict[str, Any]:
        """Sync active subscribers to the Resend Broadcasts segment."""
        manager = self._email_manager()
        client = self._broadcast_client(manager)
        if client is None:
            raise NewsletterError(
                "Resend Broadcasts is not configured. Set a Resend API key with Contacts/Segments/Broadcasts access."
            )
        self.sync_guest_profiles(actor=actor, confirm=True)
        try:
            result = self._sync_broadcast_audience(client, actor=actor)
        except ResendBroadcastsError as exc:
            raise NewsletterError(str(exc)) from exc
        return {"status": "ok", **result}

    def _finalize_broadcast_campaign(
        self, campaign_id: int, *, broadcast_id: str, actor: str,
    ) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            conn.execute(
                """UPDATE newsletter_campaign_recipients
                   SET status = 'sent', provider_message_id = ?, error = '',
                       sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP),
                       updated_at = CURRENT_TIMESTAMP
                   WHERE campaign_id = ? AND status = 'pending'""",
                (f"broadcast:{broadcast_id}"[:200], int(campaign_id)),
            )
            counts = self._campaign_counts(conn, int(campaign_id))
            final_status = "sent" if counts["failed"] == 0 else "completed_with_failures"
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET status = ?, broadcast_id = ?, send_provider = 'resend_broadcast',
                       total_recipients = ?, sent_count = ?, failed_count = ?,
                       skipped_count = ?, last_error = '', updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (
                    final_status, broadcast_id[:200], counts["total"], counts["sent"],
                    counts["failed"], counts["skipped_suppressed"], int(campaign_id),
                ),
            )
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                event_type="send_completed" if final_status == "sent" else "send_completed_with_failures",
                actor=actor, after={
                    **counts, "provider": "resend_broadcast", "broadcast_id": broadcast_id,
                },
            )
            conn.commit()
            campaign = self._campaign_row(conn, int(campaign_id))
        return {
            "status": final_status,
            "campaign": campaign,
            "provider": "resend_broadcast",
            "broadcast_id": broadcast_id,
            "batch": {
                "attempted": counts["total"], "sent": counts["sent"],
                "failed": counts["failed"], "skipped_suppressed": counts["skipped_suppressed"],
            },
            "counts": counts,
            "summary": self.summary(),
        }

    def _send_campaign_via_broadcast(
        self, campaign_id: int, *, campaign: Dict[str, Any], actor: str,
        manager: Any, client: Any,
    ) -> Dict[str, Any]:
        broadcast_id = plain_line(campaign.get("broadcast_id"))
        if broadcast_id:
            try:
                info = client.get_broadcast(broadcast_id)
            except ResendBroadcastsError as exc:
                raise NewsletterError(
                    f"Resend Broadcasts could not read broadcast {broadcast_id}: {exc}"
                ) from exc
            status = plain_line(info.get("status")).lower()
            if status != "draft":
                return self._finalize_broadcast_campaign(
                    campaign_id, broadcast_id=broadcast_id, actor=actor,
                )
            try:
                client.send_broadcast(broadcast_id)
            except ResendBroadcastsError as exc:
                raise NewsletterError(
                    f"Resend Broadcasts could not send draft {broadcast_id}: {exc}"
                ) from exc
            return self._finalize_broadcast_campaign(
                campaign_id, broadcast_id=broadcast_id, actor=actor,
            )

        self.sync_guest_profiles(actor=actor, confirm=True)
        sync = self._sync_broadcast_audience(client, actor=actor)
        segment_id = plain_line(sync.get("segment_id"))
        if not segment_id:
            raise NewsletterError("Resend Broadcasts did not return a newsletter segment.")
        html_body, text_body = self._broadcast_templates(campaign, manager)
        with connect_database(self.db_path) as conn:
            self._materialize_recipients(conn, int(campaign_id))
            counts = self._campaign_counts(conn, int(campaign_id))
            if counts["total"] <= 0:
                raise NewsletterError("There are no eligible subscribers for this campaign.")
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET status = 'sending', total_recipients = ?, send_provider = 'resend_broadcast',
                       audience_sync_json = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (
                    counts["total"],
                    json.dumps({
                        "segment_id": segment_id,
                        "desired_subscribers": sync.get("desired_subscribers", 0),
                        "created": sync.get("created", 0),
                        "updated": sync.get("updated", 0),
                        "removed_from_segment": sync.get("removed_from_segment", 0),
                        "remote_unsubscribed": len(sync.get("remote_unsubscribed") or []),
                    }, ensure_ascii=False),
                    int(campaign_id),
                ),
            )
            conn.commit()
        broadcast_name = (
            f"Mirror Talk Newsletter · campaign {campaign_id}"
            f" · {campaign.get('name') or campaign.get('subject') or 'newsletter'}"
        )
        try:
            created = client.create_broadcast(
                segment_id=segment_id, subject=str(campaign["subject"]),
                html=html_body, text=text_body, name=broadcast_name,
            )
        except ResendBroadcastsPermissionError:
            raise
        except ResendBroadcastsError as exc:
            raise NewsletterError(f"Resend Broadcasts could not create the draft: {exc}") from exc
        broadcast_id = plain_line(created.get("id"))
        if not broadcast_id:
            raise NewsletterError("Resend did not return a broadcast ID.")
        with connect_database(self.db_path) as conn:
            conn.execute(
                "UPDATE newsletter_campaigns SET broadcast_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (broadcast_id[:200], int(campaign_id)),
            )
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                event_type="broadcast_created", actor=actor,
                after={
                    "broadcast_id": broadcast_id,
                    "segment_id": segment_id,
                    "recipient_count": counts["total"],
                },
            )
            conn.commit()
        try:
            client.send_broadcast(broadcast_id)
        except ResendBroadcastsError as exc:
            raise NewsletterError(
                f"Resend Broadcasts could not send draft {broadcast_id}: {exc}"
            ) from exc
        return self._finalize_broadcast_campaign(
            campaign_id, broadcast_id=broadcast_id, actor=actor,
        )

    @staticmethod
    def _retry_segment_name(campaign_id: int) -> str:
        return f"Mirror Talk Newsletter Retry {int(campaign_id)}"

    def _failed_recipient_rows(self, conn, campaign_id: int) -> list[Dict[str, Any]]:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute(
            """SELECT r.id, r.subscriber_id, r.email, r.normalized_email, r.name,
                      s.status AS subscriber_status,
                      s.email AS subscriber_email,
                      s.normalized_email AS subscriber_normalized_email,
                      COALESCE(x.reason, '') AS suppression_reason
               FROM newsletter_campaign_recipients r
               LEFT JOIN newsletter_subscribers s ON s.id = r.subscriber_id
               LEFT JOIN newsletter_suppressions x
                    ON x.normalized_email = COALESCE(s.normalized_email, r.normalized_email)
               WHERE r.campaign_id = ? AND r.status = 'failed'
               ORDER BY r.id""",
            (int(campaign_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _mark_failed_recipients_skipped(
        conn, campaign_id: int, recipient_ids: list[int],
    ) -> None:
        if not recipient_ids:
            return
        placeholders = ",".join("?" for _ in recipient_ids)
        conn.execute(
            f"""UPDATE newsletter_campaign_recipients
                SET status = 'skipped_suppressed',
                    error = 'Subscriber is suppressed or unsubscribed.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE campaign_id = ? AND status = 'failed' AND id IN ({placeholders})""",
            (int(campaign_id), *[int(value) for value in recipient_ids]),
        )

    def _finalize_retry_campaign(
        self, campaign_id: int, *, broadcast_id: str, actor: str,
    ) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            if broadcast_id:
                conn.execute(
                    """UPDATE newsletter_campaign_recipients
                       SET status = 'sent', provider_message_id = ?, error = '',
                           sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP),
                           updated_at = CURRENT_TIMESTAMP
                       WHERE campaign_id = ? AND status = 'failed'""",
                    (f"broadcast:{broadcast_id}"[:200], int(campaign_id)),
                )
            counts = self._campaign_counts(conn, int(campaign_id))
            final_status = "sent" if counts["failed"] == 0 else "completed_with_failures"
            last_error = (
                "" if counts["failed"] == 0
                else "One or more newsletter retry emails failed; review before retrying."
            )
            current = self._campaign_row(conn, int(campaign_id)) or {}
            current_provider = plain_line(current.get("send_provider"))
            provider = current_provider or ("resend_broadcast" if broadcast_id else "")
            if broadcast_id:
                conn.execute(
                    """UPDATE newsletter_campaigns
                       SET status = ?, broadcast_id = ?, send_provider = ?,
                           total_recipients = ?, sent_count = ?, failed_count = ?,
                           skipped_count = ?, last_error = ?, updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (
                        final_status, broadcast_id[:200], provider, counts["total"],
                        counts["sent"], counts["failed"], counts["skipped_suppressed"],
                        last_error, int(campaign_id),
                    ),
                )
            else:
                conn.execute(
                    """UPDATE newsletter_campaigns
                       SET status = ?, total_recipients = ?, sent_count = ?, failed_count = ?,
                           skipped_count = ?, last_error = ?, updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (
                        final_status, counts["total"], counts["sent"], counts["failed"],
                        counts["skipped_suppressed"], last_error, int(campaign_id),
                    ),
                )
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                event_type="retry_completed" if broadcast_id else "retry_skipped",
                actor=actor, after={
                    **counts,
                    "provider": provider,
                    "broadcast_id": broadcast_id,
                },
            )
            conn.commit()
            campaign = self._campaign_row(conn, int(campaign_id))
        return {
            "status": final_status,
            "campaign": campaign,
            "provider": provider,
            "broadcast_id": broadcast_id,
            "retry": True,
            "batch": {
                "attempted": counts["total"],
                "sent": counts["sent"],
                "failed": counts["failed"],
                "skipped_suppressed": counts["skipped_suppressed"],
            },
            "counts": counts,
            "summary": self.summary(),
        }

    def _retry_failed_campaign_via_broadcast(
        self, campaign_id: int, *, campaign: Dict[str, Any], actor: str,
        manager: Any, client: Any,
    ) -> Dict[str, Any]:
        broadcast_id = plain_line(campaign.get("broadcast_id"))
        if broadcast_id:
            try:
                info = client.get_broadcast(broadcast_id)
            except ResendBroadcastsPermissionError:
                raise
            except ResendBroadcastsError as exc:
                raise NewsletterError(
                    f"Resend Broadcasts could not read retry broadcast {broadcast_id}: {exc}"
                ) from exc
            broadcast_status = plain_line(info.get("status")).lower()
            if broadcast_status == "draft":
                try:
                    client.send_broadcast(broadcast_id)
                except ResendBroadcastsPermissionError:
                    raise
                except ResendBroadcastsError as exc:
                    raise NewsletterError(
                        f"Resend Broadcasts could not send retry draft {broadcast_id}: {exc}"
                    ) from exc
            return self._finalize_retry_campaign(
                campaign_id, broadcast_id=broadcast_id, actor=actor,
            )

        self.sync_guest_profiles(actor=actor, confirm=True)
        try:
            self._sync_broadcast_audience(client, actor=actor)
        except ResendBroadcastsPermissionError:
            raise
        except ResendBroadcastsError as exc:
            raise NewsletterError(str(exc)) from exc
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            failed_rows = self._failed_recipient_rows(conn, campaign_id)
            skipped_ids = [
                int(row["id"]) for row in failed_rows
                if str(row.get("subscriber_status") or "") != "subscribed"
                or str(row.get("suppression_reason") or "")
            ]
            self._mark_failed_recipients_skipped(conn, campaign_id, skipped_ids)
            conn.commit()
            skipped_lookup = set(skipped_ids)
            eligible_rows = [
                row for row in failed_rows if int(row["id"]) not in skipped_lookup
            ]
            suppressed = [
                str(row[0]) for row in conn.execute(
                    """SELECT normalized_email FROM newsletter_suppressions
                       UNION
                       SELECT normalized_email FROM newsletter_subscribers WHERE status != 'subscribed'"""
                ).fetchall()
            ]
        if not eligible_rows:
            return self._finalize_retry_campaign(
                campaign_id, broadcast_id="", actor=actor,
            )

        retry_subscribers = [
            {
                "email": str(row.get("subscriber_email") or row.get("email") or ""),
                "name": str(row.get("name") or ""),
            }
            for row in eligible_rows
        ]
        retry_segment_name = self._retry_segment_name(campaign_id)
        try:
            sync = client.sync_audience(
                retry_subscribers, suppressed_emails=suppressed,
                segment_name=retry_segment_name,
            )
        except ResendBroadcastsPermissionError:
            raise
        except ResendBroadcastsError as exc:
            raise NewsletterError(
                f"Resend Broadcasts could not prepare the retry segment: {exc}"
            ) from exc
        self._apply_remote_unsubscribes(sync, actor=actor)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            failed_rows = self._failed_recipient_rows(conn, campaign_id)
            skipped_ids = [
                int(row["id"]) for row in failed_rows
                if str(row.get("subscriber_status") or "") != "subscribed"
                or str(row.get("suppression_reason") or "")
            ]
            self._mark_failed_recipients_skipped(conn, campaign_id, skipped_ids)
            conn.commit()
            skipped_lookup = set(skipped_ids)
            eligible_rows = [
                row for row in failed_rows if int(row["id"]) not in skipped_lookup
            ]
        if not eligible_rows:
            return self._finalize_retry_campaign(
                campaign_id, broadcast_id="", actor=actor,
            )
        segment_id = plain_line(sync.get("segment_id"))
        if not segment_id:
            raise NewsletterError("Resend Broadcasts did not return a retry segment.")
        html_body, text_body = self._broadcast_templates(campaign, manager)
        broadcast_name = (
            f"Mirror Talk retry · campaign {campaign_id}"
            f" · {campaign.get('subject') or 'newsletter'}"
        )
        try:
            created = client.create_broadcast(
                segment_id=segment_id, subject=str(campaign["subject"]),
                html=html_body, text=text_body, name=broadcast_name,
            )
        except ResendBroadcastsPermissionError:
            raise
        except ResendBroadcastsError as exc:
            raise NewsletterError(
                f"Resend Broadcasts could not create the retry draft: {exc}"
            ) from exc
        broadcast_id = plain_line(created.get("id"))
        if not broadcast_id:
            raise NewsletterError("Resend did not return a broadcast ID.")
        existing_sync: Dict[str, Any] = {}
        try:
            parsed = json.loads(str(campaign.get("audience_sync_json") or "{}"))
            if isinstance(parsed, dict):
                existing_sync = parsed
        except (TypeError, ValueError):
            existing_sync = {}
        existing_sync["retry"] = {
            "segment_id": segment_id,
            "segment_name": retry_segment_name,
            "desired_subscribers": sync.get("desired_subscribers", 0),
            "created": sync.get("created", 0),
            "updated": sync.get("updated", 0),
            "added_to_segment": sync.get("added_to_segment", 0),
            "removed_from_segment": sync.get("removed_from_segment", 0),
            "remote_unsubscribed": len(sync.get("remote_unsubscribed") or []),
        }
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET broadcast_id = ?, audience_sync_json = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (
                    broadcast_id[:200], json.dumps(existing_sync, ensure_ascii=False),
                    int(campaign_id),
                ),
            )
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                event_type="retry_broadcast_created", actor=actor,
                after={
                    "broadcast_id": broadcast_id,
                    "segment_id": segment_id,
                    "recipient_count": len(eligible_rows),
                },
            )
            conn.commit()
        try:
            client.send_broadcast(broadcast_id)
        except ResendBroadcastsPermissionError:
            raise
        except ResendBroadcastsError as exc:
            raise NewsletterError(
                f"Resend Broadcasts could not send retry draft {broadcast_id}: {exc}"
            ) from exc
        return self._finalize_retry_campaign(
            campaign_id, broadcast_id=broadcast_id, actor=actor,
        )

    def retry_failed_campaign(
        self, campaign_id: int, *, actor: str = "operator", confirm: bool = False,
    ) -> Dict[str, Any]:
        """Retry only failed recipients of a completed campaign via Resend Broadcasts."""
        if not confirm:
            raise NewsletterError("Confirm the retry explicitly after reviewing the failed recipients.")
        manager = self._email_manager()
        if not manager or not manager.is_configured():
            raise NewsletterError("Email delivery is not configured on the server.")
        manager.cc_email = None
        manager.bcc_email = None
        with connect_database(self.db_path) as conn:
            campaign = self._campaign_row(conn, int(campaign_id))
            if not campaign:
                raise NewsletterError("Campaign not found.")
            if str(campaign.get("status") or "") != "completed_with_failures":
                raise NewsletterError("Only campaigns with failed recipients can be retried.")
            if str(campaign.get("send_provider") or "") == "resend_broadcast":
                raise NewsletterError(
                    "This campaign was already sent through Resend Broadcasts; "
                    "create a new campaign for additional recipients."
                )
            counts = self._campaign_counts(conn, int(campaign_id))
            if counts["failed"] <= 0:
                raise NewsletterError("This campaign has no failed recipients to retry.")
        client = self._broadcast_client(manager)
        if client is None:
            raise NewsletterError(
                "Retrying failed recipients requires Resend Broadcasts. Configure "
                f"{BROADCAST_API_KEY_ENV} with Contacts, Segments, and Broadcasts access."
            )
        try:
            return self._retry_failed_campaign_via_broadcast(
                int(campaign_id), campaign=campaign, actor=actor,
                manager=manager, client=client,
            )
        except ResendBroadcastsPermissionError as exc:
            raise NewsletterError(
                "Resend Broadcasts is unavailable: the API key needs Contacts, Segments, and Broadcasts "
                "access. Create a full-access Resend API key or a key with those permissions and set "
                f"{BROADCAST_API_KEY_ENV}."
            ) from exc

    @staticmethod
    def _tracking_secret() -> str:
        for name in (
            TRACKING_SECRET_ENV,
            "MIRROR_TALK_SOCIAL_TOKEN_KEY",
            "MIRROR_TALK_DASHBOARD_SESSION_SECRET",
        ):
            value = str(os.environ.get(name, "")).strip()
            if value:
                return value
        if os.environ.get("MIRROR_TALK_ENV", "").strip().casefold() == "production":
            raise RuntimeError(f"{TRACKING_SECRET_ENV} must be configured in production.")
        return _DEV_TRACKING_SECRET

    def tracking_signature(
        self, kind: str, campaign_id: int, recipient_id: int, target: str = "",
    ) -> str:
        message = f"{kind}|{int(campaign_id)}|{int(recipient_id)}|{str(target or '')}"
        return hmac.new(
            self._tracking_secret().encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:40]

    def tracking_url(
        self, kind: str, campaign_id: int, recipient_id: int, target: str = "",
    ) -> str:
        params: Dict[str, str] = {
            "c": str(int(campaign_id)),
            "r": str(int(recipient_id)),
        }
        if target:
            params["u"] = str(target)
        params["s"] = self.tracking_signature(kind, campaign_id, recipient_id, target)
        return f"{self._base_url()}/api/newsletter/track/{kind}?{urlencode(params)}"

    def verify_tracking_signature(
        self, kind: str, campaign_id: int, recipient_id: int, signature: str, target: str = "",
    ) -> bool:
        expected = self.tracking_signature(kind, campaign_id, recipient_id, target)
        return bool(signature) and hmac.compare_digest(expected, str(signature))

    def _manual_html(self, plain_body: str, manager: Any) -> str:
        builder = getattr(manager, "_build_html_body", None)
        if callable(builder):
            try:
                candidate = str(builder(plain_body) or "")
                if candidate.strip():
                    return candidate
            except Exception:
                pass
        paragraphs = []
        for block in str(plain_body or "").split("\n\n"):
            if not block.strip():
                continue
            pieces: list[str] = []
            cursor = 0
            for match in _URL_RE.finditer(block):
                raw = match.group(0)
                href = raw.rstrip(".,;:!?)]}")
                trailing = raw[len(href):]
                pieces.append(escape(block[cursor:match.start()]))
                if href:
                    pieces.append(
                        f'<a href="{escape(href, quote=True)}" style="color:#b45309;">{escape(href)}</a>'
                    )
                pieces.append(escape(trailing))
                cursor = match.end()
            pieces.append(escape(block[cursor:]))
            paragraphs.append(
                '<p style="margin:0 0 14px;font-size:15px;line-height:1.65;color:#3f302a;">'
                + "".join(pieces).replace("\n", "<br>")
                + "</p>"
            )
        return (
            '<!doctype html><html lang="en"><head><meta charset="utf-8"></head>'
            '<body style="margin:0;padding:24px;background:#f4efe9;">'
            '<div style="max-width:620px;margin:0 auto;background:#fffaf3;border:1px solid #e5d9cd;'
            'border-radius:16px;padding:24px;font-family:Arial,sans-serif;">'
            + "".join(paragraphs)
            + "</div></body></html>"
        )

    def _instrument_html(
        self, html_body: str, *, campaign_id: int, recipient_id: int,
    ) -> str:
        """Rewrite HTML links and append a 1x1 open pixel for first-party tracking."""
        source = str(html_body or "")
        if not source.strip():
            return ""

        def rewrite_link(match: re.Match[str]) -> str:
            prefix, quote_char, raw_href = match.groups()
            href = unescape(raw_href).strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
                return match.group(0)
            try:
                parts = urlsplit(href)
            except ValueError:
                return match.group(0)
            if parts.scheme not in {"http", "https"} or not parts.netloc:
                return match.group(0)
            if (
                "/newsletter/unsubscribe" in parts.path
                or "/api/newsletter/track/" in parts.path
            ):
                return match.group(0)
            tracked = self.tracking_url("click", campaign_id, recipient_id, target=href)
            return f"{prefix}{quote_char}{escape(tracked, quote=True)}{quote_char}"

        rewritten = _LINK_HREF_RE.sub(rewrite_link, source)
        pixel_url = self.tracking_url("open", campaign_id, recipient_id)
        pixel = (
            f'<img src="{escape(pixel_url, quote=True)}" width="1" height="1" alt="" '
            'style="display:block;width:1px;height:1px;border:0;" />'
        )
        lower = rewritten.lower()
        insert_at = lower.rfind("</body>")
        if insert_at >= 0:
            return rewritten[:insert_at] + pixel + rewritten[insert_at:]
        return rewritten + pixel

    def record_tracking_event(
        self, kind: str, campaign_id: int, recipient_id: int, *,
        target: str = "", user_agent: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Record an open or click for a campaign recipient without storing personal data."""
        if kind not in {"open", "click"}:
            return None
        clean_target = str(target or "").strip()
        if kind == "click":
            try:
                parts = urlsplit(clean_target)
            except ValueError:
                return None
            if parts.scheme not in {"http", "https"} or not parts.netloc:
                return None
            if is_bot_user_agent(user_agent):
                return {"recorded": False, "reason": "bot"}
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            recipient = conn.execute(
                """SELECT r.id, r.campaign_id, r.subscriber_id, s.email
                   FROM newsletter_campaign_recipients r
                   JOIN newsletter_subscribers s ON s.id = r.subscriber_id
                   WHERE r.id = ? AND r.campaign_id = ?""",
                (int(recipient_id), int(campaign_id)),
            ).fetchone()
            if not recipient:
                return None
            conn.execute(
                """INSERT INTO newsletter_email_events
                   (campaign_id, recipient_id, subscriber_id, event_type, target_url)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    int(campaign_id), int(recipient_id),
                    int(recipient["subscriber_id"]), kind,
                    clean_target[:2000] if kind == "click" else "",
                ),
            )
            conn.commit()
        return {
            "recorded": True,
            "kind": kind,
            "campaign_id": int(campaign_id),
            "recipient_id": int(recipient_id),
        }

    def record_webhook_event_once(self, provider_event_id: str, event_type: str) -> bool:
        """Return True the first time a provider webhook event is processed."""
        event_id = str(provider_event_id or "").strip()
        if not event_id:
            return False
        with connect_database(self.db_path) as conn:
            cursor = conn.execute(
                """INSERT OR IGNORE INTO newsletter_webhook_events
                   (provider, provider_event_id, event_type)
                   VALUES ('resend', ?, ?)""",
                (event_id[:200], str(event_type or "")[:80]),
            )
            conn.commit()
            return cursor.rowcount > 0

    def record_provider_engagement(
        self, *, kind: str, broadcast_id: str, email: str, link: str = "",
        provider_event_id: str = "", event_at: str = "",
    ) -> Dict[str, Any]:
        """Record an opened/clicked event from Resend for a Broadcast campaign."""
        if kind not in {"open", "click"}:
            return {"recorded": False, "duplicate": False, "matched": False}
        broadcast = str(broadcast_id or "").strip()
        normalized = normalize_email(email)
        if not broadcast or not normalized:
            return {"recorded": False, "duplicate": False, "matched": False}
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            campaign = conn.execute(
                "SELECT id FROM newsletter_campaigns WHERE broadcast_id = ? LIMIT 1",
                (broadcast[:200],),
            ).fetchone()
            if not campaign:
                return {"recorded": False, "duplicate": False, "matched": False}
            campaign_id = int(campaign["id"])
            recipient = conn.execute(
                """SELECT id, subscriber_id FROM newsletter_campaign_recipients
                   WHERE campaign_id = ? AND normalized_email = ? LIMIT 1""",
                (campaign_id, normalized),
            ).fetchone()
            subscriber = conn.execute(
                "SELECT id FROM newsletter_subscribers WHERE normalized_email = ?",
                (normalized,),
            ).fetchone()
            subscriber_id = (
                int(recipient["subscriber_id"]) if recipient
                else (int(subscriber["id"]) if subscriber else None)
            )
            cursor = conn.execute(
                """INSERT OR IGNORE INTO newsletter_email_events
                   (campaign_id, recipient_id, subscriber_id, event_type, target_url,
                    provider_event_id, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    campaign_id,
                    int(recipient["id"]) if recipient else None,
                    subscriber_id,
                    kind,
                    str(link or "")[:2000] if kind == "click" else "",
                    str(provider_event_id or "")[:200],
                    json.dumps({"event_at": str(event_at or "")[:80]}, ensure_ascii=False),
                ),
            )
            conn.commit()
        return {
            "recorded": cursor.rowcount > 0,
            "duplicate": cursor.rowcount == 0,
            "matched": True,
            "campaign_id": campaign_id,
        }

    def record_delivery_event(
        self, *, event_type: str, email: str, provider_message_id: str = "",
        provider_event_id: str = "", detail: str = "", event_at: str = "",
        broadcast_id: str = "",
    ) -> Dict[str, Any]:
        """Attach a verified Resend delivery or bounce/complaint event to a campaign."""
        kind = {"email.bounced": "bounce", "email.complained": "complaint"}.get(event_type)
        delivery_kind = {
            "email.sent": "sent",
            "email.delivered": "delivered",
            "email.delivery_delayed": "delivery_delayed",
        }.get(event_type)
        if not kind and not delivery_kind:
            return {"recorded": False}
        address = str(email or "").strip()
        normalized = normalize_email(address)
        if not normalized:
            return {"recorded": False}
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            recipient = None
            if provider_message_id:
                recipient = conn.execute(
                    """SELECT id, campaign_id, subscriber_id
                       FROM newsletter_campaign_recipients
                       WHERE provider_message_id = ?
                       ORDER BY id DESC LIMIT 1""",
                    (provider_message_id[:200],),
                ).fetchone()
            if not recipient and str(broadcast_id or "").strip():
                campaign = conn.execute(
                    "SELECT id FROM newsletter_campaigns WHERE broadcast_id = ? LIMIT 1",
                    (str(broadcast_id).strip()[:200],),
                ).fetchone()
                if campaign:
                    recipient = conn.execute(
                        """SELECT id, campaign_id, subscriber_id
                           FROM newsletter_campaign_recipients
                           WHERE campaign_id = ? AND normalized_email = ?
                           ORDER BY id DESC LIMIT 1""",
                        (int(campaign["id"]), normalized),
                    ).fetchone()
            if not recipient:
                recipient = conn.execute(
                    """SELECT id, campaign_id, subscriber_id
                       FROM newsletter_campaign_recipients
                       WHERE normalized_email = ?
                       ORDER BY id DESC LIMIT 1""",
                    (normalized,),
                ).fetchone()
            subscriber = conn.execute(
                "SELECT id FROM newsletter_subscribers WHERE normalized_email = ?",
                (normalized,),
            ).fetchone()
            subscriber_id = (
                int(recipient["subscriber_id"]) if recipient
                else (int(subscriber["id"]) if subscriber else None)
            )
            if kind:
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO newsletter_email_events
                       (campaign_id, recipient_id, subscriber_id, event_type, target_url,
                        provider_message_id, provider_event_id, metadata_json)
                       VALUES (?, ?, ?, ?, '', ?, ?, ?)""",
                    (
                        int(recipient["campaign_id"]) if recipient else None,
                        int(recipient["id"]) if recipient else None,
                        subscriber_id,
                        kind,
                        str(provider_message_id or "")[:200],
                        str(provider_event_id or "")[:200],
                        json.dumps(
                            {"detail": str(detail or "")[:300], "event_at": str(event_at or "")[:80]},
                            ensure_ascii=False,
                        ),
                    ),
                )
            else:
                if not recipient:
                    return {"recorded": False}
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO newsletter_delivery_events
                       (campaign_id, recipient_id, subscriber_id, event_type, recipient_email,
                        provider_message_id, provider_event_id, broadcast_id, metadata_json, event_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        int(recipient["campaign_id"]),
                        int(recipient["id"]),
                        subscriber_id,
                        delivery_kind,
                        normalized[:320],
                        str(provider_message_id or "")[:200],
                        str(provider_event_id or "")[:200],
                        str(broadcast_id or "")[:200],
                        json.dumps(
                            {"detail": str(detail or "")[:300], "event_at": str(event_at or "")[:80]},
                            ensure_ascii=False,
                        ),
                        str(event_at or "")[:80] or None,
                    ),
                )
            conn.commit()
        return {
            "recorded": cursor.rowcount > 0,
            "campaign_id": int(recipient["campaign_id"]) if recipient else None,
            "event_type": kind or delivery_kind,
        }

    def resend_webhook_configured(self) -> bool:
        return bool(str(os.environ.get(RESEND_WEBHOOK_SECRET_ENV, "")).strip())

    def preview_campaign(self, campaign_id: int) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            campaign = self._campaign_row(conn, campaign_id)
            if not campaign:
                raise NewsletterError("Campaign not found.")
            eligible = len(self._eligible_emails_conn(conn))
        unsubscribe_url = f"{self._base_url()}/newsletter/unsubscribe?token=preview-token"
        sample_body = self._render_body(
            str(campaign["body_text"]), name="Sample Subscriber", unsubscribe_url=unsubscribe_url
        )
        return {
            "campaign": campaign,
            "recipient_count": eligible,
            "preview_text": sample_body,
            "preview_html": (
                "<p style=\"white-space:pre-wrap;font-family:Arial,sans-serif;line-height:1.6\">"
                + escape(sample_body).replace("\n", "<br>")
                + "</p>"
            ),
        }

    def approve_campaign(self, campaign_id: int, *, actor: str = "operator") -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            campaign = self._campaign_row(conn, campaign_id)
            if not campaign:
                raise NewsletterError("Campaign not found.")
            if campaign["status"] != "draft":
                raise NewsletterError("Only draft campaigns can be approved.")
            eligible = len(self._eligible_emails_conn(conn))
            if eligible <= 0:
                raise NewsletterError("There are no eligible subscribers for this campaign.")
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET status = 'approved', approved_by = ?, approved_at = CURRENT_TIMESTAMP,
                       total_recipients = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (actor[:120], eligible, int(campaign_id)),
            )
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                event_type="approved", actor=actor, after={"recipient_count": eligible},
            )
            conn.commit()
            updated = self._campaign_row(conn, int(campaign_id))
        return {"campaign": updated, "summary": self.summary()}

    @staticmethod
    def _parse_schedule_time(value: Any) -> datetime:
        if isinstance(value, datetime):
            parsed = value
        else:
            text = str(value or "").strip()
            if not text:
                raise NewsletterError("Choose a scheduled send time.")
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError as exc:
                raise NewsletterError("Scheduled send time must be an ISO-8601 timestamp.") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).replace(microsecond=0)

    def schedule_campaign(
        self, campaign_id: int, *, scheduled_at: Any, actor: str = "operator",
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Approve if needed and schedule an existing campaign for a future UTC time."""
        target = self._parse_schedule_time(scheduled_at)
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if target <= current:
            raise NewsletterError("Scheduled send time must be in the future.")
        if target > current + timedelta(days=366):
            raise NewsletterError("Scheduled send time must be within the next year.")
        scheduled_label = target.isoformat().replace("+00:00", "Z")
        with connect_database(self.db_path) as conn:
            campaign = self._campaign_row(conn, campaign_id)
            if not campaign:
                raise NewsletterError("Campaign not found.")
            status = str(campaign.get("status") or "")
            if status not in {"draft", "approved"}:
                raise NewsletterError("Only draft or approved campaigns can be scheduled.")
            eligible = len(self._eligible_emails_conn(conn))
            if eligible <= 0:
                raise NewsletterError("There are no eligible subscribers for this campaign.")
            approved_by = str(campaign.get("approved_by") or "") or actor[:120]
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET status = 'approved', approved_by = ?, approved_at = COALESCE(approved_at, CURRENT_TIMESTAMP),
                       total_recipients = ?, scheduled_at = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND status IN ('draft', 'approved')""",
                (approved_by, eligible, scheduled_label, int(campaign_id)),
            )
            if status == "draft":
                self._audit(
                    conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                    event_type="approved", actor=actor,
                    after={"recipient_count": eligible, "scheduled_at": scheduled_label},
                )
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                event_type="scheduled", actor=actor,
                after={"scheduled_at": scheduled_label, "recipient_count": eligible},
            )
            conn.commit()
            updated = self._campaign_row(conn, int(campaign_id))
        return {"campaign": updated, "summary": self.summary()}

    def cancel_campaign(self, campaign_id: int, *, actor: str = "operator") -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            campaign = self._campaign_row(conn, campaign_id)
            if not campaign:
                raise NewsletterError("Campaign not found.")
            if campaign["status"] not in {"draft", "approved"}:
                raise NewsletterError("This campaign can no longer be cancelled.")
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET status = 'cancelled', updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                (int(campaign_id),),
            )
            self._audit(
                conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                event_type="cancelled", actor=actor,
            )
            conn.commit()
            updated = self._campaign_row(conn, int(campaign_id))
        return {"campaign": updated, "summary": self.summary()}

    def _materialize_recipients(self, conn, campaign_id: int) -> None:
        conn.execute(
            """INSERT OR IGNORE INTO newsletter_campaign_recipients
               (campaign_id, subscriber_id, email, normalized_email, name)
               SELECT ?, s.id, s.email, s.normalized_email, s.name
               FROM newsletter_subscribers s
               WHERE s.status = 'subscribed'
                 AND NOT EXISTS (
                     SELECT 1 FROM newsletter_suppressions x
                     WHERE x.normalized_email = s.normalized_email
                 )""",
            (int(campaign_id),),
        )

    def _campaign_counts(self, conn, campaign_id: int) -> Dict[str, int]:
        rows = conn.execute(
            """SELECT status, COUNT(*) AS count FROM newsletter_campaign_recipients
               WHERE campaign_id = ? GROUP BY status""",
            (int(campaign_id),),
        ).fetchall()
        counts = {str(row[0]): int(row[1]) for row in rows}
        return {
            "total": sum(counts.values()),
            "pending": counts.get("pending", 0),
            "sent": counts.get("sent", 0),
            "failed": counts.get("failed", 0),
            "skipped_suppressed": counts.get("skipped_suppressed", 0),
        }

    def send_campaign(
        self, campaign_id: int, *, actor: str = "operator", confirm: bool = False,
        batch_limit: int = 25,
    ) -> Dict[str, Any]:
        """Send a bounded batch of an approved campaign.

        Explicit confirmation, campaign approval, current suppression checks and
        per-recipient idempotency keys are all enforced before any provider call.
        """
        if not confirm:
            raise NewsletterError("Confirm the send explicitly after reviewing the approved campaign.")
        manager = self._email_manager()
        if not manager or not manager.is_configured():
            raise NewsletterError("Email delivery is not configured on the server.")
        manager.cc_email = None
        manager.bcc_email = None
        limit = max(1, min(100, int(batch_limit)))
        with connect_database(self.db_path) as conn:
            campaign = self._campaign_row(conn, campaign_id)
            if not campaign:
                raise NewsletterError("Campaign not found.")
            if campaign["status"] == "draft":
                raise NewsletterError("Approve the campaign before sending.")
            if campaign["status"] == "cancelled":
                raise NewsletterError("This campaign was cancelled.")
            if campaign["status"] in {"sent", "completed_with_failures"}:
                counts = self._campaign_counts(conn, int(campaign_id))
                return {
                    "status": "already_processed",
                    "campaign": campaign,
                    "batch": {"attempted": 0, "sent": 0, "failed": 0, "skipped_suppressed": 0},
                    "counts": counts,
                    "summary": self.summary(),
                }
        broadcast_client = self._broadcast_client(manager)
        if str(campaign.get("broadcast_id") or "").strip() and broadcast_client is None:
            raise NewsletterError(
                "This campaign uses Resend Broadcasts. Configure the Broadcasts API key before retrying."
            )
        if broadcast_client is not None:
            try:
                return self._send_campaign_via_broadcast(
                    int(campaign_id), campaign=campaign, actor=actor,
                    manager=manager, client=broadcast_client,
                )
            except ResendBroadcastsPermissionError as exc:
                if (
                    self._send_mode() == "broadcasts"
                    or str(campaign.get("broadcast_id") or "").strip()
                    or str(campaign.get("send_provider") or "") == "resend_broadcast"
                ):
                    raise NewsletterError(
                        "Resend Broadcasts is unavailable: the API key needs Contacts, Segments, and Broadcasts "
                        "access. Create a full-access Resend API key or a key with those permissions and set "
                        f"{BROADCAST_API_KEY_ENV}."
                    ) from exc
                logger.warning(
                    "Resend Broadcasts unavailable; falling back to transactional newsletter sending: %s",
                    exc,
                )
        with connect_database(self.db_path) as conn:
            campaign = self._campaign_row(conn, campaign_id) or campaign
            self._materialize_recipients(conn, int(campaign_id))
            counts = self._campaign_counts(conn, int(campaign_id))
            if counts["total"] <= 0:
                raise NewsletterError("There are no eligible subscribers for this campaign.")
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET status = 'sending', total_recipients = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (counts["total"], int(campaign_id)),
            )
            conn.commit()
            rows = conn.execute(
                """SELECT r.*, s.status AS subscriber_status, s.unsubscribe_token
                   FROM newsletter_campaign_recipients r
                   JOIN newsletter_subscribers s ON s.id = r.subscriber_id
                   WHERE r.campaign_id = ? AND r.status = 'pending'
                   ORDER BY r.id LIMIT ?""",
                (int(campaign_id), limit),
            ).fetchall()
            pending_batch = [dict(row) for row in rows]

        batch = {"attempted": 0, "sent": 0, "failed": 0, "skipped_suppressed": 0}
        for recipient in pending_batch:
            batch["attempted"] += 1
            with connect_database(self.db_path) as conn:
                conn.row_factory = __import__("sqlite3").Row
                subscriber = conn.execute(
                    "SELECT id, email, normalized_email, name, status, unsubscribe_token FROM newsletter_subscribers WHERE id = ?",
                    (int(recipient["subscriber_id"]),),
                ).fetchone()
                if (
                    not subscriber
                    or str(subscriber["status"]) != "subscribed"
                    or self._suppression_reason(conn, str(subscriber["normalized_email"]))
                ):
                    conn.execute(
                        """UPDATE newsletter_campaign_recipients
                           SET status = 'skipped_suppressed', error = 'Subscriber is suppressed or unsubscribed.',
                               updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                        (int(recipient["id"]),),
                    )
                    conn.commit()
                    batch["skipped_suppressed"] += 1
                    continue
                token = self._ensure_subscriber_token(
                    conn, int(subscriber["id"]), str(subscriber["unsubscribe_token"] or "")
                )
                conn.commit()
                email = str(subscriber["email"])
                normalized = str(subscriber["normalized_email"])
                name = str(subscriber["name"] or "")
            unsubscribe_url = f"{self._base_url()}/newsletter/unsubscribe?token={quote(token, safe='')}"
            body = self._render_body(
                str(campaign["body_text"]), name=name, unsubscribe_url=unsubscribe_url
            )
            rendered_html = self._render_html(
                str(campaign.get("body_html") or ""), name=name, unsubscribe_url=unsubscribe_url
            )
            if not rendered_html:
                rendered_html = self._manual_html(body, manager)
            html_body = self._instrument_html(
                rendered_html,
                campaign_id=int(campaign_id),
                recipient_id=int(recipient["id"]),
            ) or None
            headers = {
                "List-Unsubscribe": f"<{unsubscribe_url}>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            }
            try:
                sent = bool(manager.send_email(
                    email,
                    str(campaign["subject"]),
                    body,
                    idempotency_key=f"newsletter:{int(campaign_id)}:{normalized}",
                    extra_headers=headers,
                    html_body=html_body,
                ))
                error = "" if sent else (str(getattr(manager, "last_error", "") or "Provider rejected the email."))
                message_id = str(getattr(manager, "last_provider_message_id", "") or "") if sent else ""
            except Exception as exc:  # noqa: BLE001 - provider exceptions are recorded safely
                sent = False
                message_id = ""
                error = str(exc).strip()[:500] or exc.__class__.__name__
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE newsletter_campaign_recipients
                       SET status = ?, provider_message_id = ?, error = ?, sent_at = CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE sent_at END,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    ("sent" if sent else "failed", message_id[:200], error[:500], 1 if sent else 0, int(recipient["id"])),
                )
                conn.commit()
            if sent:
                batch["sent"] += 1
            else:
                batch["failed"] += 1
            if self._send_delay_seconds > 0 and batch["attempted"] < len(pending_batch):
                time.sleep(self._send_delay_seconds)

        with connect_database(self.db_path) as conn:
            counts = self._campaign_counts(conn, int(campaign_id))
            final_status = (
                "sent" if counts["failed"] == 0
                else "completed_with_failures"
            ) if counts["pending"] == 0 else "sending"
            last_error = "" if batch["failed"] == 0 else "One or more newsletter emails failed; review before retrying."
            conn.execute(
                """UPDATE newsletter_campaigns
                   SET status = ?, total_recipients = ?, sent_count = ?, failed_count = ?,
                       skipped_count = ?, last_error = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (
                    final_status, counts["total"], counts["sent"], counts["failed"],
                    counts["skipped_suppressed"], last_error, int(campaign_id),
                ),
            )
            if counts["pending"] == 0:
                self._audit(
                    conn, entity_type="newsletter_campaign", entity_id=int(campaign_id),
                    event_type="send_completed" if final_status == "sent" else "send_completed_with_failures",
                    actor=actor, after=counts,
                )
            conn.commit()
            campaign = self._campaign_row(conn, int(campaign_id))
        return {
            "status": campaign["status"],
            "campaign": campaign,
            "batch": batch,
            "counts": counts,
            "summary": self.summary(),
        }
