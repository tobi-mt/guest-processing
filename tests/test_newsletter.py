"""Tests for newsletter imports, permanent suppression and approved campaigns."""

import sqlite3

import pytest

from guest_database_manager.newsletter import NewsletterError, NewsletterService


class FakeEmailManager:
    def __init__(self):
        self.cc_email = "cc@example.com"
        self.bcc_email = "archive@example.com"
        self.last_error = ""
        self.last_provider_message_id = "msg-1"
        self.sent = []

    def is_configured(self):
        return True

    def send_email(self, to_email, subject, body, *, attachments=None, idempotency_key="", cc_emails=None, extra_headers=None):
        self.sent.append({
            "to": to_email,
            "subject": subject,
            "body": body,
            "idempotency_key": idempotency_key,
            "extra_headers": extra_headers or {},
        })
        self.last_error = ""
        self.last_provider_message_id = f"msg-{len(self.sent)}"
        return True


def _csv(rows):
    return "Email,Name,Email subscription\n" + "\n".join(
        f"{email},{name},{status}" for email, name, status in rows
    ) + "\n"


def test_wordpress_import_activates_only_subscribed_and_suppresses_rest(temp_db):
    service = NewsletterService(temp_db.db_path, send_delay_seconds=0)
    first = _csv([
        ("active@example.com", "Active Listener", "Subscribed"),
        ("paused@example.com", "Paused Listener", "Emails paused"),
        ("bounced@example.com", "Bounced Listener", "Bounced"),
        ("notsub@example.com", "Not Subscribed", "Not subscribed"),
        ("unknown@example.com", "Unknown Status", "Weird status"),
        ("invalid-email", "Invalid", "Subscribed"),
    ])

    result = service.import_wordpress_csv(first, filename="subscribers.csv", actor="tester")

    assert result["total_rows"] == 6
    assert result["subscribed_added"] == 1
    assert result["suppressed_added"] == 3
    assert result["skipped_unknown_status"] == 1
    assert result["skipped_invalid_email"] == 1
    summary = service.summary()
    assert summary["subscribers_active"] == 1
    assert summary["suppressed_total"] == 3
    assert summary["eligible_recipients"] == 1
    assert service.list_imports()[0]["filename"] == "subscribers.csv"

    second = _csv([
        ("active@example.com", "Active Updated", "Subscribed"),
        ("paused@example.com", "Paused Listener", "Subscribed"),
        ("bounced@example.com", "Bounced Listener", "Subscribed"),
    ])
    repeated = service.import_wordpress_csv(second, actor="tester")
    assert repeated["subscribed_updated"] == 1
    assert repeated["skipped_suppressed"] == 2
    assert repeated["suppressed_added"] == 0
    summary = service.summary()
    assert summary["subscribers_active"] == 1
    assert summary["suppressed_total"] == 3

    service.suppress_email("active@example.com", reason="manual_do_not_send", actor="tester")
    assert service.summary()["eligible_recipients"] == 0
    third = _csv([("active@example.com", "Active Updated", "Subscribed")])
    again = service.import_wordpress_csv(third, actor="tester")
    assert again["skipped_suppressed"] == 1
    assert service.summary()["subscribers_active"] == 0


def test_guest_opt_in_sync_only_enrolls_explicit_consent_and_respects_suppression(temp_db):
    service = NewsletterService(temp_db.db_path, send_delay_seconds=0)
    for name, email in (
        ("Opted In Guest", "opted@example.com"),
        ("Suppressed Guest", "suppressed@example.com"),
        ("No Consent Guest", "noconsent@example.com"),
    ):
        guest = temp_db.insert_guest({"full_name": name, "email": email})
        guest_id = guest["id"] if isinstance(guest, dict) else int(guest)
        if name != "No Consent Guest":
            with sqlite3.connect(temp_db.db_path) as conn:
                conn.execute("UPDATE guests SET marketing_opt_in = 1 WHERE id = ?", (guest_id,))
                conn.commit()
    service.suppress_email("suppressed@example.com", reason="manual_do_not_send", actor="tester")

    result = service.sync_guest_opt_ins(actor="tester")
    assert result["added"] == 1
    assert result["skipped_suppressed"] == 1
    summary = service.summary()
    assert summary["subscribers_active"] == 1
    assert summary["guests_opted_in"] == 2
    assert summary["guests_without_marketing_opt_in"] >= 1
    assert summary["eligible_recipients"] == 1
    assert service.sync_guest_opt_ins(actor="tester")["added"] == 0


