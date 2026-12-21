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

    def send_email(self, to_email, subject, body, *, attachments=None, idempotency_key="", cc_emails=None, extra_headers=None, html_body=None):
        self.sent.append({
            "to": to_email,
            "subject": subject,
            "body": body,
            "html_body": html_body or "",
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


def test_guest_profile_sync_adds_all_active_guests_and_never_overrides_opt_outs(temp_db):
    service = NewsletterService(temp_db.db_path, send_delay_seconds=0)
    active = temp_db.insert_guest({"full_name": "Active Guest", "email": "active@example.com"})
    active_id = active["id"] if isinstance(active, dict) else int(active)
    duplicate = temp_db.insert_guest({"full_name": "Duplicate Guest", "email": "ACTIVE@example.com"})
    duplicate_id = duplicate["id"] if isinstance(duplicate, dict) else int(duplicate)
    suppressed = temp_db.insert_guest({"full_name": "Suppressed Guest", "email": "suppressed@example.com"})
    suppressed_id = suppressed["id"] if isinstance(suppressed, dict) else int(suppressed)
    merged = temp_db.insert_guest({"full_name": "Merged Guest", "email": "merged@example.com"})
    merged_id = merged["id"] if isinstance(merged, dict) else int(merged)
    temp_db.insert_guest({"full_name": "Invalid Guest", "email": "not-an-email"})
    temp_db.insert_guest({"full_name": "No Email Guest", "email": ""})
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute("UPDATE guests SET identity_status = 'merged' WHERE id = ?", (merged_id,))
        conn.commit()
    service.suppress_email("suppressed@example.com", reason="manual_do_not_send", actor="tester")

    with pytest.raises(NewsletterError, match="Confirm adding"):
        service.sync_guest_profiles(actor="tester")
    result = service.sync_guest_profiles(actor="tester", confirm=True)
    assert result["added"] == 1
    assert result["skipped_suppressed"] == 1
    assert result["skipped_duplicate"] == 1
    assert result["skipped_merged"] == 1
    assert result["invalid"] == 2
    assert result["unique_valid_guests"] == 2
    assert result["import_id"]
    summary = service.summary()
    assert summary["subscribers_active"] == 1
    assert summary["active_by_source"] == {"guest-profile": 1}
    subscriber = service.list_subscribers()[0]
    assert subscriber["email"] == "active@example.com"
    assert subscriber["source"] == "guest-profile"
    assert subscriber["consent_basis"] == "guest_relationship_opt_out"

    repeated = service.sync_guest_profiles(actor="tester", confirm=True)
    assert repeated["added"] == 0 and repeated["updated"] == 0

    with sqlite3.connect(temp_db.db_path) as conn:
        token = conn.execute(
            "SELECT unsubscribe_token FROM newsletter_subscribers WHERE normalized_email = 'active@example.com'"
        ).fetchone()[0]
    service.unsubscribe_token(token)
    after_unsubscribe = service.sync_guest_profiles(actor="tester", confirm=True)
    assert after_unsubscribe["added"] == 0
    assert after_unsubscribe["skipped_suppressed"] >= 1
    assert service.summary()["subscribers_active"] == 0


def test_newsletter_analytics_overview_reports_audience_delivery_and_guest_coverage(temp_db):
    manager = FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    temp_db.insert_guest({"full_name": "Guest One", "email": "guest1@example.com"})
    temp_db.insert_guest({"full_name": "Guest Two", "email": "guest2@example.com"})
    service.suppress_email("guest2@example.com", reason="manual_do_not_send", actor="tester")
    sync = service.sync_guest_profiles(actor="tester", confirm=True)
    assert sync["added"] == 1 and sync["skipped_suppressed"] == 1
    service.import_wordpress_csv(_csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester")

    created = service.create_campaign(
        subject="Analytics issue", body_text="Hello {{first_name}}, here is the update.", actor="tester"
    )
    campaign_id = created["campaign"]["id"]
    service.approve_campaign(campaign_id, actor="tester")
    sent = service.send_campaign(campaign_id, actor="tester", confirm=True, batch_limit=10)
    assert sent["campaign"]["status"] == "sent"

    analytics = service.dashboard()["analytics"]
    audience = analytics["audience"]
    assert audience["active_subscribers"] == 2
    assert audience["eligible_recipients"] == 2
    assert audience["new_last_7_days"] == 2
    assert audience["active_by_source"]["guest-profile"] == 1
    assert audience["active_by_source"]["wordpress-import"] == 1

    guests = analytics["guest_profiles"]
    assert guests["total_active"] == 2
    assert guests["unique_valid_emails"] == 2
    assert guests["enrolled_active"] == 1
    assert guests["suppressed_or_unsubscribed"] == 1
    assert guests["not_synced"] == 0

    campaigns = analytics["campaigns"]
    assert campaigns["completed"] == 1
    assert campaigns["recipients"]["sent"] == 2
    assert campaigns["delivery_rate_pct"] == 100.0
    assert campaigns["failure_rate_pct"] == 0.0
    assert campaigns["recent"][0]["delivery_rate_pct"] == 100.0
    assert "funnel" in analytics
    assert "email_signup" in analytics["funnel"]["events"]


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


def _seed_editorial_episode(service, temp_db, *, n, title, release_date, guest="Guest", category="Personal Development"):
    created = service.create_episode({
        "guest_name": guest,
        "episode_title": title,
        "release_status": "released",
        "release_date": release_date,
    })
    episode_id = created["id"] if isinstance(created, dict) else int(created)
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            """UPDATE episodes
               SET published_title = ?, guest_name = ?, category = ?, release_status = 'released',
                   release_date = ?, rss_artwork_url = ?, published_description = ?,
                   public_episode_url = ?
               WHERE id = ?""",
            (
                title, guest, category, release_date,
                f"https://example.com/art-{n}.jpg",
                f"A thoughtful conversation with {guest} about {title}. It offers grounded perspective and practical hope.",
                f"https://example.com/episode-{n}",
                episode_id,
            ),
        )
        conn.commit()
    return episode_id


def test_intelligent_editorial_issue_plan_renders_rich_animated_html(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    now = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
    recent_titles = [
        "Why Men Feel Intense Pressure to Look Perfect",
        "When Success No Longer Feels Like You",
        "How to Raise Confident Independent Children",
    ]
    for index, title in enumerate(recent_titles):
        _seed_editorial_episode(
            service, temp_db, n=index, title=title,
            release_date=f"2026-12-{17 - index * 3:02d}T04:00:00Z",
            guest=f"Recent Guest {index}", category=["Health", "Personal Development", "Parenting"][index],
        )
    old_categories = ["Finance", "Business", "Career", "Communication", "Family"]
    for index, category in enumerate(old_categories):
        _seed_editorial_episode(
            service, temp_db, n=index + 10, title=f"Evergreen Conversation Number {index + 1}",
            release_date=f"2023-0{index + 1}-10T09:00:00Z",
            guest=f"Evergreen Guest {index + 1}", category=category,
        )
    preview = service.newsletter.preview_issue("weekly", now=now)
    assert preview["issue_type"] == "weekly"
    assert preview["recipient_count"] == 0
    picks = preview["picks"]
    assert len(picks["fresh"]) == 2
    assert len(picks["recommended"]) == 3
    assert len(picks["loved"]) >= 1
    assert "/static/newsletter-hero.gif" in preview["body_html"]
    assert "/l/" in preview["body_html"] and "/newsletter" in preview["body_html"]
    assert "{{" not in preview["body_text"]
    assert "{{" not in preview["body_html"]
    assert "Hello there," in preview["body_text"]
    assert "Hello there," in preview["body_html"]
    assert "/newsletter/unsubscribe?token=preview-token" in preview["body_html"]
    assert "<script" not in preview["body_html"].lower()
    monthly = service.newsletter.preview_issue("monthly", now=now)
    assert monthly["issue_type"] == "monthly"
    assert "December" in monthly["subject"]
    assert "What we love this month" in monthly["body_html"]


def test_weekly_autopilot_sends_once_with_rich_html_and_respects_schedule(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.web_interface import GuestWebService

    manager = FakeEmailManager()
    service = GuestWebService(temp_db.db_path)
    service.newsletter = __import__(
        "guest_database_manager.newsletter", fromlist=["NewsletterService"]
    ).NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    service.newsletter.import_wordpress_csv(
        _csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester"
    )
    now = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)  # Tuesday
    for index, release in enumerate(("2026-12-17T04:00:00Z", "2026-12-15T04:00:00Z", "2026-11-20T04:00:00Z")):
        _seed_editorial_episode(
            service, temp_db, n=index, title=f"Autopilot Episode {index + 1}",
            release_date=release, guest=f"Autopilot Guest {index + 1}",
            category=["Health", "Personal Development", "Finance"][index],
        )

    waiting = service.newsletter.run_automation(now=datetime(2026, 12, 22, 13, 0, tzinfo=timezone.utc))
    assert waiting["status"] == "disabled"
    service.newsletter.update_automation_settings({
        "weekly_enabled": True, "monthly_enabled": False,
        "weekly_weekday": 1, "weekly_hour_utc": 14,
    }, actor="tester")
    waiting = service.newsletter.run_automation(now=datetime(2026, 12, 22, 13, 59, tzinfo=timezone.utc))
    assert waiting["status"] == "waiting"

    sent = service.newsletter.run_automation(now=now)
    assert sent["status"] == "sent"
    assert len(manager.sent) == 1
    message = manager.sent[0]
    assert "newsletter-hero.gif" in message["html_body"]
    assert "{{" not in message["body"]
    assert "{{" not in message["html_body"]
    assert "Hello Reader," in message["html_body"]
    assert "/newsletter/unsubscribe?token=" in message["html_body"]
    assert "Autopilot Episode" in message["html_body"] or "Evergreen" in message["html_body"]
    issues = service.newsletter.list_issues()
    assert issues[0]["issue_type"] == "weekly"
    assert issues[0]["status"] == "sent"
    assert issues[0]["sent_at"]

    repeated = service.newsletter.run_automation(now=now)
    assert repeated["status"] == "already_processed"
    assert len(manager.sent) == 1
