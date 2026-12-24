"""Professional partner email links, outline-offer cleanup, and first-party tracking."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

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
                    "subject": f"Subject {index}",
                    "body": (
                        f"Hello Ava,\n\nA grounded and professional note about Hope Press and Mirror Talk {index}.\n\n"
                        "Would a short editorial outline be useful?\n\n"
                        "Would you be open to receiving a short episode outline?\n\n"
                        "Warm regards,\nTobi\nMirror Talk: Soulful Conversations"
                    ),
                }
                for index in range(1, 4)
            ],
        }


def _service_with_ready_prospect(tmp_path: Path, monkeypatch, name: str = "tracking.db"):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.example")
    service = GuestWebService(tmp_path / name)
    service.create_episode({
        "guest_name": "Healing Guest",
        "episode_title": "How to Build a Purpose-Driven Business with Profit, Joy, and Social Impact (with Brent Freeman)",
        "description": "A conversation about faith, healing, resilience and personal growth.",
        "release_date": "2026-01-15",
    })
    prospect = service.create_partner_prospect({
        "organisation_name": "Hope Press",
        "website": "https://hope.example",
        "contact_name": "Ava Stone",
        "contact_email": "ava.stone@hope.example",
        "partner_type": "author_publisher",
        "research_summary": "A values-aligned publisher with a current resilience, healing and faith programme.",
    }, actor="tester")
    service.add_partner_evidence(prospect["id"], {
        "source_url": "https://hope.example/news",
        "source_title": "Launch",
        "fact_text": "Hope Press announced a new resilience, purpose and healing book launch.",
    }, actor="tester")
    service.add_partner_evidence(prospect["id"], {
        "source_url": "https://publisher.example/hope",
        "source_title": "Coverage",
        "fact_text": "Independent coverage confirms a current faith community and personal growth programme.",
    }, actor="tester")
    service.add_partner_contact_research(prospect["id"], {
        "contact_name": "Ava Stone",
        "source_url": "https://hope.example/team",
        "source_title": "Team",
        "fact_text": "Ava Stone leads partnerships at Hope Press.",
    }, actor="tester")
    service.partner_intelligence.ai_factory = lambda: _FakeAI()
    return service, prospect


def test_professional_pitch_removes_outline_offer_and_adds_relevant_links(tmp_path: Path, monkeypatch):
    service, prospect = _service_with_ready_prospect(tmp_path, monkeypatch)
    applied = service.partner_intelligence.analyze_fit(prospect["id"], actor="tester")
    assert applied["fit_score"] >= 70
    drafted = service.partner_intelligence.draft_pitch(prospect["id"], actor="tester")
    for draft in drafted["drafts"]:
        body = draft["body"]
        assert "outline" not in body.casefold()
        assert "get a feel for the show" in body
        assert "https://go.mirrortalkpodcast.example" in body
        assert "/listen/" in body
        assert "How to Build a Purpose-Driven Business with Profit, Joy, and Social Impact (with Brent Freeman)" in body
        assert "Brent Fr”" not in body
        assert body.index("get a feel for the show") < body.index("Warm regards,")
        assert "Warmly" not in body
        assert body.rstrip().endswith("Mirror Talk: Soulful Conversations")


def test_polish_existing_drafts_cleans_unapproved_drafts_safely(tmp_path: Path, monkeypatch):
    service, prospect = _service_with_ready_prospect(tmp_path, monkeypatch)
    service.partner_intelligence.analyze_fit(prospect["id"], actor="tester")
    drafted = service.partner_intelligence.draft_pitch(prospect["id"], actor="tester")
    draft_id = drafted["drafts"][0]["id"]
    with service.database._connect() as conn:
        conn.execute(
            "UPDATE partner_pitch_drafts SET body = ? WHERE id = ?",
            ("Hello Ava,\n\nA concise note.\n\nWould a short editorial outline be useful?\n\nWould you be open to reviewing a brief outline?\n\nWarmly,\nTobi", draft_id),
        )
        conn.commit()
    preview = service.polish_partner_drafts(actor="tester", dry_run=True)
    assert preview["changed"] >= 1
    assert next(item for item in preview["items"] if item["id"] == draft_id)["removed_outline_offer"] is True
    applied = service.polish_partner_drafts(actor="tester", dry_run=False)
    assert draft_id in applied["changed_ids"]
    refreshed = service.partner_intelligence.get_prospect(prospect["id"])
    body = next(draft["body"] for draft in refreshed["drafts"] if draft["id"] == draft_id)
    assert "outline" not in body.casefold()
    assert "get a feel for the show" in body
    events = service.database.list_audit_events("partner_pitch", draft_id)
    assert any(event["event_type"] == "pitch_polished" for event in events)


def test_partner_email_tracking_records_opens_and_clicks_without_personal_data(tmp_path: Path, monkeypatch):
    service, prospect = _service_with_ready_prospect(tmp_path, monkeypatch)
    service.partner_intelligence.analyze_fit(prospect["id"], actor="tester")
    drafted = service.partner_intelligence.draft_pitch(prospect["id"], actor="tester")
    draft_id = drafted["drafts"][0]["id"]
    service.partner_intelligence.review_draft(draft_id, "approved", actor="editor")
    queued = service.partner_intelligence.queue_approved_draft(draft_id, actor="editor")
    outbox_id = int(queued["outreach"]["outbox"]["id"])
    body = next(draft["body"] for draft in queued["drafts"] if draft["id"] == draft_id)
    html = service.partner_intelligence.outreach_html(outbox_id, body)
    assert "/api/partner-outreach/track/open" in html
    assert "/api/partner-outreach/track/click" in html
    assert "padding:16px 10px 20px" in html
    assert ">Mirror Talk</a>" in html
    assert "Listen to " in html
    assert 'name="color-scheme" content="light dark"' in html
    assert "background:" not in html
    assert "color:#" not in html
    assert "font-family" not in html
    assert "max-width:640px" not in html
    assert "Thoughtful conversations, shared with care" not in html

    engine = service.partner_intelligence
    service.database.mark_email_outbox_sent(outbox_id, provider_message_id="provider-track-1")
    open_url = engine.tracking_url("open", draft_id, outbox_id)
    open_query = parse_qs(urlparse(open_url).query)
    assert engine.verify_tracking_signature("open", draft_id, outbox_id, open_query["s"][0]) is True
    assert engine.verify_tracking_signature("click", draft_id, outbox_id, "bad", "https://example.com") is False
    target = "https://go.mirrortalkpodcast.example/listen/1"
    click_sig = engine.tracking_signature("click", draft_id, outbox_id, target)
    assert engine.record_partner_tracking_event("open", draft_id, outbox_id, user_agent="Mozilla/5.0")["recorded"] is True
    bot_result = engine.record_partner_tracking_event("click", draft_id, outbox_id, target=target, user_agent="Googlebot")
    assert bot_result["recorded"] is False
    assert engine.record_partner_tracking_event(
        "click", draft_id, outbox_id, target=target, user_agent="Mozilla/5.0"
    )["recorded"] is True
    refreshed = engine.get_prospect(prospect["id"])
    tracking = refreshed["outreach"]["tracking"]
    assert tracking["opens"] == 1
    assert tracking["clicks"] == 1
    assert tracking["clicked_urls"][0]["url"] == target
    assert click_sig
    overview = engine.outreach_overview()
    assert overview["sent"] == 1
    assert overview["total_opens"] == 1
    assert overview["total_clicks"] == 1
    assert overview["unique_opens"] == 1
    assert overview["unique_clicks"] == 1
    assert overview["open_rate_pct"] == 100.0
    assert overview["click_rate_pct"] == 100.0
    assert overview["emails"][0]["opens"] == 1
    assert overview["emails"][0]["clicks"] == 1
    link_row = next(row for row in overview["links"] if row["url"] == target)
    assert link_row["clicks"] == 1
    assert link_row["unique_prospects"] == 1
    assert link_row["sent_count"] >= 1
    assert overview["recent_events"]


def test_outbox_delivery_uses_tracked_partner_html(tmp_path: Path, monkeypatch):
    service, prospect = _service_with_ready_prospect(tmp_path, monkeypatch)
    service.partner_intelligence.analyze_fit(prospect["id"], actor="tester")
    drafted = service.partner_intelligence.draft_pitch(prospect["id"], actor="tester")
    draft_id = drafted["drafts"][0]["id"]
    service.partner_intelligence.review_draft(draft_id, "approved", actor="editor")
    queued = service.partner_intelligence.queue_approved_draft(draft_id, actor="editor")
    outbox_id = int(queued["outreach"]["outbox"]["id"])
    captured = {}

    class FakeEmailManager:
        last_error = ""
        last_provider_message_id = "provider-123"
        resend_api_key = ""

        def is_configured(self):
            return True

        def send_email(self, to_email, subject, body, **kwargs):
            captured.update({"to": to_email, "subject": subject, "body": body, **kwargs})
            return True

    monkeypatch.setattr(service, "_build_email_manager", lambda: FakeEmailManager())
    result = service.process_pending_email_outbox(outbox_id=outbox_id, worker_id="qa-worker", record_idle=False)
    assert result["sent"] == 1
    assert "/api/partner-outreach/track/open" in captured["html_body"]
    assert "/api/partner-outreach/track/click" in captured["html_body"]
    assert "get a feel for the show" in captured["body"]


def test_pitch_links_use_the_draft_context_to_match_podcast_episodes(tmp_path, monkeypatch):
    service = GuestWebService(tmp_path / "context-links.db")
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.example")
    matching = service.create_episode({
        "guest_name": "Xenia Brandstetter",
        "episode_title": "When Wellness Becomes Overwhelming",
        "description": "A conversation about wellness pressure and access to care.",
        "release_date": "2026-01-10",
    })
    unrelated = service.create_episode({
        "guest_name": "Brent Freeman",
        "episode_title": "How to Build a Purpose-Driven Business",
        "description": "A business conversation about profit, joy and social impact.",
        "release_date": "2026-01-15",
    })
    prospect = service.create_partner_prospect({
        "organisation_name": "Embrace",
        "website": "https://embrace.example",
        "partner_type": "charity",
        "research_summary": "Lebanese mental health NGO providing care access and crisis support.",
    }, actor="tester")
    body = (
        "Hello team,\n\nOur conversation with Xenia Brandstetter explored how pursuing wellness can become overwhelming.\n\n"
        "Would a short proposed outline be useful?\n\n"
        "You can get a feel for the show here:\nMirror Talk — https://go.mirrortalkpodcast.example\n"
        f"Listen to “How to Build a Purpose-Driven Business” — https://go.mirrortalkpodcast.example/listen/{unrelated['id']}\n\n"
        "Warmly,\nTobi"
    )
    finalized = service.partner_intelligence._finalize_pitch_body(body, prospect)
    assert "outline" not in finalized.casefold()
    assert "Warm regards," in finalized
    assert "https://go.mirrortalkpodcast.example" in finalized
    assert f"/listen/{matching['id']}" in finalized
    assert f"/listen/{unrelated['id']}" not in finalized