def test_unsubscribe_is_prefetch_safe_and_permanent_across_reimports(temp_db):
    service = NewsletterService(temp_db.db_path, send_delay_seconds=0)
    service.import_wordpress_csv(_csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester")
    with sqlite3.connect(temp_db.db_path) as conn:
        token = conn.execute(
            "SELECT unsubscribe_token FROM newsletter_subscribers WHERE normalized_email = 'reader@example.com'"
        ).fetchone()[0]
    assert token
    preview = service.unsubscribe_preview(token)
    assert preview["email"] == "reader@example.com"
    assert preview["masked_email"].startswith("r***@")

    result = service.unsubscribe_token(token)
    assert result["status"] == "unsubscribed"
    assert service.summary()["subscribers_active"] == 0
    assert service.summary()["suppressed_total"] == 1

    reimport = service.import_wordpress_csv(
        _csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester"
    )
    assert reimport["skipped_suppressed"] == 1
    assert service.summary()["subscribers_active"] == 0

    with pytest.raises(NewsletterError, match="invalid or has expired"):
        service.unsubscribe_token("not-a-real-token")


def test_campaign_requires_approval_and_confirmation_and_skips_new_suppression(temp_db):
    manager = FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    service.import_wordpress_csv(_csv([
        ("alice@example.com", "Alice", "Subscribed"),
        ("bob@example.com", "Bob", "Subscribed"),
    ]), actor="tester")
    created = service.create_campaign(
        subject="A thoughtful note", body_text="Hello {{first_name}}, here is an update.", actor="tester"
    )
    campaign_id = created["campaign"]["id"]
    assert created["campaign"]["status"] == "draft"

    with pytest.raises(NewsletterError, match="Approve the campaign"):
        service.send_campaign(campaign_id, actor="tester", confirm=True)
    approved = service.approve_campaign(campaign_id, actor="tester")
    assert approved["campaign"]["status"] == "approved"
    assert approved["campaign"]["total_recipients"] == 2

    with pytest.raises(NewsletterError, match="Confirm the send"):
        service.send_campaign(campaign_id, actor="tester", confirm=False)

    first = service.send_campaign(campaign_id, actor="tester", confirm=True, batch_limit=1)
    assert first["batch"] == {"attempted": 1, "sent": 1, "failed": 0, "skipped_suppressed": 0}
    assert first["campaign"]["status"] == "sending"
    assert manager.cc_email is None and manager.bcc_email is None
    assert len(manager.sent) == 1
    sent = manager.sent[0]
    assert sent["subject"] == "A thoughtful note"
    assert "Hello Alice, here is an update." in sent["body"]
    assert "https://podcast.example/newsletter/unsubscribe?token=" in sent["body"]
    assert sent["extra_headers"]["List-Unsubscribe"].startswith("<https://podcast.example/newsletter/unsubscribe?token=")
    assert sent["extra_headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert sent["idempotency_key"].startswith(f"newsletter:{campaign_id}:")

    with sqlite3.connect(temp_db.db_path) as conn:
        bob_token = conn.execute(
            "SELECT unsubscribe_token FROM newsletter_subscribers WHERE normalized_email = 'bob@example.com'"
        ).fetchone()[0]
    service.unsubscribe_token(bob_token)
    second = service.send_campaign(campaign_id, actor="tester", confirm=True, batch_limit=25)
    assert second["batch"] == {"attempted": 1, "sent": 0, "failed": 0, "skipped_suppressed": 1}
    assert second["campaign"]["status"] == "sent"
    assert second["counts"] == {"total": 2, "pending": 0, "sent": 1, "failed": 0, "skipped_suppressed": 1}
    assert len(manager.sent) == 1

    processed = service.send_campaign(campaign_id, actor="tester", confirm=True)
    assert processed["status"] == "already_processed"
    assert len(manager.sent) == 1
