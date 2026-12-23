"""Browser-equivalent HTTP coverage for the complete Partner Intelligence workflow."""

from __future__ import annotations

from contextlib import contextmanager
from threading import Thread
from unittest.mock import patch

import requests

from guest_database_manager.web_interface import (
    DASHBOARD_PASSWORD_ENV_VAR,
    DASHBOARD_ROLE_ENV_VAR,
    DASHBOARD_SESSION_SECRET_ENV_VAR,
    DASHBOARD_USERNAME_ENV_VAR,
    OPENAI_API_KEY_ENV_VAR,
    create_web_server,
)


@contextmanager
def running_server(db_path):
    with patch("socket.getfqdn", return_value="localhost"):
        server = create_web_server(host="127.0.0.1", port=0, db_path=db_path)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def authenticated_session(monkeypatch, base_url):
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    session = requests.Session()
    response = session.post(
        f"{base_url}/api/dashboard/login",
        json={"username": "partner-tester", "password": "local-password"},
        timeout=5,
    )
    assert response.status_code == 200
    return session, {"X-CSRF-Token": session.cookies["dashboard_csrf"]}


def post(session, base_url, path, payload, headers):
    return session.post(f"{base_url}{path}", json=payload, headers=headers, timeout=5)


def test_partner_http_workflow_reaches_idempotent_outbox_only_after_approval(monkeypatch, temp_db):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv(OPENAI_API_KEY_ENV_VAR, raising=False)
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    with running_server(temp_db.db_path) as base_url:
        session, headers = authenticated_session(monkeypatch, base_url)
        page = session.get(f"{base_url}/partners", timeout=5)
        assert page.status_code == 200
        assert 'id="partner-stage-filters"' in page.text
        assert 'id="clear-partner-filters"' in page.text
        assert 'id="partner-engine-run"' in page.text
        assert 'id="partner-lookalikes"' in page.text

        created = post(session, base_url, "/api/partners", {
            "organisation_name": "HTTP Hope Press",
            "website": "https://hope.example",
            "partner_type": "author_publisher",
            "research_summary": "A current resilience publishing programme.",
        }, headers)
        assert created.status_code == 201
        prospect_id = created.json()["id"]
        partners_payload = session.get(f"{base_url}/api/partners", timeout=5).json()
        assert "lookalike_brief" in partners_payload
        assert partners_payload["lookalike_brief"]["segments"]

        missing_csrf = session.post(
            f"{base_url}/api/partners/{prospect_id}/contact",
            json={"contact_name": "Ava Stone", "contact_email": "ava@hope.example"},
            timeout=5,
        )
        assert missing_csrf.status_code == 403

        contact = post(session, base_url, f"/api/partners/{prospect_id}/contact", {
            "contact_name": "Ava Stone", "contact_email": "ava@hope.example",
        }, headers)
        assert contact.status_code == 200
        assert contact.json()["readiness"]["needs_contact_research"] is True

        contact_research = post(session, base_url, f"/api/partners/{prospect_id}/contact-research", {
            "contact_name": "Ava Stone",
            "source_url": "https://hope.example/team",
            "source_title": "Team",
            "fact_text": "Ava leads the publisher's current partnership programme.",
        }, headers)
        assert contact_research.status_code == 200

        for source_url, title, fact in (
            ("https://hope.example/news", "Launch", "Hope Press launched a current resilience programme."),
            ("https://coverage.example/hope", "Independent coverage", "Independent coverage confirms the publishing programme."),
        ):
            evidence = post(session, base_url, f"/api/partners/{prospect_id}/evidence", {
                "source_url": source_url, "source_title": title, "fact_text": fact,
            }, headers)
            assert evidence.status_code == 200

        drafted = post(session, base_url, f"/api/partners/{prospect_id}/draft", {
            "template_id": "co_marketing", "tone": "warm",
        }, headers)
        assert drafted.status_code == 200
        drafts = [item for item in drafted.json()["drafts"] if item["status"] == "draft"]
        assert len(drafts) == 3
        draft_id = drafts[0]["id"]

        premature = post(session, base_url, f"/api/partner-pitches/{draft_id}/handoff", {}, headers)
        assert premature.status_code == 400
        assert "Approve this draft" in premature.json()["error"]
        assert temp_db.get_email_outbox_count() == 0

        selected = post(session, base_url, f"/api/partner-pitches/{draft_id}/select", {}, headers)
        assert selected.status_code == 200
        assert len([item for item in selected.json()["drafts"] if item["status"] == "retired"]) == 2

        queued = post(session, base_url, f"/api/partner-pitches/{draft_id}/approve-handoff", {}, headers)
        assert queued.status_code == 200
        assert temp_db.get_email_outbox_count() == 1
        assert next(item for item in queued.json()["drafts"] if item["id"] == draft_id)["outbox_id"]

        repeated = post(session, base_url, f"/api/partner-pitches/{draft_id}/handoff", {}, headers)
        assert repeated.status_code == 200
        assert temp_db.get_email_outbox_count() == 1


