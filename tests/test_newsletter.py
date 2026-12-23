"""Tests for newsletter imports, permanent suppression and approved campaigns."""

import re
import sqlite3
from html import unescape
from urllib.parse import parse_qs, urlsplit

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
    temp_db.insert_guest({"full_name": "Active Guest", "email": "active@example.com"})
    temp_db.insert_guest({"full_name": "Duplicate Guest", "email": "ACTIVE@example.com"})
    temp_db.insert_guest({"full_name": "Suppressed Guest", "email": "suppressed@example.com"})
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


def test_campaign_engagement_tracking_records_opens_clicks_and_skips_unsubscribe(temp_db):
    manager = FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    service.import_wordpress_csv(
        _csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester"
    )
    created = service.create_campaign(
        subject="Tracked note",
        body_text="Hello {{first_name}},\n\nListen: https://example.com/episode\n\nThank you.",
        actor="tester",
    )
    campaign_id = created["campaign"]["id"]
    service.approve_campaign(campaign_id, actor="tester")
    service.send_campaign(campaign_id, actor="tester", confirm=True, batch_limit=5)

    html = manager.sent[0]["html_body"]
    assert "/api/newsletter/track/open?" in html
    assert "/api/newsletter/track/click?" in html
    assert "/newsletter/unsubscribe?token=" in html
    click_urls = re.findall(r'href="([^"]*/api/newsletter/track/click\?[^"]*)"', html)
    assert click_urls
    click_query = parse_qs(urlsplit(unescape(click_urls[0])).query)
    assert click_query["u"] == ["https://example.com/episode"]
    campaign_value = int(click_query["c"][0])
    recipient_value = int(click_query["r"][0])
    signature = click_query["s"][0]
    assert service.verify_tracking_signature(
        "click", campaign_value, recipient_value, signature, "https://example.com/episode"
    )
    assert not service.verify_tracking_signature(
        "click", campaign_value, recipient_value, signature + "x", "https://example.com/episode"
    )
    for url in click_urls:
        assert "/newsletter/unsubscribe" not in parse_qs(urlsplit(unescape(url)).query)["u"][0]

    click = service.record_tracking_event(
        "click", campaign_value, recipient_value,
        target="https://example.com/episode",
        user_agent="Mozilla/5.0 (Macintosh) Chrome/124 Safari/537.36",
    )
    assert click["recorded"] is True
    bot = service.record_tracking_event(
        "click", campaign_value, recipient_value,
        target="https://example.com/episode",
        user_agent="Googlebot/2.1 (+http://www.google.com/bot.html)",
    )
    assert bot == {"recorded": False, "reason": "bot"}

    open_match = re.search(r'src="([^"]*/api/newsletter/track/open\?[^"]*)"', html)
    assert open_match
    open_query = parse_qs(urlsplit(unescape(open_match.group(1))).query)
    open_c = int(open_query["c"][0])
    open_r = int(open_query["r"][0])
    assert service.verify_tracking_signature("open", open_c, open_r, open_query["s"][0])
    assert service.record_tracking_event("open", open_c, open_r)["recorded"] is True

    analytics = service.analytics()
    engagement = analytics["campaigns"]["engagement"]
    assert engagement["unique_opens"] == 1
    assert engagement["total_opens"] == 1
    assert engagement["unique_clicks"] == 1
    assert engagement["total_clicks"] == 1
    assert engagement["open_rate_pct"] == 100.0
    assert engagement["click_rate_pct"] == 100.0
    recent = analytics["campaigns"]["recent"][0]
    assert recent["unique_opens"] == 1
    assert recent["unique_clicks"] == 1
    assert "Email open tracking is not enabled" not in analytics["notes"]


