"""Owned-audience newsletter subscribers, imports, suppressions and campaigns."""

from __future__ import annotations

import csv
import json
import os
import secrets
import time
from datetime import datetime, timezone
from html import escape
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote

from guest_database_manager.db_connection import connect_database
from guest_database_manager.social_funnel import is_valid_subscriber_email, normalize_email
from guest_database_manager.social_text import plain_line

MAX_IMPORT_ROWS = 50_000
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_CAMPAIGN_BODY = 50_000
PUBLIC_URL_ENV = "MIRROR_TALK_PUBLIC_URL"
DEFAULT_PUBLIC_URL = "https://guest-processing-production.up.railway.app"
SEND_DELAY_ENV = "MIRROR_TALK_NEWSLETTER_SEND_DELAY_SECONDS"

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
    ):
        self.db_path = str(db_path)
        self._email_manager_factory = email_manager_factory
        self._public_url = public_url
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

    def suppress_email(self, email: str, *, reason: str = "manual_do_not_send", actor: str = "operator") -> Dict[str, Any]:
        address = str(email or "").strip()
        if not is_valid_subscriber_email(address):
            raise NewsletterError("Enter a valid email address to suppress.")
        normalized = normalize_email(address)
        safe_reason = plain_line(reason)[:120] or "manual_do_not_send"
        with connect_database(self.db_path) as conn:
            created = self._suppress_conn(
                conn, email=address, normalized=normalized,
                reason=safe_reason, source="dashboard", actor=actor,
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
                          sent_count, failed_count, skipped_count, last_error
                   FROM newsletter_campaigns ORDER BY id DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def dashboard(self) -> Dict[str, Any]:
        return {
            "summary": self.summary(),
            "subscribers": self.list_subscribers(),
            "suppressions": self.list_suppressions(),
            "imports": self.list_imports(),
            "campaigns": self.list_campaigns(),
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
        display_name = plain_line(name) or "Friend"
        first_name = display_name.split(" ", 1)[0] if display_name else "Friend"
        rendered = body_text.replace("{{name}}", display_name).replace("{{first_name}}", first_name)
        return (
            rendered.rstrip() + "\n\n---\n"
            "You are receiving this because you subscribed to Mirror Talk updates or opted in for newsletter updates.\n"
            f"Unsubscribe: {unsubscribe_url}"
        )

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