def test_partner_http_api_rejects_invalid_inputs_without_partial_records(monkeypatch, temp_db):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv(OPENAI_API_KEY_ENV_VAR, raising=False)
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    with running_server(temp_db.db_path) as base_url:
        session, headers = authenticated_session(monkeypatch, base_url)
        invalid = post(session, base_url, "/api/partners", {
            "organisation_name": "Broken Partner",
            "website": "javascript:alert(1)",
            "partner_type": "not-a-real-type",
        }, headers)
        assert invalid.status_code == 400
        partners = session.get(f"{base_url}/api/partners", timeout=5)
        assert partners.status_code == 200
        assert partners.json()["prospects"] == []


def test_partner_engine_status_and_run_routes(monkeypatch, temp_db):
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    with running_server(temp_db.db_path) as base_url:
        session, headers = authenticated_session(monkeypatch, base_url)
        status = session.get(f"{base_url}/api/partners/engine/status", timeout=5)
        assert status.status_code == 200
        assert "enabled" in status.json()
        assert "last_run" in status.json()

        with patch.object(
            GuestWebService,
            "start_partner_engine_cycle",
            return_value={"status": "started"},
        ):
            run = post(session, base_url, "/api/partners/engine/run", {}, headers)
            assert run.status_code == 202
            assert run.json()["status"] == "started"

        missing_csrf = session.post(
            f"{base_url}/api/partners/engine/run", json={}, timeout=5
        )
        assert missing_csrf.status_code == 403


def test_select_best_partner_contact_route(monkeypatch, temp_db):
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    with running_server(temp_db.db_path) as base_url:
        session, headers = authenticated_session(monkeypatch, base_url)
        created = post(session, base_url, "/api/partners", {
            "organisation_name": "Best Contact Press",
            "website": "https://bestcontact.example",
            "partner_type": "author_publisher",
            "research_summary": "A values-aligned publisher.",
        }, headers)
        assert created.status_code == 201
        prospect_id = created.json()["id"]
        with temp_db._connect() as conn:
            conn.execute(
                """INSERT INTO partner_contact_candidates
                   (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                    evidence_text, provider, verification_status)
                   VALUES (?, 'Ava Best', 'ava@bestcontact.example', 'Partnerships Director', 'high',
                           'https://bestcontact.example/ava', 'Listed as partnerships director.',
                           'public_web', 'verified')""",
                (prospect_id,),
            )
            conn.commit()

        selected = post(session, base_url, f"/api/partners/{prospect_id}/select-best-contact", {}, headers)

        assert selected.status_code == 200
        assert selected.json()["contact_name"] == "Ava Best"


def test_partner_page_serves_recommendation_styles(monkeypatch, temp_db):
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    with running_server(temp_db.db_path) as base_url:
        session, _headers = authenticated_session(monkeypatch, base_url)
        page = session.get(f"{base_url}/partners", timeout=5)
        assert page.status_code == 200
        assert 'partners.css?v=20261223.8' in page.text
        assert 'id="partner-recommended"' in page.text
        assert 'data-stage-filter="recommended"' in page.text
        styles = session.get(f"{base_url}/static/partners.css", timeout=5)
        assert styles.status_code == 200
        assert ".partner-recommended-card" in styles.text


