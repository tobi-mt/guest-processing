"""Tests for Resend Broadcasts newsletter sending and webhook integration."""

from __future__ import annotations

from urllib.parse import unquote

import pytest

from guest_database_manager.newsletter import NewsletterError, NewsletterService
from guest_database_manager.resend_broadcasts import (
    ResendBroadcastsClient,
    ResendBroadcastsError,
    ResendBroadcastsPermissionError,
)


class FakeEmailManager:
    def __init__(self):
        self.cc_email = None
        self.bcc_email = None
        self.last_error = ""
        self.last_provider_message_id = "transactional-1"
        self.sent = []

    def is_configured(self):
        return True

    def send_email(self, to_email, subject, body, *, attachments=None, idempotency_key="", cc_emails=None, extra_headers=None, html_body=None):
        self.sent.append({
            "to": to_email, "subject": subject, "body": body,
            "html_body": html_body or "", "idempotency_key": idempotency_key,
            "extra_headers": extra_headers or {},
        })
        self.last_error = ""
        self.last_provider_message_id = f"transactional-{len(self.sent)}"
        return True


class FakeBroadcastsClient:
    def __init__(self, *, remote_unsubscribed=None, permission_error=False, draft_status="draft"):
        self.remote_unsubscribed = list(remote_unsubscribed or [])
        self.permission_error = permission_error
        self.draft_status = draft_status
        self.sync_calls = []
        self.created = []
        self.sent = []
        self.get_calls = []

    def sync_audience(self, subscribers, *, suppressed_emails=(), segment_name=""):
        if self.permission_error:
            raise ResendBroadcastsPermissionError(
                "Resend Broadcasts permission error: restricted key",
                status_code=401, code="restricted_api_key", stage="segment",
            )
        resolved_name = segment_name or "Mirror Talk Newsletter"
        segment_id = (
            "seg-newsletter" if resolved_name == "Mirror Talk Newsletter"
            else "seg-" + resolved_name.lower().replace(" ", "-")
        )
        self.sync_calls.append({
            "subscribers": list(subscribers),
            "suppressed_emails": list(suppressed_emails),
            "segment_name": resolved_name,
            "segment_id": segment_id,
        })
        return {
            "segment_id": segment_id,
            "segment_name": resolved_name,
            "desired_subscribers": len(list(subscribers)),
            "remote_unsubscribed": self.remote_unsubscribed,
            "created": 0,
            "updated": 0,
            "added_to_segment": 0,
            "removed_from_segment": 0,
        }

    def create_broadcast(self, *, segment_id, subject, html, text, name=""):
        if self.permission_error:
            raise ResendBroadcastsPermissionError(
                "Resend Broadcasts permission error: restricted key",
                status_code=401, code="restricted_api_key", stage="broadcast",
            )
        self.created.append({
            "segment_id": segment_id, "subject": subject, "html": html,
            "text": text, "name": name,
        })
        return {"id": "broadcast-123"}

    def get_broadcast(self, broadcast_id):
        self.get_calls.append(broadcast_id)
        return {"id": broadcast_id, "status": self.draft_status}

    def send_broadcast(self, broadcast_id):
        if self.permission_error:
            raise ResendBroadcastsPermissionError(
                "Resend Broadcasts permission error: restricted key",
                status_code=401, code="restricted_api_key", stage="broadcast",
            )
        self.sent.append(broadcast_id)
        return {"id": broadcast_id}


def _csv(rows):
    return "Email,Name,Email subscription\n" + "\n".join(
        f"{email},{name},{status}" for email, name, status in rows
    ) + "\n"


def test_resend_broadcasts_ensure_segment_creates_requested_name():
    client = ResendBroadcastsClient(
        "re-key-custom", "news@example.com", request_interval_seconds=0,
    )
    calls = []

    def fake_request(method, path, *, params=None, json_body=None, stage="", retry_rate_limit=3):
        calls.append((method, path, json_body))
        if method == "GET" and path == "/segments":
            return {
                "data": [{"id": "seg-general", "name": "General"}],
                "has_more": False,
            }
        if method == "POST" and path == "/segments":
            return {"id": "seg-new"}
        return {}

    client._request = fake_request
    assert client.ensure_segment("Mirror Talk Newsletter Retry 7") == "seg-new"
    assert calls[-1] == (
        "POST", "/segments", {"name": "Mirror Talk Newsletter Retry 7"},
    )