def test_send_test_issue_does_not_create_campaign_or_touch_subscribers(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    manager = FakeEmailManager()
    service = GuestWebService(temp_db.db_path)
    service.newsletter = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    _seed_editorial_episode(
        service, temp_db, n=1, title="Test Send Episode",
        release_date="2026-12-17T04:00:00Z",
    )
    result = service.newsletter.send_test_issue(
        "weekly", to_email="tester@example.com", actor="tester"
    )
    assert result["status"] == "sent"
    assert result["to_email"] == "tester@example.com"
    assert result["subject"].startswith("[TEST] ")
    assert len(manager.sent) == 1
    assert manager.sent[0]["to"] == "tester@example.com"
    assert "{{" not in manager.sent[0]["body"]
    assert "{{" not in manager.sent[0]["html_body"]
    assert service.newsletter.list_campaigns() == []
    assert service.newsletter.summary()["subscribers_active"] == 0
    with pytest.raises(NewsletterError, match="valid email"):
        service.newsletter.send_test_issue("weekly", to_email="nope", actor="tester")


def test_resend_bounce_and_complaint_webhooks_auto_suppress_newsletter_subscribers(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    service.newsletter.import_wordpress_csv(
        _csv([
            ("bounced@example.com", "Bounced", "Subscribed"),
            ("complained@example.com", "Complained", "Subscribed"),
            ("safe@example.com", "Safe", "Subscribed"),
        ]),
        actor="tester",
    )
    bounce_payload = {
        "type": "email.bounced",
        "created_at": "2026-12-21T12:00:00Z",
        "data": {
            "email_id": "resend-bounce-1",
            "to": ["bounced@example.com"],
            "bounce": {"message": "Mailbox not found"},
        },
    }
    bounced = service.record_resend_webhook(bounce_payload, provider_event_id="evt-bounce-1")
    assert bounced["duplicate"] is False
    assert bounced["newsletter_suppressed"] == 1
    assert bounced["newsletter_events_recorded"] == 1
    summary = service.newsletter.summary()
    assert summary["subscribers_active"] == 2
    assert summary["suppression_reasons"]["resend_bounced"] == 1
    assert summary["suppression_reasons"].get("resend_complaint", 0) == 0

    complaint_payload = {
        "type": "email.complained",
        "created_at": "2026-12-21T12:05:00Z",
        "data": {"email_id": "resend-complaint-1", "to": ["complained@example.com"]},
    }
    complained = service.record_resend_webhook(complaint_payload, provider_event_id="evt-complaint-1")
    assert complained["duplicate"] is False
    assert complained["newsletter_suppressed"] == 1
    summary = service.newsletter.summary()
    assert summary["subscribers_active"] == 1
    assert summary["suppression_reasons"]["resend_complaint"] == 1
    suppressed = {row["email"]: row["reason"] for row in service.newsletter.list_suppressions()}
    assert suppressed["bounced@example.com"] == "resend_bounced"
    assert suppressed["complained@example.com"] == "resend_complaint"
    assert "safe@example.com" not in suppressed

    duplicate = service.record_resend_webhook(bounce_payload, provider_event_id="evt-bounce-1")
    assert duplicate["duplicate"] is True
    assert "newsletter_suppressed" not in duplicate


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
    assert "cdn.jsdelivr.net/gh/tobi-mt/guest-processing@" in preview["body_html"]
    assert "newsletter-hero.gif" in preview["body_html"]
    assert "mirror-talk-logo.png" in preview["body_html"]
    assert "https://guest-processing-production.up.railway.app/static/newsletter-hero.gif" not in preview["body_html"]
    assert "https://guest-processing-production.up.railway.app/static/mirror-talk-logo.png" not in preview["body_html"]
    assert "/l/" in preview["body_html"] and "/newsletter" in preview["body_html"]
    assert "{{" not in preview["body_text"]
    assert "{{" not in preview["body_html"]
    assert "Merry Christmas, there," in preview["body_text"]
    assert "Merry Christmas, there," in preview["body_html"]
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
    assert "Merry Christmas, Reader," in message["html_body"]
    assert "/newsletter/unsubscribe?token=" in message["html_body"]
    assert "Autopilot Episode" in message["html_body"] or "Evergreen" in message["html_body"]
    issues = service.newsletter.list_issues()
    assert issues[0]["issue_type"] == "weekly"
    assert issues[0]["status"] == "sent"
    assert issues[0]["sent_at"]

    repeated = service.newsletter.run_automation(now=now)
    assert repeated["status"] == "already_processed"
    assert len(manager.sent) == 1


def test_seasonal_christmas_and_new_year_previews_use_theme_copy_and_palette(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    _seed_editorial_episode(
        service, temp_db, n=0, title="A Quiet Christmas Conversation",
        release_date="2026-12-15T04:00:00Z", guest="Holiday Guest", category="Health",
    )
    _seed_editorial_episode(
        service, temp_db, n=1, title="Starting the Year with Intention",
        release_date="2026-12-20T04:00:00Z", guest="New Year Guest", category="Personal Development",
    )
    _seed_editorial_episode(
        service, temp_db, n=2, title="An Evergreen Conversation About Rest",
        release_date="2025-01-10T09:00:00Z", guest="Evergreen Guest", category="Career",
    )

    christmas = service.newsletter.preview_issue(
        "weekly", now=datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
    )
    assert christmas["seasonal_theme"]["slug"] == "christmas"
    assert christmas["subject"].startswith("Merry Christmas from Mirror Talk: ")
    assert "Merry Christmas, there," in christmas["body_html"]
    assert "THE CHRISTMAS EDIT" in christmas["body_html"]
    assert "#a6332e" in christmas["body_html"]
    assert "#b65324" not in christmas["body_html"]

    new_year = service.newsletter.preview_issue(
        "weekly", now=datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)
    )
    assert new_year["seasonal_theme"]["slug"] == "new_year"
    assert new_year["subject"].startswith("Happy New Year from Mirror Talk: ")
    assert "Happy New Year, there," in new_year["body_html"]
    assert "THE NEW YEAR EDIT" in new_year["body_html"]
    assert "#9a6a1f" in new_year["body_html"]

    regular_december = service.newsletter.preview_issue(
        "monthly", now=datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    )
    assert regular_december["seasonal_theme"] is None
    assert regular_december["subject"].startswith("The Mirror Talk Monthly:")

    new_year_monthly = service.newsletter.preview_issue(
        "monthly", now=datetime(2027, 1, 4, 15, 0, tzinfo=timezone.utc)
    )
    assert new_year_monthly["seasonal_theme"]["slug"] == "new_year"
    assert new_year_monthly["subject"] == "Happy New Year from Mirror Talk · A fresh page for January"
    assert "THE MONTHLY EDIT · NEW YEAR · JANUARY 2027" in new_year_monthly["body_html"]


def test_seasonal_themed_month_collection_prefers_matching_episodes(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    for index, release in enumerate((
        "2026-04-28T04:00:00Z", "2026-04-21T04:00:00Z", "2026-04-14T04:00:00Z",
    )):
        _seed_editorial_episode(
            service, temp_db, n=index, title=f"Spring Episode {index + 1}",
            release_date=release, guest=f"Spring Guest {index + 1}",
            category=["Health", "Parenting", "Career"][index],
        )
    keyword_episode_id = _seed_editorial_episode(
        service, temp_db, n=20, title="Healing Anxiety and Burnout at Work",
        release_date="2025-02-10T09:00:00Z", guest="Calm Guest", category="Business",
    )
    for index, category in enumerate(("Finance", "Leadership", "Communication")):
        _seed_editorial_episode(
            service, temp_db, n=21 + index, title=f"Evergreen Story {index + 1}",
            release_date=f"2025-0{index + 3}-10T09:00:00Z",
            guest=f"Evergreen Guest {index + 1}", category=category,
        )

    preview = service.newsletter.preview_issue(
        "monthly", now=datetime(2026, 5, 4, 15, 0, tzinfo=timezone.utc)
    )
    assert preview["seasonal_theme"]["slug"] == "mental_health_month"
    assert preview["subject"].startswith(
        "The Mirror Talk Monthly · Mental Health Awareness Month"
    )
    assert keyword_episode_id in preview["picks"]["recommended"]
    assert "Mental Health Awareness Month collection" in preview["body_html"]
    assert "MENTAL HEALTH AWARENESS MONTH COLLECTION" in preview["body_text"]
    assert "#2f6f73" in preview["body_html"]
    assert "#b65324" not in preview["body_html"]

    late_weekly = service.newsletter.preview_issue(
        "weekly", now=datetime(2026, 5, 19, 15, 0, tzinfo=timezone.utc)
    )
    assert late_weekly["seasonal_theme"] is None
    assert late_weekly["subject"].startswith(("This week at Mirror Talk", "The Weekly Edit"))


def test_newsletter_html_uses_fluid_mobile_safe_layout(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    for index, release in enumerate((
        "2026-12-21T04:00:00Z", "2026-12-18T04:00:00Z", "2026-12-15T04:00:00Z",
    )):
        _seed_editorial_episode(
            service, temp_db, n=index, title=f"Responsive Episode {index + 1}",
            release_date=release, guest=f"Mobile Guest {index + 1}",
            category=["Health", "Personal Development", "Finance"][index],
        )
    for index, category in enumerate(("Business", "Career", "Family")):
        _seed_editorial_episode(
            service, temp_db, n=10 + index, title=f"Evergreen Mobile Episode {index + 1}",
            release_date=f"2024-0{index + 1}-10T09:00:00Z",
            guest=f"Mobile Evergreen {index + 1}", category=category,
        )

    html = service.newsletter.preview_issue(
        "weekly", now=datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
    )["body_html"]

    # The shell must stay fluid even in clients that ignore media queries.
    assert 'class="nl-shell" width="100%"' in html
    assert "width:100%;max-width:640px" in html
    assert 'class="nl-shell" width="640"' not in html
    assert "style=\"width:640px;max-width:640px" not in html
    assert "<!--[if mso]>" in html
    # Mobile enhancement uses Gmail-safe lowercase media features only.
    assert "@media screen and (max-width: 600px)" in html
    assert "prefers-reduced-motion" not in html
    assert "letter-spacing:2.4px" in html
    # Cards use fluid columns and scalable images instead of fixed 134px art.
    assert 'class="nl-card-cell nl-card-image"' in html
    assert 'width="34%"' in html
    assert "table-layout:fixed" in html
    assert "width:100%;max-width:134px;height:auto" in html
    assert "width:134px;height:134px;object-fit:cover" not in html
    assert "display:block !important; width:100% !important" not in html
    # Long titles, eyebrows, and intros can wrap without clipping their boxes.
    assert "overflow-wrap:break-word" in html
    assert "word-wrap:break-word" in html


def test_newsletter_dashboard_includes_seasonal_calendar(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    dashboard = service.newsletter.dashboard()
    seasonal = dashboard["seasonal"]
    assert "current" in seasonal and "upcoming" in seasonal
    assert any(theme["slug"] == "christmas" for theme in seasonal["themes"])
    assert any(theme["slug"] == "mental_health_month" for theme in seasonal["themes"])


def test_weekly_autopilot_catches_up_after_missed_slot_using_scheduled_date(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.newsletter import NewsletterService
    from guest_database_manager.web_interface import GuestWebService

    manager = FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    web_service = GuestWebService(temp_db.db_path)
    web_service.newsletter = service
    service.import_wordpress_csv(
        _csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester"
    )
    for index, release in enumerate((
        "2026-12-17T04:00:00Z", "2026-12-15T04:00:00Z", "2026-11-20T04:00:00Z",
    )):
        _seed_editorial_episode(
            web_service, temp_db, n=index, title=f"Christmas Catch-up Episode {index + 1}",
            release_date=release, guest=f"Catch-up Guest {index + 1}",
            category=["Health", "Personal Development", "Finance"][index],
        )
    service.update_automation_settings({
        "weekly_enabled": True, "monthly_enabled": False,
        "weekly_weekday": 1, "weekly_hour_utc": 14,
    }, actor="tester")

    # Tuesday Dec 22 14:00 UTC was missed; the next startup is Wednesday morning.
    result = service.run_automation(now=datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc))

    assert result["status"] == "sent"
    assert result["issue_type"] == "weekly"
    assert result["issue_key"] == "2026-W52"
    assert result["scheduled_at"] == "2026-12-22T14:00:00Z"
    assert result["catch_up"] is True
    assert len(manager.sent) == 1
    # The catch-up keeps the scheduled date's seasonal edition.
    assert result["campaign"]["subject"].startswith("Merry Christmas from Mirror Talk: ")
    assert result["campaign"]["theme_slug"] == "christmas"

    repeated = service.run_automation(now=datetime(2026, 12, 23, 10, 5, tzinfo=timezone.utc))
    assert repeated["status"] == "already_processed"
    assert len(manager.sent) == 1


def test_autopilot_catch_up_window_expires_and_lock_prevents_overlap(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.newsletter import NewsletterService

    manager = FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    service.update_automation_settings({
        "weekly_enabled": True, "monthly_enabled": False,
        "weekly_weekday": 1, "weekly_hour_utc": 14,
    }, actor="tester")

    expired = service.run_automation(
        now=datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        catchup_hours=12,
    )
    assert expired["status"] == "not_due"
    assert manager.sent == []

    assert service._acquire_automation_lock("other-worker") is True
    busy = service.run_automation(now=datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc))
    assert busy["status"] == "busy"
    assert service._acquire_automation_lock("another-worker") is False
    service._release_automation_lock("other-worker")
    assert service._acquire_automation_lock("another-worker") is True
    service._release_automation_lock("another-worker")


def test_monthly_autopilot_catches_up_and_replaces_same_day_weekly(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.newsletter import NewsletterService
    from guest_database_manager.web_interface import GuestWebService

    manager = FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    web_service = GuestWebService(temp_db.db_path)
    web_service.newsletter = service
    service.import_wordpress_csv(
        _csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester"
    )
    _seed_editorial_episode(
        web_service, temp_db, n=0, title="Starting the Year with Intention",
        release_date="2026-12-20T04:00:00Z", guest="New Year Guest",
        category="Personal Development",
    )
    _seed_editorial_episode(
        web_service, temp_db, n=1, title="An Evergreen Conversation About Rest",
        release_date="2025-01-10T09:00:00Z", guest="Evergreen Guest", category="Health",
    )
    service.update_automation_settings({
        "weekly_enabled": True, "monthly_enabled": True,
        "weekly_weekday": 1, "weekly_hour_utc": 14,
        "monthly_weekday": 1, "monthly_hour_utc": 14,
    }, actor="tester")

    # First Tuesday of January 2027 was Jan 5 14:00 UTC; wake next morning.
    monthly = service.run_automation(now=datetime(2027, 1, 6, 10, 0, tzinfo=timezone.utc))
    assert monthly["status"] == "sent"
    assert monthly["issue_type"] == "monthly"
    assert monthly["issue_key"] == "2027-01"
    assert monthly["scheduled_at"] == "2027-01-05T14:00:00Z"
    assert monthly["catch_up"] is True
    assert monthly["campaign"]["subject"] == "Happy New Year from Mirror Talk · A fresh page for January"
    assert len(manager.sent) == 1

    # Monthly replaces weekly on the shared first-Tuesday slot.
    same_week = service.run_automation(now=datetime(2027, 1, 6, 10, 5, tzinfo=timezone.utc))
    assert same_week["status"] == "already_processed"
    assert same_week["issue_type"] == "monthly"
    assert len(manager.sent) == 1

    # The weekly issue resumes on the following Tuesday.
    next_week = service.run_automation(now=datetime(2027, 1, 12, 15, 0, tzinfo=timezone.utc))
    assert next_week["status"] == "sent"
    assert next_week["issue_type"] == "weekly"
    assert next_week["issue_key"] == service._issue_key(
        "weekly", datetime(2027, 1, 12, 15, 0, tzinfo=timezone.utc)
    )
    assert len(manager.sent) == 2


def test_prepare_christmas_eve_special_creates_rich_idempotent_draft(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.newsletter import NewsletterError, NewsletterService
    from guest_database_manager.web_interface import GuestWebService

    manager = FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    web_service = GuestWebService(temp_db.db_path)
    web_service.newsletter = service
    service.import_wordpress_csv(
        _csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester"
    )
    for index, release in enumerate((
        "2026-12-21T04:00:00Z", "2026-12-18T04:00:00Z", "2026-12-15T04:00:00Z",
    )):
        _seed_editorial_episode(
            web_service, temp_db, n=index, title=f"Christmas Eve Conversation {index + 1}",
            release_date=release, guest=f"Christmas Guest {index + 1}",
            category=["Health", "Personal Development", "Finance"][index],
        )
    for index, category in enumerate(("Business", "Career", "Family")):
        _seed_editorial_episode(
            web_service, temp_db, n=10 + index, title=f"Evergreen Holiday Reflection {index + 1}",
            release_date=f"2024-0{index + 1}-10T09:00:00Z",
            guest=f"Reflection Guest {index + 1}", category=category,
        )

    with pytest.raises(NewsletterError, match="December 24"):
        service.prepare_christmas_eve_special(
            issue_date=datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc),
            actor="tester",
        )

    result = service.prepare_christmas_eve_special(
        issue_date=datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc),
        actor="tester",
    )
    campaign = result["campaign"]
    assert result["status"] == "created"
    assert campaign["status"] == "draft"
    assert campaign["kind"] == "seasonal"
    assert campaign["issue_key"] == "2026-12-24-christmas-eve"
    assert campaign["theme_slug"] == "christmas_eve"
    assert campaign["subject"].startswith("Merry Christmas Eve from Mirror Talk: ")
    assert "Merry Christmas, {{first_name}}," in campaign["body_html"]
    assert "Merry Christmas, {{first_name}}," in campaign["body_text"]
    assert "THE CHRISTMAS EVE EDIT · DECEMBER 24, 2026" in campaign["body_html"]
    assert "A quiet Christmas Eve, with room for what matters" in campaign["body_html"]
    assert "Christmas Eve listening" in campaign["body_html"]
    assert "we are glad you are here" in campaign["body_html"]
    assert "#a6332e" in campaign["body_html"]
    assert "cdn.jsdelivr.net/gh/tobi-mt/guest-processing@" in campaign["body_html"]
    assert "{{first_name}}" in campaign["body_html"]
    assert manager.sent == []
    assert len(service.list_campaigns()) == 1

    repeated = service.prepare_christmas_eve_special(
        issue_date=datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc),
        actor="tester",
    )
    assert repeated["status"] == "exists"
    assert repeated["campaign"]["id"] == campaign["id"]
    assert len(service.list_campaigns()) == 1

    refreshed = service.prepare_christmas_eve_special(
        issue_date=datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc),
        actor="tester", refresh_draft=True,
    )
    assert refreshed["status"] == "updated"
    assert refreshed["campaign"]["id"] == campaign["id"]
    assert "Merry Christmas, {{first_name}}," in refreshed["campaign"]["body_html"]

    approved = service.approve_campaign(int(campaign["id"]), actor="tester")
    assert approved["campaign"]["status"] == "approved"
    assert manager.sent == []
    approved_repeat = service.prepare_christmas_eve_special(
        issue_date=datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc),
        actor="tester", refresh_draft=True,
    )
    assert approved_repeat["status"] == "exists"


def test_newsletter_analytics_learning_signals_themes_and_growth_sync(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.growth_intelligence import GrowthIntelligence
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    api = service.newsletter
    clicked_episode_id = _seed_editorial_episode(
        service, temp_db, n=0, title="Click Learning Favorite",
        release_date="2024-01-10T09:00:00Z", guest="Clicked Guest", category="Finance",
    )
    other_episode_id = _seed_editorial_episode(
        service, temp_db, n=1, title="Other Evergreen Episode",
        release_date="2024-02-10T09:00:00Z", guest="Other Guest", category="Business",
    )
    GrowthIntelligence(temp_db.db_path).record_observations(
        [
            {
                "episode_id": episode_id,
                "provider": "podcast_host",
                "metric_name": "plays",
                "metric_value": 100,
                "traffic_scope": "all",
                "period_start": "2024-03-01",
                "period_end": "2024-03-31",
                "source_reference": "test-metrics",
            }
            for episode_id in (clicked_episode_id, other_episode_id)
        ],
        actor="tester",
    )
    api.import_wordpress_csv(
        _csv([
            (f"reader{index}@example.com", f"Reader {index}", "Subscribed")
            for index in range(40)
        ]),
        actor="tester",
    )
    clicked_url = f"https://podcast.example/l/{clicked_episode_id}/newsletter"
    with temp_db._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO newsletter_campaigns
               (name, subject, preview_text, body_text, body_html, status, created_by,
                total_recipients, sent_count, kind, issue_key, theme_slug)
               VALUES (?, ?, ?, ?, ?, 'sent', 'tester', 40, 40, 'autonomous', '2026-W01', 'christmas')""",
            (
                "Learning campaign", "Learning subject", "Learning preview", "Body",
                f'<a href="{clicked_url}">Listen</a>',
            ),
        )
        campaign_id = int(cursor.lastrowid)
        conn.execute(
            """INSERT INTO newsletter_campaign_recipients
               (campaign_id, subscriber_id, email, normalized_email, name, status, provider_message_id, sent_at)
               SELECT ?, id, email, normalized_email, name, 'sent', 'test-message', CURRENT_TIMESTAMP
               FROM newsletter_subscribers""",
            (campaign_id,),
        )
        recipients = conn.execute(
            """SELECT r.id, r.subscriber_id FROM newsletter_campaign_recipients r
               WHERE r.campaign_id = ? ORDER BY r.id""",
            (campaign_id,),
        ).fetchall()
        for index, recipient in enumerate(recipients[:4]):
            conn.execute(
                """INSERT INTO newsletter_email_events
                   (campaign_id, recipient_id, subscriber_id, event_type, target_url, provider_event_id)
                   VALUES (?, ?, ?, 'click', ?, ?)""",
                (
                    campaign_id, int(recipient[0]), int(recipient[1]),
                    clicked_url, f"evt-learning-click-{index}",
                ),
            )
        conn.commit()

    analytics = api.analytics()
    signals = {
        int(item["episode_id"]): item for item in analytics["learning"]["episode_signals"]
    }
    signal = signals[clicked_episode_id]
    assert signal["impressions"] == 40
    assert signal["unique_clicks"] == 4
    assert signal["total_clicks"] == 4
    assert signal["click_through_rate_pct"] == 10.0
    assert signal["selection_boost_pct"] == 25.0
    assert analytics["learning"]["top_links"][0]["url"] == clicked_url
    theme = analytics["campaigns"]["by_theme"][0]
    assert theme["theme_slug"] == "christmas"
    assert theme["sent"] == 40
    assert theme["click_rate_pct"] == 10.0
    assert analytics["audience"]["unsubscribed_last_30_days"] >= 0
    assert "unsubscribe_rate_pct" in analytics["audience"]

    preview = api.preview_issue(
        "monthly", now=datetime(2026, 7, 6, 15, 0, tzinfo=timezone.utc)
    )
    assert preview["picks"]["recommended"][0] == clicked_episode_id

    synced = api.sync_learning_metrics(actor="tester")
    assert synced["status"] == "ok"
    assert synced["inserted"] >= 1
    repeated = api.sync_learning_metrics(actor="tester")
    assert repeated["inserted"] == 0
    with sqlite3.connect(temp_db.db_path) as conn:
        metric_value = conn.execute(
            """SELECT metric_value FROM current_growth_metric_observations
               WHERE provider = 'newsletter' AND metric_name = 'newsletter_click_rate_pct'
               ORDER BY id DESC LIMIT 1"""
        ).fetchone()
    assert metric_value is not None
    assert float(metric_value[0]) == 10.0
    growth_dashboard = GrowthIntelligence(temp_db.db_path).dashboard()
    assert growth_dashboard["owned_audience"]["newsletter"]["newsletter_click_rate_pct"] == 10.0


def test_scheduled_campaign_sends_at_due_time_only_once(temp_db):
    from datetime import datetime, timezone
    from guest_database_manager.newsletter import NewsletterError, NewsletterService

    manager = FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
    )
    service.import_wordpress_csv(
        _csv([("reader@example.com", "Reader", "Subscribed")]), actor="tester"
    )
    campaign_id = service.create_campaign(
        subject="Scheduled Christmas note",
        body_text="Hello {{first_name}},\n\nWith care.",
        actor="tester",
    )["campaign"]["id"]

    with pytest.raises(NewsletterError, match="future"):
        service.schedule_campaign(
            campaign_id, scheduled_at="2026-12-24T07:00:00Z", actor="tester",
            now=datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc),
        )

    scheduled = service.schedule_campaign(
        campaign_id, scheduled_at="2026-12-24T08:00:00Z", actor="tester",
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )
    assert scheduled["campaign"]["status"] == "approved"
    assert scheduled["campaign"]["scheduled_at"] == "2026-12-24T08:00:00Z"

    before = service.run_automation(now=datetime(2026, 12, 24, 7, 55, tzinfo=timezone.utc))
    assert before["status"] == "disabled"
    assert manager.sent == []

    due = service.run_automation(now=datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc))
    assert due["status"] == "scheduled_processed"
    assert due["scheduled_campaigns"][0]["campaign_id"] == campaign_id
    assert due["scheduled_campaigns"][0]["status"] == "sent"
    assert len(manager.sent) == 1
    campaign = service.list_campaigns()[0]
    assert campaign["status"] == "sent"
    assert campaign["scheduled_at"] == "2026-12-24T08:00:00Z"

    repeated = service.run_automation(now=datetime(2026, 12, 24, 8, 5, tzinfo=timezone.utc))
    assert repeated["status"] == "disabled"
    assert len(manager.sent) == 1