def test_partner_rescore_route_previews_and_applies(monkeypatch, temp_db):
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    with running_server(temp_db.db_path) as base_url:
        session, headers = authenticated_session(monkeypatch, base_url)
        created = post(session, base_url, "/api/partners", {
            "organisation_name": "Rescore Press",
            "website": "https://rescore.example",
            "contact_name": "Ava Stone",
            "contact_email": "ava@rescore.example",
            "partner_type": "author_publisher",
            "research_summary": "A current resilience and purpose publisher.",
        }, headers)
        assert created.status_code == 201
        prospect_id = created.json()["id"]
        for url, fact in (
            ("https://rescore.example/news", "Rescore Press announced a new resilience and purpose book launch."),
            ("https://publisher.example/rescore", "Independent coverage confirms a current personal growth, wellbeing and faith community programme."),
        ):
            assert post(session, base_url, f"/api/partners/{prospect_id}/evidence", {
                "source_url": url, "source_title": "Coverage", "fact_text": fact,
            }, headers).status_code == 200
        with temp_db._connect() as conn:
            conn.execute("UPDATE partner_prospects SET fit_score = 5, score_json = '{}' WHERE id = ?", (prospect_id,))
            conn.commit()
        missing_csrf = session.post(f"{base_url}/api/partners/rescore", json={"dry_run": True}, timeout=5)
        assert missing_csrf.status_code == 403
        preview = post(session, base_url, "/api/partners/rescore", {"dry_run": True}, headers)
        assert preview.status_code == 200
        assert preview.json()["dry_run"] is True
        assert preview.json()["changed"] >= 1
        applied = post(session, base_url, "/api/partners/rescore", {"dry_run": False}, headers)
        assert applied.status_code == 200
        assert applied.json()["dry_run"] is False
        assert applied.json()["recommended_after"] >= 1


def test_partner_quality_review_and_discovery_routes(monkeypatch, temp_db):
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        "guest_database_manager.partner_intelligence.fetch_discovery_feed",
        lambda url: [{
            "title": "Bestselling author Jane Hope announces new memoir on resilience and faith",
            "link": "https://news.example/jane-hope-memoir",
            "published_at": "Thu, 18 Dec 2026 10:00:00 +0000",
            "publisher": "People",
            "summary": "The memoir explores faith, family, and resilience.",
        }],
    )
    with running_server(temp_db.db_path) as base_url:
        session, headers = authenticated_session(monkeypatch, base_url)
        created = post(session, base_url, "/api/partners", {
            "organisation_name": "Quality Press",
            "website": "https://quality.example",
            "contact_name": "Ava Stone",
            "contact_email": "ava@quality.example",
            "partner_type": "author_publisher",
            "research_summary": "A current resilience and purpose publisher.",
        }, headers)
        prospect_id = created.json()["id"]
        for url, fact in (
            ("https://quality.example/news", "Quality Press announced a new resilience, purpose and faith community book launch."),
            ("https://publisher.example/quality", "Independent coverage confirms a current personal growth, wellbeing and faith community programme."),
        ):
            assert post(session, base_url, f"/api/partners/{prospect_id}/evidence", {
                "source_url": url, "source_title": "Coverage", "fact_text": fact,
            }, headers).status_code == 200
        assert post(session, base_url, f"/api/partners/{prospect_id}/contact-research", {
            "contact_name": "Ava Stone",
            "source_url": "https://quality.example/team",
            "source_title": "Team",
            "fact_text": "Ava Stone leads partnerships at Quality Press.",
        }, headers).status_code == 200
        drafted = post(session, base_url, f"/api/partners/{prospect_id}/draft", {"template_id": "editorial_conversation", "tone": "warm"}, headers)
        draft_id = next(item["id"] for item in drafted.json()["drafts"] if item["status"] == "draft")
        missing_csrf = session.post(
            f"{base_url}/api/partner-pitches/{draft_id}/quality-review",
            json={"evidence_accuracy": 5, "personalization": 4, "clarity": 5, "compliance": 5},
            timeout=5,
        )
        assert missing_csrf.status_code == 403
        review = post(session, base_url, f"/api/partner-pitches/{draft_id}/quality-review", {
            "evidence_accuracy": 5, "personalization": 4, "clarity": 5, "compliance": 5,
            "notes": "Clear and grounded.",
        }, headers)
        assert review.status_code == 200
        assert len(review.json()["quality_reviews"]) == 1
        partners = session.get(f"{base_url}/api/partners", timeout=5).json()
        assert partners["quality_summary"]["total_reviews"] == 1
        assert "outcome_summary" in partners

        status = session.get(f"{base_url}/api/partners/discovery/status", timeout=5)
        assert status.status_code == 200
        assert "queries" in status.json()
        run = post(session, base_url, "/api/partners/discovery/run", {"max_queries": 1, "max_imports": 1}, headers)
        assert run.status_code == 200
        assert run.json()["queries_run"] == 1
        assert run.json()["imported"] == 1
        refreshed = session.get(f"{base_url}/api/partners/discovery/status", timeout=5).json()
        assert refreshed["item_counts"].get("imported") == 1