def test_resend_broadcasts_create_broadcast_limits_name_length():
    client = ResendBroadcastsClient(
        "re-key-broadcast", "news@example.com", segment_id="seg-1",
        request_interval_seconds=0,
    )
    captured = {}

    def fake_request(method, path, *, params=None, json_body=None, stage="", retry_rate_limit=3):
        captured.update({"method": method, "path": path, "body": json_body})
        return {"id": "broadcast-1"}

    client._request = fake_request
    long_name = "Mirror Talk retry · campaign 1 · " + ("x" * 120)
    result = client.create_broadcast(
        segment_id="seg-1", subject="Subject", html="<p>Hi</p>", text="Hi",
        name=long_name,
    )
    assert result == {"id": "broadcast-1"}
    assert captured["method"] == "POST"
    assert captured["path"] == "/broadcasts"
    assert len(captured["body"]["name"]) <= 70
    assert captured["body"]["name"].startswith("Mirror Talk retry")


def test_resend_broadcasts_list_recipients_paginates():
    client = ResendBroadcastsClient(
        "re-key-recipients", "news@example.com", request_interval_seconds=0,
    )
    calls = []

    def fake_request(method, path, *, params=None, json_body=None, stage="", retry_rate_limit=3):
        calls.append((method, path, params))
        if (params or {}).get("after") == "cursor-1":
            return {"data": [{"id": "cursor-2", "email": "b@example.com"}], "has_more": False}
        return {"data": [{"id": "cursor-1", "email": "a@example.com"}], "has_more": True}

    client._request = fake_request
    rows = client.list_broadcast_recipients("b-1", "opened", limit=1)
    assert [row["email"] for row in rows] == ["a@example.com", "b@example.com"]
    assert calls[0] == (
        "GET", "/broadcasts/b-1/recipients", {"type": "opened", "limit": 1},
    )
    assert calls[1] == (
        "GET", "/broadcasts/b-1/recipients",
        {"type": "opened", "limit": 1, "after": "cursor-1"},
    )
    with pytest.raises(ResendBroadcastsError):
        client.list_broadcast_recipients("b-1", "invalid")


def test_resend_broadcasts_sync_audience_adds_updates_removes_and_preserves_unsubscribes():
    client = ResendBroadcastsClient(
        "re-key", "news@example.com", segment_id="seg-1",
        request_interval_seconds=0,
    )
    calls = []
    all_contacts = [
        {
            "id": "c1", "email": "existing@example.com", "first_name": "Existing",
            "last_name": "Reader", "unsubscribed": False,
        },
        {
            "id": "c2", "email": "needs-segment@example.com", "first_name": "Needs",
            "last_name": "Segment", "unsubscribed": False,
        },
        {
            "id": "c3", "email": "old-suppressed@example.com", "first_name": "Old",
            "last_name": "Suppressed", "unsubscribed": False,
        },
        {
            "id": "c4", "email": "remote-unsub@example.com", "first_name": "Remote",
            "last_name": "Unsub", "unsubscribed": True,
        },
    ]
    segment_contacts = [
        all_contacts[0], all_contacts[2], all_contacts[3],
    ]

    def fake_request(method, path, *, params=None, json_body=None, stage="", retry_rate_limit=3):
        calls.append((method, path, params, json_body))
        if method == "GET" and path == "/contacts":
            return {
                "data": list(segment_contacts) if (params or {}).get("segment_id") else list(all_contacts),
                "has_more": False,
            }
        if method == "DELETE" and "/segments/seg-1" in path:
            return {"deleted": True}
        if method == "POST" and path == "/contacts":
            return {"id": "new-contact"}
        return {}

    client._request = fake_request
    result = client.sync_audience(
        [
            {"email": "existing@example.com", "name": "Existing Reader"},
            {"email": "needs-segment@example.com", "name": "Needs Segment"},
            {"email": "new@example.com", "name": "New Person"},
            {"email": "remote-unsub@example.com", "name": "Remote Unsub"},
            {"email": "old-suppressed@example.com", "name": "Old Suppressed"},
        ],
        suppressed_emails=["old-suppressed@example.com"],
    )

    assert result["segment_id"] == "seg-1"
    assert result["desired_subscribers"] == 3
    assert result["remote_unsubscribed"] == ["remote-unsub@example.com"]
    assert result["created"] == 1
    assert result["added_to_segment"] == 1
    assert result["removed_from_segment"] == 2
    assert result["unsubscribed_marked"] == 1
    assert any(
        method == "PATCH" and unquote(path).endswith("/old-suppressed@example.com")
        and body == {"unsubscribed": True}
        for method, path, _params, body in calls
    )
    assert any(
        method == "POST" and path == "/contacts"
        and body["email"] == "new@example.com"
        and body["segments"] == [{"id": "seg-1"}]
        for method, path, _params, body in calls
    )
    assert any(
        method == "POST" and unquote(path).endswith("/needs-segment@example.com/segments/seg-1")
        for method, path, _params, _body in calls
    )
    delete_paths = [unquote(path) for method, path, _params, _body in calls if method == "DELETE"]
    assert len(delete_paths) == 2
    assert any("old-suppressed@example.com" in path for path in delete_paths)
    assert any("remote-unsub@example.com" in path for path in delete_paths)


