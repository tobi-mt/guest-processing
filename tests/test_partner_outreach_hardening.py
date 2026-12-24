"""Bounce suppression, duplicate-recipient guard, follow-ups, opt-out headers, and reply detection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from guest_database_manager.partner_intelligence import PartnerIntelligenceError
from guest_database_manager.web_interface import GuestWebService


class _FakeAI:
    def generate_partner_strategy(self, context):
        return {
            "score": 88,
            "confidence": "high",
            "rationale": "Strong source-backed alignment.",
            "risks": [],
            "angles": [],
            "emails": [
                {
                    "angle_title": f"Angle {index}",
                    "angle_rationale": "Verified alignment.",
                    "subject": f"A thoughtful conversation with Hope Press {index}",
                    "body": (
                        f"Hello Ava,\n\nA grounded and professional note about Hope Press and Mirror Talk {index}.\n\n"
                        "Would you be open to a short exploratory conversation?\n\n"
                        "Warm regards,\nTobi\nMirror Talk: Soulful Conversations"
                    ),
                }
                for index in range(1, 4)
            ],
        }


def _ready_prospect(service: GuestWebService, *, org: str = "Hope Press", email: str = "ava.stone@hope.example"):
    prospect = service.create_partner_prospect(
        {
            "organisation_name": org,
            "website": f"https://{org.split()[0].lower()}.example",
            "contact_name": "Ava Stone",
            "contact_email": email,
            "partner_type": "author_publisher",
            "research_summary": "A values-aligned publisher with a current resilience, healing and faith programme.",
        },
        actor="tester",
    )
    service.add_partner_evidence(
        prospect["id"],
        {
            "source_url": f"https://{org.split()[0].lower()}.example/news",
            "source_title": "Launch",
            "fact_text": f"{org} announced a new resilience, purpose and healing book launch.",
        },
        actor="tester",
    )
    service.add_partner_evidence(
        prospect["id"],
        {
            "source_url": f"https://publisher-{org.split()[0].lower()}.example/coverage",
            "source_title": "Coverage",
            "fact_text": "Independent coverage confirms a current faith community and personal growth programme.",
        },
        actor="tester",
    )
    service.add_partner_contact_research(
        prospect["id"],
        {
            "contact_name": "Ava Stone",
            "source_url": f"https://{org.split()[0].lower()}.example/team",
            "source_title": "Team",
            "fact_text": "Ava Stone leads partnerships at the organisation.",
        },
        actor="tester",
    )
    return prospect


def _service_with_sent_prospect(
    tmp_path: Path,
    monkeypatch,
    *,
    name: str = "hardening.db",
    org: str = "Hope Press",
    email: str = "ava.stone@hope.example",
    sent_days_ago: int = 0,
    send: bool = True,
    queue: bool = True,
):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.example")
    monkeypatch.delenv("MIRROR_TALK_PARTNER_FOLLOWUP_AFTER_DAYS", raising=False)
    service = GuestWebService(tmp_path / name)
    service.partner_intelligence.ai_factory = lambda: _FakeAI()
    prospect = _ready_prospect(service, org=org, email=email)
    service.partner_intelligence.analyze_fit(prospect["id"], actor="tester")
    drafted = service.partner_intelligence.draft_pitch(
        prospect["id"], actor="tester", preferences={"template_id": "editorial_conversation", "tone": "warm"}
    )
    draft_id = next(draft["id"] for draft in drafted["drafts"] if draft["status"] == "draft")
    service.partner_intelligence.review_draft(draft_id, "approved", actor="editor")
    if not queue:
        return service, int(prospect["id"]), int(draft_id), 0, ""
    queued = service.partner_intelligence.queue_approved_draft(draft_id, actor="editor")
    outbox_id = int(queued["outreach"]["outbox"]["id"])
    if send:
        provider_id = f"provider-{prospect['id']}-{outbox_id}"
        service.database.mark_email_outbox_sent(outbox_id, provider_message_id=provider_id)
        if sent_days_ago:
            sent_at = (datetime.now(timezone.utc) - timedelta(days=sent_days_ago)).strftime("%Y-%m-%d %H:%M:%S")
            with service.database._connect() as conn:
                conn.execute(
                    "UPDATE email_outbox SET sent_at = ?, updated_at = ? WHERE id = ?",
                    (sent_at, sent_at, outbox_id),
                )
                conn.commit()
    else:
        provider_id = ""
    return service, int(prospect["id"]), int(draft_id), outbox_id, provider_id


def test_bounce_suppresses_partner_contact_and_records_outcome(tmp_path: Path, monkeypatch):
    service, prospect_id, draft_id, outbox_id, provider_id = _service_with_sent_prospect(tmp_path, monkeypatch)

    result = service.partner_intelligence.handle_delivery_failure(
        provider_message_id=provider_id,
        event_type="email.bounced",
        recipient="Ava Stone <ava.stone@hope.example>",
        detail="550 mailbox unavailable",
        actor="resend-webhook",
    )
    assert result["partner_matched"] is True
    assert result["partner_outcome"] == "bounced"
    assert result["partner_suppressed"] is True
    prospect = service.partner_intelligence.get_prospect(prospect_id)
    assert prospect["status"] == "suppressed"
    assert prospect["outreach"]["latest_outcome"]["outcome"] == "bounced"
    assert prospect["outreach"]["follow_up"]["due"] is False

    with service.database._connect() as conn:
        suppression = conn.execute(
            "SELECT reason FROM partner_suppressions WHERE normalized_contact = ?",
            ("ava.stone@hope.example",),
        ).fetchone()
        outcome_count = conn.execute(
            "SELECT COUNT(*) FROM partner_outreach_outcomes WHERE prospect_id = ? AND outcome = 'bounced'",
            (prospect_id,),
        ).fetchone()[0]
    assert suppression is not None and suppression[0] == "resend_bounced"
    assert outcome_count == 1

    duplicate = service.partner_intelligence.handle_delivery_failure(
        provider_message_id=provider_id,
        event_type="email.bounced",
        recipient="ava.stone@hope.example",
        detail="550 mailbox unavailable",
    )
    assert duplicate["partner_duplicate"] is True

    # A different recipient on the same message must not suppress the partner contact.
    other = service.partner_intelligence.handle_delivery_failure(
        provider_message_id=provider_id,
        event_type="email.complained",
        recipient="someone.else@example.org",
    )
    assert other["partner_matched"] is False

    with service.database._connect() as conn:
        conn.execute("UPDATE email_outbox SET delivery_status = 'bounced' WHERE id = ?", (outbox_id,))
        conn.commit()
    overview = service.partner_intelligence.outreach_overview()
    row = next(item for item in overview["emails"] if item["outbox_id"] == outbox_id)
    assert row["delivery_status"] == "bounced"
    assert row["needs_attention"] is True
    assert overview["delivery_issues"] >= 1


def test_second_prospect_with_same_recipient_is_blocked_until_outreach_closes(tmp_path: Path, monkeypatch):
    service, first_id, first_draft, first_outbox, _ = _service_with_sent_prospect(tmp_path, monkeypatch)
    second = _ready_prospect(service, org="Hope Media", email="ava.stone@hope.example")
    service.partner_intelligence.analyze_fit(second["id"], actor="tester")
    drafted = service.partner_intelligence.draft_pitch(
        second["id"], actor="tester", preferences={"template_id": "editorial_conversation", "tone": "warm"}
    )
    second_draft = next(draft["id"] for draft in drafted["drafts"] if draft["status"] == "draft")

    conflicts = service.partner_intelligence.get_prospect(second["id"])["recipient_conflicts"]
    assert [item["prospect_id"] for item in conflicts] == [first_id]
    assert conflicts[0]["has_active_outreach"] is True

    service.partner_intelligence.review_draft(second_draft, "approved", actor="editor")
    with pytest.raises(PartnerIntelligenceError, match="already has active outreach from Hope Press"):
        service.partner_intelligence.queue_approved_draft(second_draft, actor="editor")

    service.partner_intelligence.record_outcome(
        first_id, {"outcome": "declined", "pitch_draft_id": first_draft, "notes": "Not now."}, actor="editor"
    )
    queued = service.partner_intelligence.queue_approved_draft(second_draft, actor="editor")
    assert queued["outreach"]["outbox"]["status"] == "pending"


def test_rendered_preview_matches_layout_without_tracking_or_pixel(tmp_path: Path, monkeypatch):
    service, _, draft_id, _, _ = _service_with_sent_prospect(tmp_path, monkeypatch, queue=False)
    preview = service.partner_intelligence.preview_outreach_html(draft_id)
    html = preview["html"]
    assert preview["draft_id"] == draft_id
    assert preview["outbox_id"] == 0
    assert "padding:16px 10px 20px" in html
    assert 'name="color-scheme" content="light dark"' in html
    assert 'href="https://go.mirrortalkpodcast.example"' in html
    assert ">Mirror Talk</a>" in html
    assert "/api/partner-outreach/track/" not in html
    assert "/api/partner-outreach/track/open" not in html
    assert "track/click" not in html
    assert "<img" not in html
    assert "Hello Ava," in preview["body"]

    with pytest.raises(PartnerIntelligenceError, match="Pitch draft not found"):
        service.partner_intelligence.preview_outreach_html(99999)

    queued = service.partner_intelligence.queue_approved_draft(draft_id, actor="editor")
    outbox_id = int(queued["outreach"]["outbox"]["id"])
    body = next(draft["body"] for draft in queued["drafts"] if draft["id"] == draft_id)
    sent_html = service.partner_intelligence.outreach_html(outbox_id, body)
    assert "/api/partner-outreach/track/open" in sent_html
    assert "/api/partner-outreach/track/click" in sent_html
    assert "padding:16px 10px 20px" in sent_html
    # Preview stays inert after queueing.
    assert "/api/partner-outreach/track/" not in service.partner_intelligence.preview_outreach_html(draft_id)["html"]


def test_follow_up_is_drafted_only_after_threshold_and_sent(tmp_path: Path, monkeypatch):
    service, prospect_id, draft_id, outbox_id, _ = _service_with_sent_prospect(
        tmp_path, monkeypatch, sent_days_ago=8
    )
    engine = service.partner_intelligence
    prospect = engine.get_prospect(prospect_id)
    follow_up = prospect["outreach"]["follow_up"]
    assert follow_up["due"] is True
    assert follow_up["eligible"] is True
    assert follow_up["awaiting_approval"] is False
    assert follow_up["original_draft_id"] == draft_id
    assert follow_up["days_since_sent"] >= 8
    assert service._partner_stage(prospect) == "follow_up"

    listing = service.list_partner_prospects(stage="follow_up")
    assert [item["id"] for item in listing["prospects"]] == [prospect_id]
    assert listing["recommendation_summary"]["stages"]["follow_up"] == 1
    assert service.list_partner_prospects(stage="outreach")["prospects"] == []

    drafted = engine.draft_follow_up(draft_id, actor="editor")
    follow_draft = next(d for d in drafted["drafts"] if d.get("follow_up_of_draft_id") == draft_id)
    assert follow_draft["status"] == "draft"
    assert follow_draft["selected_at"]
    assert follow_draft["subject"].startswith("Re: ")
    assert "Hi Ava," in follow_draft["body"]
    assert "Warm regards,\nTobi\nMirror Talk: Soulful Conversations" in follow_draft["body"]
    assert "outline" not in follow_draft["body"].casefold()
    assert "http" not in follow_draft["body"]
    state = drafted["outreach"]["follow_up"]
    assert state["awaiting_approval"] is True
    assert state["due"] is True
    assert state["draft_id"] == follow_draft["id"]
    assert service._partner_stage(drafted) == "follow_up"

    # Calling again is idempotent while the follow-up waits for review.
    again = engine.draft_follow_up(draft_id, actor="editor")
    assert len([d for d in again["drafts"] if d.get("follow_up_of_draft_id") == draft_id]) == 1

    engine.review_draft(follow_draft["id"], "approved", actor="editor")
    queued = engine.queue_approved_draft(follow_draft["id"], actor="editor")
    assert queued["outreach"]["follow_up"]["due"] is False
    assert service._partner_stage(queued) == "outreach"
    engine.database.mark_email_outbox_sent(int(queued["outreach"]["outbox"]["id"]), provider_message_id="provider-follow")
    after_send = engine.get_prospect(prospect_id)
    assert after_send["outreach"]["follow_up"]["due"] is False
    assert after_send["outreach"]["follow_up"]["has_follow_up"] is True


def test_follow_up_respects_threshold_and_terminal_outcomes(tmp_path: Path, monkeypatch):
    service, prospect_id, draft_id, _, _ = _service_with_sent_prospect(
        tmp_path, monkeypatch, name="young.db", sent_days_ago=1
    )
    engine = service.partner_intelligence
    assert engine.get_prospect(prospect_id)["outreach"]["follow_up"]["due"] is False
    with pytest.raises(PartnerIntelligenceError, match="after 6 days"):
        engine.draft_follow_up(draft_id, actor="editor")
    forced = engine.draft_follow_up(draft_id, actor="editor", force=True)
    assert any(d.get("follow_up_of_draft_id") == draft_id for d in forced["drafts"])

    other, other_id, other_draft, _, _ = _service_with_sent_prospect(
        tmp_path, monkeypatch, name="replied.db", org="Other Press", email="ava@other.example", sent_days_ago=9
    )
    other.partner_intelligence.record_outcome(
        other_id, {"outcome": "replied", "pitch_draft_id": other_draft}, actor="editor"
    )
    assert other.partner_intelligence.get_prospect(other_id)["outreach"]["follow_up"]["due"] is False
    with pytest.raises(PartnerIntelligenceError, match="final outcome"):
        other.partner_intelligence.draft_follow_up(other_draft, actor="editor")


def test_opt_out_headers_and_signed_one_click_opt_out(tmp_path: Path, monkeypatch):
    service, prospect_id, draft_id, outbox_id, _ = _service_with_sent_prospect(tmp_path, monkeypatch)
    engine = service.partner_intelligence
    headers = engine.outreach_headers(outbox_id)
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert headers["List-Unsubscribe"].startswith("<https://go.mirrortalkpodcast.example/api/partner-outreach/opt-out?")
    assert headers["List-Unsubscribe"].endswith(">")
    parsed = urlparse(headers["List-Unsubscribe"].strip("<>"))
    query = parse_qs(parsed.query)
    assert int(query["d"][0]) == draft_id
    assert int(query["o"][0]) == outbox_id
    assert engine.verify_tracking_signature("optout", draft_id, outbox_id, query["s"][0]) is True
    assert engine.verify_tracking_signature("optout", draft_id, outbox_id, "bad") is False

    with pytest.raises(PartnerIntelligenceError, match="Invalid opt-out link"):
        service.record_partner_opt_out(draft_id, outbox_id, "bad-signature")

    result = service.record_partner_opt_out(draft_id, outbox_id, query["s"][0])
    assert result == {"recorded": True, "already_opted_out": False}
    prospect = engine.get_prospect(prospect_id)
    assert prospect["status"] == "suppressed"
    assert prospect["outreach"]["latest_outcome"]["outcome"] == "opted_out"
    with service.database._connect() as conn:
        suppression = conn.execute(
            "SELECT reason FROM partner_suppressions WHERE normalized_contact = ?",
            ("ava.stone@hope.example",),
        ).fetchone()
    assert suppression is not None and suppression[0] == "one_click_opt_out"
    second = service.record_partner_opt_out(draft_id, outbox_id, query["s"][0])
    assert second == {"recorded": False, "already_opted_out": True}


def test_outbox_send_includes_list_unsubscribe_headers(tmp_path: Path, monkeypatch):
    service, _, draft_id, outbox_id, _ = _service_with_sent_prospect(tmp_path, monkeypatch, send=False)
    captured = {}

    class FakeEmailManager:
        last_error = ""
        last_provider_message_id = "provider-headers"
        resend_api_key = ""

        def is_configured(self):
            return True

        def send_email(self, to_email, subject, body, **kwargs):
            captured.update({"to": to_email, "subject": subject, "body": body, **kwargs})
            return True

    monkeypatch.setattr(service, "_build_email_manager", lambda: FakeEmailManager())
    result = service.process_pending_email_outbox(
        outbox_id=outbox_id, worker_id="qa-worker", record_idle=False
    )
    assert result["sent"] == 1
    headers = captured["extra_headers"]
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert f"/api/partner-outreach/opt-out?d={draft_id}&o={outbox_id}" in headers["List-Unsubscribe"]
    assert "html_body" in captured


def test_inbound_reply_marks_prospect_responded_and_ignores_auto_replies(tmp_path: Path, monkeypatch):
    service, prospect_id, draft_id, _, _ = _service_with_sent_prospect(
        tmp_path, monkeypatch, sent_days_ago=8
    )
    engine = service.partner_intelligence
    auto = engine.process_inbound_message(
        {
            "from": "Ava Stone <ava.stone@hope.example>",
            "subject": "Automatic reply: Re: A thoughtful conversation",
            "message_id": "<auto-1@hope.example>",
            "headers": {"Auto-Submitted": "auto-replied"},
        },
        actor="inbound-webhook",
    )
    assert auto["matched"] is True
    assert auto["kind"] == "auto_reply"
    assert auto["outcome"] is None
    prospect = engine.get_prospect(prospect_id)
    assert prospect["status"] == "approved"
    assert prospect["outreach"]["latest_outcome"]["outcome"] == "handed_off"
    assert prospect["outreach"]["follow_up"]["due"] is True

    unknown = engine.process_inbound_message(
        {"from": "stranger@example.org", "subject": "Hello", "message_id": "<unknown-1>"}
    )
    assert unknown["matched"] is False

    reply = engine.process_inbound_message(
        {
            "from": "Ava Stone <ava.stone@hope.example>",
            "subject": "Re: A thoughtful conversation",
            "message_id": "<reply-1@hope.example>",
            "received_at": "2026-12-24T10:00:00Z",
            "text": "Happy to chat next week.",
        },
        actor="inbound-webhook",
    )
    assert reply["matched"] is True
    assert reply["kind"] == "reply"
    assert reply["outcome"] == "replied"
    refreshed = engine.get_prospect(prospect_id)
    assert refreshed["status"] == "responded"
    assert refreshed["outreach"]["latest_outcome"]["outcome"] == "replied"
    assert refreshed["outreach"]["follow_up"]["due"] is False

    duplicate = engine.process_inbound_message(
        {
            "from": "Ava Stone <ava.stone@hope.example>",
            "subject": "Re: A thoughtful conversation",
            "message_id": "<reply-1@hope.example>",
        },
        actor="inbound-webhook",
    )
    assert duplicate["duplicate"] is True
    with service.database._connect() as conn:
        replied_count = conn.execute(
            "SELECT COUNT(*) FROM partner_outreach_outcomes WHERE prospect_id = ? AND outcome = 'replied'",
            (prospect_id,),
        ).fetchone()[0]
        inbound = conn.execute(
            "SELECT kind FROM partner_inbound_messages WHERE prospect_id = ? ORDER BY id",
            (prospect_id,),
        ).fetchall()
    assert replied_count == 1
    assert [row[0] for row in inbound] == ["auto_reply", "reply"]


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _set_resend_inbound_env(monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_PARTNER_INBOUND_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_PARTNER_REPLY_TO", "Tobi at Mirror Talk <replies@inbound.example>")
    monkeypatch.setenv("MIRROR_TALK_PARTNER_REPLY_RECEIVING_ADDRESS", "replies@inbound.example")
    monkeypatch.setenv("MIRROR_TALK_PARTNER_REPLY_INBOX_ID", "inbox-1")
    monkeypatch.setenv("MIRROR_TALK_PARTNER_REPLY_FORWARD_TO", "owner@mirrortalk.example")
    monkeypatch.setenv("MIRROR_TALK_PARTNER_INBOUND_API_KEY", "full-access-key")
    monkeypatch.setenv("MIRROR_TALK_RESEND_API_KEY", "sending-key")
    monkeypatch.setenv("MIRROR_TALK_FROM_EMAIL", "hello@mirrortalkpodcast.com")
    monkeypatch.setenv("MIRROR_TALK_FROM_NAME", "Mirror Talk")


def test_resend_inbound_event_marks_replied_and_forwards_copy_to_inbox(tmp_path: Path, monkeypatch):
    service, prospect_id, draft_id, outbox_id, _ = _service_with_sent_prospect(
        tmp_path, monkeypatch, sent_days_ago=8
    )
    _set_resend_inbound_env(monkeypatch)
    engine = service.partner_intelligence
    headers = engine.outreach_headers(outbox_id)
    assert headers["Reply-To"] == "Tobi at Mirror Talk <replies@inbound.example>"
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"

    monkeypatch.setattr(
        engine,
        "_resend_received_email",
        lambda email_id: {
            "id": email_id,
            "from": "Ava Stone <ava.stone@hope.example>",
            "subject": "Re: A thoughtful conversation",
            "message_id": "<resend-reply-1@hope.example>",
            "text": "Happy to chat next week.\nThanks!",
            "headers": {"auto-submitted": "no", "from": "Ava Stone <ava.stone@hope.example>"},
        },
    )
    forwarded_calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        forwarded_calls.append({"url": url, "headers": headers, "json": json})
        return _FakeResponse(200, {"id": "forwarded-1"})

    monkeypatch.setattr("requests.post", fake_post)
    event = {
        "type": "inbox.email.received",
        "created_at": "2026-12-24T13:40:00.000Z",
        "data": {
            "source": "system", "inbox_id": "inbox-1", "thread_id": "thread-1", "email_id": "email-1",
            "email": {
                "id": "email-1", "direction": "inbound",
                "from": "Ava Stone <ava.stone@hope.example>",
                "subject": "Re: A thoughtful conversation",
                "message_id": "<resend-reply-1@hope.example>",
                "received_at": "2026-12-24T13:39:58.000Z",
            },
        },
    }
    result = service.record_resend_webhook(event, provider_event_id="svix-inbound-1")
    assert result["event_type"] == "inbox.email.received"
    assert result["matched"] is True
    assert result["kind"] == "reply"
    assert result["outcome"] == "replied"
    assert result["forwarded"] is True
    assert len(forwarded_calls) == 1
    forward = forwarded_calls[0]
    assert forward["url"] == "https://api.resend.com/emails"
    assert forward["headers"]["Authorization"] == "Bearer sending-key"
    assert forward["headers"]["Idempotency-Key"].startswith("partner-reply-forward-")
    assert forward["json"]["to"] == ["owner@mirrortalk.example"]
    assert forward["json"]["reply_to"] == ["ava.stone@hope.example"]
    assert forward["json"]["from"] == "Mirror Talk <hello@mirrortalkpodcast.com>"
    assert forward["json"]["subject"] == "Fwd: Re: A thoughtful conversation"
    assert "Hit Reply to answer ava.stone@hope.example directly" in forward["json"]["text"]
    assert "Happy to chat next week." in forward["json"]["text"]

    prospect = engine.get_prospect(prospect_id)
    assert prospect["status"] == "responded"
    assert prospect["outreach"]["latest_outcome"]["outcome"] == "replied"
    assert prospect["outreach"]["follow_up"]["due"] is False

    duplicate = service.record_resend_webhook(event, provider_event_id="svix-inbound-1-retry")
    assert duplicate["duplicate"] is True
    assert duplicate["forwarded"] is False
    assert len(forwarded_calls) == 1
    with service.database._connect() as conn:
        replied_count = conn.execute(
            "SELECT COUNT(*) FROM partner_outreach_outcomes WHERE prospect_id = ? AND outcome = 'replied'",
            (prospect_id,),
        ).fetchone()[0]
    assert replied_count == 1

    # The generic email.received event for the same message is also deduplicated.
    received_event = {
        "type": "email.received",
        "created_at": "2026-12-24T13:40:01.000Z",
        "data": {
            "email_id": "email-1", "from": "Ava Stone <ava.stone@hope.example>",
            "to": ["replies@inbound.example"], "subject": "Re: A thoughtful conversation",
            "message_id": "<resend-reply-1@hope.example>",
        },
    }
    repeated = service.record_resend_webhook(received_event, provider_event_id="svix-inbound-2")
    assert repeated["duplicate"] is True
    assert repeated["forwarded"] is False
    assert len(forwarded_calls) == 1


def test_resend_inbound_ignores_auto_replies_other_inbox_and_other_recipients(tmp_path: Path, monkeypatch):
    service, prospect_id, _, _, _ = _service_with_sent_prospect(
        tmp_path, monkeypatch, sent_days_ago=8
    )
    _set_resend_inbound_env(monkeypatch)
    engine = service.partner_intelligence
    monkeypatch.setattr(
        engine,
        "_resend_received_email",
        lambda email_id: {
            "id": email_id,
            "from": "Ava Stone <ava.stone@hope.example>",
            "subject": "Automatic reply: Re: A thoughtful conversation",
            "message_id": "<auto-resend-1@hope.example>",
            "text": "I am out of office until Monday.",
            "headers": {"auto-submitted": "auto-replied"},
        },
    )
    forwarded_calls = []
    monkeypatch.setattr(
        "requests.post",
        lambda url, headers=None, json=None, timeout=None: forwarded_calls.append(url) or _FakeResponse(200),
    )
    auto_event = {
        "type": "inbox.email.received",
        "created_at": "2026-12-24T13:45:00.000Z",
        "data": {
            "inbox_id": "inbox-1", "thread_id": "thread-2", "email_id": "email-2",
            "email": {
                "id": "email-2", "direction": "inbound",
                "from": "Ava Stone <ava.stone@hope.example>",
                "subject": "Automatic reply: Re: A thoughtful conversation",
                "message_id": "<auto-resend-1@hope.example>",
                "received_at": "2026-12-24T13:44:58.000Z",
            },
        },
    }
    auto_result = service.record_resend_webhook(auto_event, provider_event_id="svix-auto-1")
    assert auto_result["matched"] is True
    assert auto_result["kind"] == "auto_reply"
    assert auto_result["outcome"] is None
    assert auto_result["forwarded"] is False
    assert forwarded_calls == []
    prospect = engine.get_prospect(prospect_id)
    assert prospect["status"] == "approved"
    assert prospect["outreach"]["follow_up"]["due"] is True

    other_inbox_event = {
        **auto_event,
        "data": {**auto_event["data"], "inbox_id": "some-other-inbox"},
    }
    other_inbox = service.record_resend_webhook(other_inbox_event, provider_event_id="svix-other-inbox")
    assert other_inbox["matched"] is False
    assert other_inbox["reason"] == "other_inbox"

    other_recipient = service.record_resend_webhook(
        {
            "type": "email.received",
            "created_at": "2026-12-24T13:46:00.000Z",
            "data": {
                "email_id": "email-3", "from": "stranger@example.org",
                "to": ["someone-else@example.org"], "subject": "Hello",
                "message_id": "<other-3@example.org>",
            },
        },
        provider_event_id="svix-other-recipient",
    )
    assert other_recipient["matched"] is False
    assert other_recipient["reason"] == "other_recipient"
    assert forwarded_calls == []


def test_resend_inbound_poller_is_a_deduped_safety_net(tmp_path: Path, monkeypatch):
    service, prospect_id, _, _, _ = _service_with_sent_prospect(
        tmp_path, monkeypatch, sent_days_ago=8
    )
    _set_resend_inbound_env(monkeypatch)
    engine = service.partner_intelligence

    monkeypatch.setattr(
        engine,
        "_resend_received_email",
        lambda email_id: {
            "id": email_id,
            "from": "Ava Stone <ava.stone@hope.example>",
            "subject": "Re: A thoughtful conversation",
            "message_id": "<poll-reply-1@hope.example>",
            "text": "Let us schedule something.",
            "headers": {"auto-submitted": "no"},
        },
    )
    monkeypatch.setattr(
        "requests.get",
        lambda url, params=None, headers=None, timeout=None: _FakeResponse(
            200,
            {"data": [{
                "id": "received-1", "to": ["replies@inbound.example"],
                "from": "Ava Stone <ava.stone@hope.example>",
                "subject": "Re: A thoughtful conversation",
                "message_id": "<poll-reply-1@hope.example>",
                "created_at": "2026-12-24T13:50:00.000Z",
            }]},
        ),
    )
    forwarded = []
    monkeypatch.setattr(
        "requests.post",
        lambda url, headers=None, json=None, timeout=None: forwarded.append(json) or _FakeResponse(200),
    )
    first = service.sync_partner_replies(actor="tester")
    assert first["provider"] == "resend_inbound"
    assert first["fetched"] == 1
    assert first["matched"] == 1
    assert first["replied"] == 1
    assert first["forwarded"] == 1
    assert len(forwarded) == 1
    assert engine.get_prospect(prospect_id)["outreach"]["latest_outcome"]["outcome"] == "replied"

    second = service.sync_partner_replies(actor="tester")
    assert second["fetched"] == 1
    assert second["matched"] == 1
    assert second["duplicates"] == 1
    assert second["replied"] == 0
    assert second["forwarded"] == 0
    assert len(forwarded) == 1
    assert service.database.latest_automation_run("partner_reply_sync")["status"] == "completed"


def test_reply_sync_status_reports_the_active_provider(tmp_path: Path, monkeypatch):
    service, _, _, _, _ = _service_with_sent_prospect(tmp_path, monkeypatch, send=False)
    for name in (
        "MIRROR_TALK_PARTNER_INBOUND_ENABLED", "MIRROR_TALK_PARTNER_REPLY_TO",
        "MIRROR_TALK_PARTNER_REPLY_RECEIVING_ADDRESS", "MIRROR_TALK_PARTNER_REPLY_INBOX_ID",
        "MIRROR_TALK_PARTNER_REPLY_FORWARD_TO", "MIRROR_TALK_PARTNER_INBOUND_API_KEY",
        "MIRROR_TALK_RESEND_BROADCASTS_API_KEY", "MIRROR_TALK_PARTNER_IMAP_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    manual = service.partner_engine_status()["reply_sync"]
    assert manual["mode"] == "none"
    assert manual["configured"] is False

    _set_resend_inbound_env(monkeypatch)
    active = service.partner_engine_status()["reply_sync"]
    assert active["mode"] == "resend_inbound"
    assert active["enabled"] is True
    assert active["configured"] is True
    assert active["receiving_address"] == "replies@inbound.example"
    assert active["forward_to"] == "owner@mirrortalk.example"
    assert active["reply_to"] == "Tobi at Mirror Talk <replies@inbound.example>"

    # Unconfigured private reply inbox rejects inbound webhook events without side effects.
    monkeypatch.delenv("MIRROR_TALK_PARTNER_INBOUND_ENABLED", raising=False)
    with pytest.raises(PartnerIntelligenceError, match="not configured"):
        service.sync_partner_replies(actor="tester")


def test_outbox_send_routes_replies_to_configured_inbound_address(tmp_path: Path, monkeypatch):
    service, _, _, outbox_id, _ = _service_with_sent_prospect(tmp_path, monkeypatch, send=False)
    _set_resend_inbound_env(monkeypatch)
    captured = {}

    class FakeEmailManager:
        last_error = ""
        last_provider_message_id = "provider-reply-route"
        resend_api_key = "sending-key"

        def is_configured(self):
            return True

        def send_email(self, to_email, subject, body, **kwargs):
            captured.update({"to": to_email, "subject": subject, "body": body, **kwargs})
            return True

    monkeypatch.setattr(service, "_build_email_manager", lambda: FakeEmailManager())
    result = service.process_pending_email_outbox(
        outbox_id=outbox_id, worker_id="qa-worker", record_idle=False
    )
    assert result["sent"] == 1
    assert captured["reply_to"] == ["Tobi at Mirror Talk <replies@inbound.example>"]
    assert "Reply-To" not in captured["extra_headers"]
    assert captured["extra_headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