def test_approved_email_moves_to_outreach_stage_and_tracks_delivery(monkeypatch, temp_db):
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv("MIRROR_TALK_DASHBOARD_SESSION_SECRET", "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with running_server(temp_db.db_path) as base_url:
        session, headers = authenticated_session(monkeypatch, base_url)
        created = post(session, base_url, "/api/partners", {
            "organisation_name": "Outreach Press",
            "website": "https://outreach.example",
            "contact_name": "Ava Stone",
            "contact_email": "ava@outreach.example",
            "partner_type": "author_publisher",
            "research_summary": "A current resilience and purpose publisher.",
        }, headers)
        prospect_id = created.json()["id"]
        for url, fact in (
            ("https://outreach.example/news", "Outreach Press announced a new resilience, purpose and faith community book launch."),
            ("https://publisher.example/outreach", "Independent coverage confirms a current personal growth, wellbeing and faith community programme."),
        ):
            assert post(session, base_url, f"/api/partners/{prospect_id}/evidence", {
                "source_url": url, "source_title": "Coverage", "fact_text": fact,
            }, headers).status_code == 200
        assert post(session, base_url, f"/api/partners/{prospect_id}/contact-research", {
            "contact_name": "Ava Stone",
            "source_url": "https://outreach.example/team",
            "source_title": "Team",
            "fact_text": "Ava Stone leads partnerships at Outreach Press.",
        }, headers).status_code == 200
        drafted = post(session, base_url, f"/api/partners/{prospect_id}/draft", {"template_id": "editorial_conversation", "tone": "warm"}, headers)
        draft_id = next(item["id"] for item in drafted.json()["drafts"] if item["status"] == "draft")
        queued = post(session, base_url, f"/api/partner-pitches/{draft_id}/approve-handoff", {}, headers)
        assert queued.status_code == 200
        outreach = queued.json()["outreach"]
        assert outreach["is_outreach"] is True
        assert outreach["outbox"]["status"] == "pending"
        assert queued.json()["recommendation"]["recommended"] is False

        outreach_list = session.get(f"{base_url}/api/partners", params={"stage": "outreach"}, timeout=5).json()
        assert [item["id"] for item in outreach_list["prospects"]] == [prospect_id]
        pitch_list = session.get(f"{base_url}/api/partners", params={"stage": "pitch"}, timeout=5).json()
        assert prospect_id not in [item["id"] for item in pitch_list["prospects"]]
        assert outreach_list["recommendation_summary"]["stages"]["outreach"] == 1

        outbox_id = int(outreach["outbox"]["id"])
        temp_db.mark_email_outbox_sent(outbox_id, provider_message_id="provider-test-1")
        refreshed = session.get(f"{base_url}/api/partners", params={"stage": "outreach"}, timeout=5).json()["prospects"][0]
        assert refreshed["outreach"]["outbox"]["status"] == "sent"
        assert refreshed["outreach"]["outbox"]["sent_at"]
        outcome = post(session, base_url, f"/api/partners/{prospect_id}/outcomes", {
            "outcome": "replied", "pitch_draft_id": draft_id, "notes": "Interested in a conversation.",
        }, headers)
        assert outcome.status_code == 200
        assert outcome.json()["outreach"]["latest_outcome"]["outcome"] == "replied"
        assert outcome.json()["status"] == "responded"


def test_partner_tracking_routes_record_open_and_click(monkeypatch, temp_db):
    import hashlib
    import hmac
    from urllib.parse import urlencode

    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    monkeypatch.delenv("MIRROR_TALK_PARTNER_TRACKING_SECRET", raising=False)
    monkeypatch.delenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def signature(kind, draft_id, outbox_id, target=""):
        message = f"partner|{kind}|{int(draft_id)}|{int(outbox_id)}|{target}"
        return hmac.new(b"partner-test-secret", message.encode(), hashlib.sha256).hexdigest()[:40]

    with running_server(temp_db.db_path) as base_url:
        session, headers = authenticated_session(monkeypatch, base_url)
        created = post(session, base_url, "/api/partners", {
            "organisation_name": "Tracked Press",
            "website": "https://tracked.example",
            "contact_name": "Ava Stone",
            "contact_email": "ava@tracked.example",
            "partner_type": "author_publisher",
            "research_summary": "A current resilience and purpose publisher.",
        }, headers)
        prospect_id = created.json()["id"]
        for url, fact in (
            ("https://tracked.example/news", "Tracked Press announced a new resilience, purpose and faith community book launch."),
            ("https://publisher.example/tracked", "Independent coverage confirms a current personal growth, wellbeing and faith community programme."),
        ):
            assert post(session, base_url, f"/api/partners/{prospect_id}/evidence", {
                "source_url": url, "source_title": "Coverage", "fact_text": fact,
            }, headers).status_code == 200
        assert post(session, base_url, f"/api/partners/{prospect_id}/contact-research", {
            "contact_name": "Ava Stone",
            "source_url": "https://tracked.example/team",
            "source_title": "Team",
            "fact_text": "Ava Stone leads partnerships at Tracked Press.",
        }, headers).status_code == 200
        drafted = post(session, base_url, f"/api/partners/{prospect_id}/draft", {"template_id": "editorial_conversation", "tone": "warm"}, headers)
        draft_id = next(item["id"] for item in drafted.json()["drafts"] if item["status"] == "draft")
        queued = post(session, base_url, f"/api/partner-pitches/{draft_id}/approve-handoff", {}, headers)
        outbox_id = int(queued.json()["outreach"]["outbox"]["id"])

        open_query = urlencode({"d": draft_id, "o": outbox_id, "s": signature("open", draft_id, outbox_id)})
        open_response = session.get(f"{base_url}/api/partner-outreach/track/open?{open_query}", timeout=5)
        assert open_response.status_code == 200
        assert open_response.headers.get("Content-Type", "").startswith("image/gif")

        target = "https://go.mirrortalkpodcast.com/listen/1"
        click_query = urlencode({
            "d": draft_id, "o": outbox_id, "u": target,
            "s": signature("click", draft_id, outbox_id, target),
        })
        click_response = session.get(
            f"{base_url}/api/partner-outreach/track/click?{click_query}",
            timeout=5, allow_redirects=False,
        )
        assert click_response.status_code in {301, 302, 303, 307, 308}
        assert click_response.headers.get("Location") == target
        invalid = session.get(f"{base_url}/api/partner-outreach/track/open?d={draft_id}&o={outbox_id}&s=bad", timeout=5)
        assert invalid.status_code == 400

        outreach = session.get(f"{base_url}/api/partners", params={"stage": "outreach"}, timeout=5).json()["prospects"]
        item = next(entry for entry in outreach if entry["id"] == prospect_id)
        assert item["outreach"]["tracking"]["opens"] == 1
        assert item["outreach"]["tracking"]["clicks"] == 1
        assert item["outreach"]["tracking"]["clicked_urls"][0]["url"] == target
        overview_response = session.get(f"{base_url}/api/partners/outreach/overview", timeout=5)
        assert overview_response.status_code == 200
        overview = overview_response.json()
        assert overview["total_opens"] >= 1
        assert overview["total_clicks"] >= 1
        assert any(row["url"] == target and row["clicks"] >= 1 for row in overview["links"])