def _service_and_campaign(temp_db, *, broadcast_client, manager=None):
    manager = manager or FakeEmailManager()
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
        broadcast_client_factory=lambda: broadcast_client,
    )
    service.import_wordpress_csv(
        _csv([
            ("alice@example.com", "Alice", "Subscribed"),
            ("bob@example.com", "Bob", "Subscribed"),
        ]),
        actor="tester",
    )
    created = service.create_campaign(
        subject="Broadcast note",
        body_text="Hello {{first_name}},\n\nListen: https://example.com/episode\n\nSee you there.",
        actor="tester",
    )
    campaign_id = created["campaign"]["id"]
    service.approve_campaign(campaign_id, actor="tester")
    return service, manager, campaign_id


def test_send_campaign_uses_resend_broadcast_and_marks_recipients_sent(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_SEND_MODE", "auto")
    broadcast_client = FakeBroadcastsClient()
    service, manager, campaign_id = _service_and_campaign(
        temp_db, broadcast_client=broadcast_client
    )

    result = service.send_campaign(campaign_id, actor="tester", confirm=True)

    assert result["status"] == "sent"
    assert result["provider"] == "resend_broadcast"
    assert result["broadcast_id"] == "broadcast-123"
    assert manager.sent == []
    assert len(broadcast_client.sync_calls) == 1
    assert {row["email"] for row in broadcast_client.sync_calls[0]["subscribers"]} == {
        "alice@example.com", "bob@example.com",
    }
    assert len(broadcast_client.created) == 1
    created = broadcast_client.created[0]
    assert created["segment_id"] == "seg-newsletter"
    assert created["subject"] == "Broadcast note"
    assert "{{{contact.first_name|there}}}" in created["html"]
    assert "{{{contact.first_name|there}}}" in created["text"]
    assert "{{{RESEND_UNSUBSCRIBE_URL}}}" in created["html"]
    assert "{{{RESEND_UNSUBSCRIBE_URL}}}" in created["text"]
    assert "{{first_name}}" not in created["html"]
    assert "{{unsubscribe_url}}" not in created["html"]
    assert broadcast_client.sent == ["broadcast-123"]

    campaign = service.list_campaigns()[0]
    assert campaign["status"] == "sent"
    assert campaign["send_provider"] == "resend_broadcast"
    assert campaign["broadcast_id"] == "broadcast-123"
    assert campaign["sent_count"] == 2
    assert campaign["failed_count"] == 0
    analytics = service.analytics()
    assert analytics["tracking"]["resend_broadcasts_configured"] is True
    assert analytics["campaigns"]["recent"][0]["send_provider"] == "resend_broadcast"


def test_broadcast_sync_suppresses_remote_unsubscribed_before_materializing(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_SEND_MODE", "broadcasts")
    broadcast_client = FakeBroadcastsClient(remote_unsubscribed=["bob@example.com"])
    service, manager, campaign_id = _service_and_campaign(
        temp_db, broadcast_client=broadcast_client
    )

    result = service.send_campaign(campaign_id, actor="tester", confirm=True)

    assert result["status"] == "sent"
    assert result["counts"]["total"] == 1
    assert result["counts"]["sent"] == 1
    assert manager.sent == []
    assert service.summary()["active_by_source"] == {"wordpress-import": 1}
    summary = service.summary()
    assert summary["suppression_reasons"]["resend_unsubscribed"] == 1
    subscribers = {row["email"]: row for row in service.list_subscribers()}
    assert subscribers["bob@example.com"]["status"] == "unsubscribed"


def test_broadcast_permission_error_falls_back_to_transactional_in_auto_mode(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_SEND_MODE", "auto")
    broadcast_client = FakeBroadcastsClient(permission_error=True)
    service, manager, campaign_id = _service_and_campaign(
        temp_db, broadcast_client=broadcast_client
    )

    result = service.send_campaign(campaign_id, actor="tester", confirm=True)

    assert result["status"] == "sent"
    assert len(manager.sent) == 2
    assert broadcast_client.created == []
    campaign = service.list_campaigns()[0]
    assert campaign["status"] == "sent"
    assert campaign["send_provider"] != "resend_broadcast"


def test_broadcast_permission_error_is_explicit_in_broadcasts_mode(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_SEND_MODE", "broadcasts")
    broadcast_client = FakeBroadcastsClient(permission_error=True)
    service, manager, campaign_id = _service_and_campaign(
        temp_db, broadcast_client=broadcast_client
    )

    with pytest.raises(NewsletterError, match="Permissions|permission|access"):
        service.send_campaign(campaign_id, actor="tester", confirm=True)
    assert manager.sent == []
    assert broadcast_client.created == []


def test_broadcast_resumes_existing_draft_without_creating_duplicate(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_SEND_MODE", "broadcasts")
    broadcast_client = FakeBroadcastsClient(draft_status="draft")
    service, manager, campaign_id = _service_and_campaign(
        temp_db, broadcast_client=broadcast_client
    )
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE newsletter_campaigns SET status='sending', broadcast_id='broadcast-existing', send_provider='resend_broadcast' WHERE id=?",
            (campaign_id,),
        )
        conn.execute(
            """INSERT INTO newsletter_campaign_recipients
               (campaign_id, subscriber_id, email, normalized_email, name, status)
               SELECT ?, id, email, normalized_email, name, 'pending' FROM newsletter_subscribers""",
            (campaign_id,),
        )
        conn.commit()

    result = service.send_campaign(campaign_id, actor="tester", confirm=True)

    assert result["status"] == "sent"
    assert broadcast_client.get_calls == ["broadcast-existing"]
    assert broadcast_client.sent == ["broadcast-existing"]
    assert broadcast_client.created == []
    assert manager.sent == []


def test_broadcast_webhooks_record_open_click_and_contact_unsubscribe(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_SEND_MODE", "broadcasts")
    broadcast_client = FakeBroadcastsClient()
    manager = FakeEmailManager()
    web = GuestWebService(temp_db.db_path)
    web.newsletter = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
        broadcast_client_factory=lambda: broadcast_client,
    )
    web.newsletter.import_wordpress_csv(
        _csv([("alice@example.com", "Alice", "Subscribed")]), actor="tester"
    )
    campaign_id = web.newsletter.create_campaign(
        subject="Broadcast webhook", body_text="Hello {{first_name}}", actor="tester"
    )["campaign"]["id"]
    web.newsletter.approve_campaign(campaign_id, actor="tester")
    sent = web.newsletter.send_campaign(campaign_id, actor="tester", confirm=True)
    broadcast_id = sent["broadcast_id"]

    open_event = web.record_resend_webhook(
        {
            "type": "email.opened",
            "created_at": "2026-12-22T15:00:00Z",
            "data": {
                "broadcast_id": broadcast_id,
                "email_id": "email-open-1",
                "to": ["alice@example.com"],
            },
        },
        provider_event_id="evt-open-1",
    )
    click_event = web.record_resend_webhook(
        {
            "type": "email.clicked",
            "created_at": "2026-12-22T15:01:00Z",
            "data": {
                "broadcast_id": broadcast_id,
                "email_id": "email-open-1",
                "to": ["alice@example.com"],
                "click": {"link": "https://example.com/episode"},
            },
        },
        provider_event_id="evt-click-1",
    )
    duplicate_open = web.record_resend_webhook(
        {
            "type": "email.opened",
            "created_at": "2026-12-22T15:00:00Z",
            "data": {
                "broadcast_id": broadcast_id,
                "email_id": "email-open-1",
                "to": ["alice@example.com"],
            },
        },
        provider_event_id="evt-open-1",
    )
    unsubscribe = web.record_resend_webhook(
        {
            "type": "contact.updated",
            "created_at": "2026-12-22T15:02:00Z",
            "data": {"email": "alice@example.com", "unsubscribed": True},
        },
        provider_event_id="evt-contact-1",
    )
    duplicate_unsubscribe = web.record_resend_webhook(
        {
            "type": "contact.updated",
            "created_at": "2026-12-22T15:02:00Z",
            "data": {"email": "alice@example.com", "unsubscribed": True},
        },
        provider_event_id="evt-contact-1",
    )

    assert open_event["recorded"] is True and open_event["matched"] is True
    assert click_event["recorded"] is True and click_event["matched"] is True
    assert duplicate_open["duplicate"] is True
    assert unsubscribe["duplicate"] is False and unsubscribe["suppressed"] is True
    assert duplicate_unsubscribe["duplicate"] is True
    analytics = web.newsletter.analytics()
    engagement = analytics["campaigns"]["engagement"]
    assert engagement["unique_opens"] == 1
    assert engagement["unique_clicks"] == 1
    assert analytics["audience"]["active_subscribers"] == 0
    assert analytics["audience"]["suppression_reasons"]["resend_unsubscribed"] == 1


def test_broadcast_delivery_webhook_feeds_delivery_and_bounce_analytics(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_SEND_MODE", "broadcasts")
    broadcast_client = FakeBroadcastsClient()
    manager = FakeEmailManager()
    web = GuestWebService(temp_db.db_path)
    web.newsletter = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: manager,
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
        broadcast_client_factory=lambda: broadcast_client,
    )
    web.newsletter.import_wordpress_csv(
        _csv([("alice@example.com", "Alice", "Subscribed")]), actor="tester"
    )
    campaign_id = web.newsletter.create_campaign(
        subject="Delivery analytics", body_text="Hello {{first_name}}", actor="tester"
    )["campaign"]["id"]
    web.newsletter.approve_campaign(campaign_id, actor="tester")
    sent = web.newsletter.send_campaign(campaign_id, actor="tester", confirm=True)
    broadcast_id = sent["broadcast_id"]

    delivered = web.record_resend_webhook(
        {
            "type": "email.delivered",
            "created_at": "2026-12-23T10:00:00Z",
            "data": {
                "broadcast_id": broadcast_id,
                "email_id": "email-delivery-1",
                "to": ["alice@example.com"],
            },
        },
        provider_event_id="evt-delivery-1",
    )
    duplicate = web.record_resend_webhook(
        {
            "type": "email.delivered",
            "created_at": "2026-12-23T10:00:00Z",
            "data": {
                "broadcast_id": broadcast_id,
                "email_id": "email-delivery-1",
                "to": ["alice@example.com"],
            },
        },
        provider_event_id="evt-delivery-1",
    )
    bounced = web.record_resend_webhook(
        {
            "type": "email.bounced",
            "created_at": "2026-12-23T10:01:00Z",
            "data": {
                "broadcast_id": broadcast_id,
                "email_id": "email-delivery-1",
                "to": ["alice@example.com"],
                "bounce": {"message": "Mailbox full", "type": "permanent"},
            },
        },
        provider_event_id="evt-delivery-bounce-1",
    )

    assert delivered["newsletter_events_recorded"] == 1
    assert duplicate["duplicate"] is True
    assert bounced["newsletter_events_recorded"] == 1
    analytics = web.newsletter.analytics()
    engagement = analytics["campaigns"]["engagement"]
    assert engagement["delivered"] == 1
    assert engagement["bounces"] == 1
    assert engagement["inbox_delivery_rate_pct"] == 100.0
    assert engagement["bounce_rate_pct"] == 100.0
    assert engagement["complaint_rate_pct"] == 0.0
    recent = analytics["campaigns"]["recent"][0]
    assert recent["delivered"] == 1
    assert recent["inbox_delivery_rate_pct"] == 100.0
    assert recent["bounce_rate_pct"] == 100.0
    assert recent["complaint_rate_pct"] == 0.0


def _failed_retry_campaign(temp_db, broadcast_client, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_SEND_MODE", "broadcasts")
    service = NewsletterService(
        temp_db.db_path,
        email_manager_factory=lambda: FakeEmailManager(),
        public_url=lambda: "https://podcast.example",
        send_delay_seconds=0,
        broadcast_client_factory=lambda: broadcast_client,
    )
    service.import_wordpress_csv(
        _csv([
            ("alice@example.com", "Alice", "Subscribed"),
            ("bob@example.com", "Bob", "Subscribed"),
            ("carol@example.com", "Carol", "Subscribed"),
        ]),
        actor="tester",
    )
    campaign_id = service.create_campaign(
        subject="Retry note",
        body_text="Hello {{first_name}},\n\nSee you there.",
        actor="tester",
    )["campaign"]["id"]
    service.approve_campaign(campaign_id, actor="tester")
    with temp_db._connect() as conn:
        service._materialize_recipients(conn, campaign_id)
        conn.execute(
            """UPDATE newsletter_campaign_recipients
               SET status = 'sent', provider_message_id = 'transactional-1'
               WHERE campaign_id = ? AND normalized_email = 'alice@example.com'""",
            (campaign_id,),
        )
        conn.execute(
            """UPDATE newsletter_campaign_recipients
               SET status = 'failed', error = 'You have reached your daily email sending quota.'
               WHERE campaign_id = ? AND normalized_email IN ('bob@example.com', 'carol@example.com')""",
            (campaign_id,),
        )
        conn.execute(
            """UPDATE newsletter_campaigns
               SET status = 'completed_with_failures', total_recipients = 3,
                   sent_count = 1, failed_count = 2, skipped_count = 0,
                   last_error = 'One or more newsletter emails failed; review before retrying.'
               WHERE id = ?""",
            (campaign_id,),
        )
        conn.commit()
    return service, campaign_id


def test_retry_failed_campaign_uses_retry_segment_with_only_failed_recipients(temp_db, monkeypatch):
    broadcast_client = FakeBroadcastsClient()
    service, campaign_id = _failed_retry_campaign(temp_db, broadcast_client, monkeypatch)

    with pytest.raises(NewsletterError, match="Confirm"):
        service.retry_failed_campaign(campaign_id, actor="tester", confirm=False)
    assert broadcast_client.sent == []

    result = service.retry_failed_campaign(campaign_id, actor="tester", confirm=True)

    assert result["status"] == "sent"
    assert result["broadcast_id"] == "broadcast-123"
    assert result["retry"] is True
    assert len(broadcast_client.sync_calls) == 2
    primary_sync, retry_sync = broadcast_client.sync_calls
    assert primary_sync["segment_name"] == "Mirror Talk Newsletter"
    assert {row["email"] for row in primary_sync["subscribers"]} == {
        "alice@example.com", "bob@example.com", "carol@example.com",
    }
    assert retry_sync["segment_name"] == f"Mirror Talk Newsletter Retry {campaign_id}"
    assert {row["email"] for row in retry_sync["subscribers"]} == {
        "bob@example.com", "carol@example.com",
    }
    assert broadcast_client.created[0]["segment_id"] == (
        f"seg-mirror-talk-newsletter-retry-{campaign_id}"
    )
    assert broadcast_client.created[0]["subject"] == "Retry note"
    assert broadcast_client.sent == ["broadcast-123"]
    with temp_db._connect() as conn:
        recipients = {
            row[0]: (row[1], row[2])
            for row in conn.execute(
                """SELECT normalized_email, status, provider_message_id
                   FROM newsletter_campaign_recipients WHERE campaign_id = ?""",
                (campaign_id,),
            )
        }
    assert recipients["alice@example.com"] == ("sent", "transactional-1")
    assert recipients["bob@example.com"] == ("sent", "broadcast:broadcast-123")
    assert recipients["carol@example.com"] == ("sent", "broadcast:broadcast-123")
    campaign = service.list_campaigns()[0]
    assert campaign["status"] == "sent"
    assert campaign["sent_count"] == 3
    assert campaign["failed_count"] == 0
    assert campaign["broadcast_id"] == "broadcast-123"
    assert campaign["send_provider"] == "resend_broadcast"


def test_retry_failed_campaign_skips_recipients_who_unsubscribed_since_send(temp_db, monkeypatch):
    broadcast_client = FakeBroadcastsClient()
    service, campaign_id = _failed_retry_campaign(temp_db, broadcast_client, monkeypatch)
    service.suppress_email("bob@example.com", reason="manual_do_not_send", actor="tester")

    result = service.retry_failed_campaign(campaign_id, actor="tester", confirm=True)

    assert result["status"] == "sent"
    assert len(broadcast_client.sync_calls) == 2
    retry_sync = broadcast_client.sync_calls[1]
    assert [row["email"] for row in retry_sync["subscribers"]] == ["carol@example.com"]
    with temp_db._connect() as conn:
        recipients = {
            row[0]: row[1]
            for row in conn.execute(
                """SELECT normalized_email, status
                   FROM newsletter_campaign_recipients WHERE campaign_id = ?""",
                (campaign_id,),
            )
        }
    assert recipients["alice@example.com"] == "sent"
    assert recipients["bob@example.com"] == "skipped_suppressed"
    assert recipients["carol@example.com"] == "sent"
    campaign = service.list_campaigns()[0]
    assert campaign["status"] == "sent"
    assert campaign["sent_count"] == 2
    assert campaign["failed_count"] == 0
    assert campaign["skipped_count"] == 1


def test_retry_failed_campaign_resumes_existing_retry_draft(temp_db, monkeypatch):
    broadcast_client = FakeBroadcastsClient(draft_status="draft")
    service, campaign_id = _failed_retry_campaign(temp_db, broadcast_client, monkeypatch)
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE newsletter_campaigns SET broadcast_id = 'broadcast-existing' WHERE id = ?",
            (campaign_id,),
        )
        conn.commit()

    result = service.retry_failed_campaign(campaign_id, actor="tester", confirm=True)

    assert result["status"] == "sent"
    assert broadcast_client.get_calls == ["broadcast-existing"]
    assert broadcast_client.sent == ["broadcast-existing"]
    assert broadcast_client.created == []
    assert broadcast_client.sync_calls == []
    campaign = service.list_campaigns()[0]
    assert campaign["status"] == "sent"
    assert campaign["broadcast_id"] == "broadcast-existing"
    assert campaign["failed_count"] == 0


def test_retry_failed_campaign_requires_failed_recipients(temp_db, monkeypatch):
    broadcast_client = FakeBroadcastsClient()
    service, campaign_id = _failed_retry_campaign(temp_db, broadcast_client, monkeypatch)
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE newsletter_campaigns SET status = 'sent' WHERE id = ?",
            (campaign_id,),
        )
        conn.commit()

    with pytest.raises(NewsletterError, match="failed recipients"):
        service.retry_failed_campaign(campaign_id, actor="tester", confirm=True)
