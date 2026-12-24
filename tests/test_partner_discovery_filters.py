"""Partner intelligence filter/sort controls and recipient discovery coverage."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from urllib.error import URLError

import requests

from guest_database_manager.partner_intelligence import PartnerIntelligenceError
from guest_database_manager.web_interface import GuestWebService


def _cloudflare_email(email: str, key: int = 0x5A) -> str:
    payload = bytes([key, *[ord(char) ^ key for char in email]])
    return payload.hex()


class _FakePage:
    def __init__(self, html: str, url: str):
        self._html = html
        self._url = url

    def read(self, limit: int = 250_000) -> bytes:
        return self._html.encode("utf-8")[:limit]

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_public_web_recipient_discovery_survives_search_failure_and_extracts_published(monkeypatch, tmp_path: Path):
    pages = {
        "https://hope.example": (
            '<html><body><nav><a href="/contact-us">Contact us</a><a href="/team">Team</a></nav>'
            '<a href="mailto:hello@hope.example">Email</a></body></html>'
        ),
        "https://hope.example/contact-us": (
            '<html><body>'
            f'<span data-cfemail="{_cloudflare_email("partnerships@hope.example")}"></span>'
            '<a href="mailto:ava@hope.example?subject=Partnership">Ava</a>'
            '<a href="mailto:noreply@hope.example">No reply</a>'
            '<a href="mailto:someone@unrelated.example">External</a>'
            '<img src="logo@2x.png">'
            '</body></html>'
        ),
    }

    def fake_urlopen(request, timeout=0):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if url not in pages:
            raise URLError("not found")
        return _FakePage(pages[url], url)

    def failed_search(_guest):
        raise ValueError("Google search fallback could not load results.")

    monkeypatch.setattr("guest_database_manager.partner_intelligence.urlopen", fake_urlopen)
    monkeypatch.setattr("guest_database_manager.partner_intelligence.research_guest_from_google_search", failed_search)
    monkeypatch.setattr("guest_database_manager.partner_intelligence.fetch_discovery_feed", lambda url: [])

    service = GuestWebService(tmp_path / "partner-web.db")
    prospect = service.create_partner_prospect({
        "organisation_name": "Hope Press",
        "website": "https://hope.example",
        "partner_type": "author_publisher",
    }, actor="tester")
    updated = service.partner_intelligence.enrich_from_public_web(prospect["id"], actor="tester")
    emails = {candidate["contact_email"] for candidate in updated["contact_candidates"]}
    assert emails == {"hello@hope.example", "partnerships@hope.example", "ava@hope.example"}
    assert all(candidate["provider"] == "public_web" for candidate in updated["contact_candidates"])
    assert any("partnership" in candidate["role_title"].lower() for candidate in updated["contact_candidates"])


def test_automate_partner_research_uses_public_web_when_apollo_is_unavailable(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "partner-automate.db")
    prospect = service.create_partner_prospect({
        "organisation_name": "Restore Community",
        "website": "https://restore.example",
        "partner_type": "faith_community",
    }, actor="tester")
    calls = []

    def fake_public_web(prospect_id: int, *, actor: str):
        calls.append("public_web")
        with service.partner_intelligence.database._connect() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO partner_contact_candidates
                   (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                    evidence_text, provider, verification_status)
                   VALUES (?, 'Jordan Lee', 'jordan@restore.example', 'Programme Director', 'high',
                           'https://restore.example/contact', 'Published contact.', 'public_web', 'published')""",
                (prospect_id,),
            )
            conn.commit()
        return service.partner_intelligence.get_prospect(prospect_id)

    def fake_free_sources(prospect_id: int, *, actor: str):
        calls.append("free_sources")
        return service.partner_intelligence.get_prospect(prospect_id)

    def missing_apollo(prospect_id: int, *, actor: str):
        calls.append("apollo")
        raise PartnerIntelligenceError("Apollo enrichment is not configured.")

    monkeypatch.setattr(service.partner_intelligence, "enrich_from_public_web", fake_public_web)
    monkeypatch.setattr(service.partner_intelligence, "enrich_from_free_sources", fake_free_sources)
    monkeypatch.setattr(service.partner_intelligence, "discover_contacts_with_apollo", missing_apollo)

    result = service.automate_partner_research(prospect["id"], actor="tester")
    assert "public_web" in calls
    assert result["contact_candidates"][0]["contact_email"] == "jordan@restore.example"
    assert result["contact_name"] in {"", None}


def test_partner_engine_processes_every_imported_suggestion_when_limit_is_small(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "partner-engine-all-suggestions.db")
    signal_count = len(service.list_partner_suggestions()["suggestions"])
    assert signal_count >= 1

    def fake_free_sources(prospect_id: int, *, actor: str):
        return service.partner_intelligence.get_prospect(prospect_id)

    def fake_public_web(prospect_id: int, *, actor: str):
        with service.partner_intelligence.database._connect() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO partner_contact_candidates
                   (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                    evidence_text, provider, verification_status)
                   VALUES (?, 'Found Recipient', ?, 'Partnerships Lead', 'high',
                           ?, 'Published contact.', 'public_web', 'published')""",
                (
                    prospect_id,
                    f"recipient{prospect_id}@suggestion.example",
                    f"https://suggestion.example/{prospect_id}/contact",
                ),
            )
            conn.commit()
        return service.partner_intelligence.get_prospect(prospect_id)

    monkeypatch.setattr(service.partner_intelligence, "enrich_from_free_sources", fake_free_sources)
    monkeypatch.setattr(service.partner_intelligence, "enrich_from_public_web", fake_public_web)
    monkeypatch.setattr(
        service.partner_intelligence,
        "analyze_fit",
        lambda prospect_id, *, actor, episode_context=None, pitch_preferences=None:
            service.partner_intelligence.get_prospect(prospect_id),
    )

    summary = service.run_partner_engine_cycle(actor="tester", max_prospects=1)
    assert summary["suggestions_imported"] == signal_count
    assert summary["prospects_processed"] == signal_count
    assert summary["public_web_runs"] == signal_count
    prospects = service.partner_intelligence.list_prospects()
    assert all(prospect["contact_candidates"] for prospect in prospects)


@contextmanager
def _running_server(db_path):
    from unittest.mock import patch

    from guest_database_manager.web_interface import create_web_server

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


def test_partner_api_filters_and_sorts_prospects_and_page_exposes_controls(monkeypatch, temp_db):
    from guest_database_manager.web_interface import (
        DASHBOARD_PASSWORD_ENV_VAR,
        DASHBOARD_ROLE_ENV_VAR,
        DASHBOARD_SESSION_SECRET_ENV_VAR,
        DASHBOARD_USERNAME_ENV_VAR,
    )

    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "partner-filter-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "partner-filter-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    service = GuestWebService(temp_db.db_path)
    alpha = service.create_partner_prospect({
        "organisation_name": "Alpha Press", "partner_type": "author_publisher",
        "contact_name": "Ava", "contact_email": "ava@alpha.example",
    }, actor="tester")
    beta = service.create_partner_prospect({
        "organisation_name": "Beta Wellbeing", "partner_type": "wellbeing",
    }, actor="tester")
    charlie = service.create_partner_prospect({
        "organisation_name": "Charlie Charity", "partner_type": "charity",
    }, actor="tester")
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO partner_contact_candidates
               (prospect_id, contact_email, confidence, source_url, evidence_text, provider, verification_status)
               VALUES (?, 'team@beta.example', 'high', 'https://beta.example/contact',
                       'Published contact.', 'public_web', 'published')""",
            (beta["id"],),
        )
        conn.execute("UPDATE partner_prospects SET fit_score = 70, updated_at = '2026-12-01 10:00:00' WHERE id = ?", (alpha["id"],))
        conn.execute("UPDATE partner_prospects SET fit_score = 92, updated_at = '2026-12-03 10:00:00' WHERE id = ?", (beta["id"],))
        conn.execute("UPDATE partner_prospects SET fit_score = 80, updated_at = '2026-12-02 10:00:00' WHERE id = ?", (charlie["id"],))
        conn.commit()

    with _running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert session.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "partner-filter-tester", "password": "local-password"},
            timeout=10,
        ).status_code == 200
        page = session.get(f"{base_url}/partners", timeout=5)
        assert page.status_code == 200
        for control in ("partner-sort", "partner-type-filter", "partner-recipient-filter"):
            assert f'id="{control}"' in page.text

        by_type = session.get(f"{base_url}/api/partners", params={"partner_type": "wellbeing"}, timeout=5)
        assert by_type.status_code == 200
        payload = by_type.json()
        assert [item["organisation_name"] for item in payload["prospects"]] == ["Beta Wellbeing"]
        assert payload["filters"]["partner_type"] == "wellbeing"
        assert payload["total_prospects"] == 3

        candidates = session.get(
            f"{base_url}/api/partners", params={"recipient": "has_candidates"}, timeout=5
        ).json()
        assert [item["organisation_name"] for item in candidates["prospects"]] == ["Beta Wellbeing"]

        contact_stage = session.get(
            f"{base_url}/api/partners", params={"stage": "contact", "sort": "fit"}, timeout=5
        ).json()
        assert [item["organisation_name"] for item in contact_stage["prospects"]] == [
            "Beta Wellbeing", "Charlie Charity",
        ]

        by_name = session.get(
            f"{base_url}/api/partners", params={"sort": "name"}, timeout=5
        ).json()
        assert [item["organisation_name"] for item in by_name["prospects"]] == [
            "Alpha Press", "Beta Wellbeing", "Charlie Charity",
        ]
        assert [item["value"] for item in by_name["available_partner_types"]] == [
            "author_publisher", "charity", "wellbeing",
        ]


def test_public_web_recipient_discovery_extracts_named_decision_maker(monkeypatch, tmp_path: Path):
    pages = {
        "https://hope.example": '<html><body><a href="/team">Team</a></body></html>',
        "https://hope.example/team": (
            '<html><body>'
            '<script type="application/ld+json">'
            '{"@type":"Person","name":"Ava Stone","jobTitle":"Director of Partnerships","email":"mailto:ava@hope.example"}'
            '</script>'
            '<a href="mailto:ava@hope.example">Email Ava Stone</a>'
            '<a href="mailto:partnerships@hope.example">Partnerships</a>'
            '</body></html>'
        ),
    }

    def fake_urlopen(request, timeout=0):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if url not in pages:
            raise URLError("not found")
        return _FakePage(pages[url], url)

    def failed_search(_guest):
        raise ValueError("Search unavailable")

    monkeypatch.setattr("guest_database_manager.partner_intelligence.urlopen", fake_urlopen)
    monkeypatch.setattr("guest_database_manager.partner_intelligence.research_guest_from_google_search", failed_search)
    monkeypatch.setattr("guest_database_manager.partner_intelligence.fetch_discovery_feed", lambda url: [])
    service = GuestWebService(tmp_path / "partner-named-web.db")
    prospect = service.create_partner_prospect({
        "organisation_name": "Hope Press",
        "website": "https://hope.example",
        "partner_type": "author_publisher",
    }, actor="tester")

    updated = service.partner_intelligence.enrich_from_public_web(prospect["id"], actor="tester")
    named = next(item for item in updated["contact_candidates"] if item["contact_email"] == "ava@hope.example")
    role = next(item for item in updated["contact_candidates"] if item["contact_email"] == "partnerships@hope.example")

    assert named["contact_name"] == "Ava Stone"
    assert named["role_title"] == "Director of Partnerships"
    assert named["recipient_kind"] == "named_person"
    assert role["recipient_kind"] == "role_inbox"


def test_partner_api_recommended_view_requires_recipient_and_exposes_policy(tmp_path: Path):
    service = GuestWebService(tmp_path / "partner-recommended-api.db")
    ready = service.create_partner_prospect({
        "organisation_name": "Hope Press",
        "website": "https://hope.example",
        "contact_name": "Ava Stone",
        "contact_email": "ava.stone@hope.example",
        "partner_type": "author_publisher",
        "research_summary": "A values-aligned publisher with a timely resilience programme.",
    }, actor="tester")
    service.add_partner_evidence(ready["id"], {
        "source_url": "https://hope.example/news",
        "source_title": "Launch",
        "fact_text": "Hope Press announced a new resilience, purpose and healing book launch.",
    }, actor="tester")
    service.add_partner_evidence(ready["id"], {
        "source_url": "https://publisher.example/releases",
        "source_title": "Coverage",
        "fact_text": "Independent coverage confirms a current personal growth and faith community programme.",
    }, actor="tester")

    missing = service.create_partner_prospect({
        "organisation_name": "No Recipient Press",
        "website": "https://norecipient.example",
        "partner_type": "author_publisher",
        "research_summary": "A values-aligned publisher with a timely resilience programme.",
    }, actor="tester")
    service.add_partner_evidence(missing["id"], {
        "source_url": "https://norecipient.example/news",
        "source_title": "Launch",
        "fact_text": "No Recipient Press announced a new resilience, purpose and healing book launch.",
    }, actor="tester")
    service.add_partner_evidence(missing["id"], {
        "source_url": "https://publisher.example/no-recipient",
        "source_title": "Coverage",
        "fact_text": "Independent coverage confirms a current personal growth and faith community programme.",
    }, actor="tester")

    payload = service.list_partner_prospects(stage="recommended")
    assert [item["id"] for item in payload["prospects"]] == [ready["id"]]
    assert [item["id"] for item in payload["recommended_prospects"]] == [ready["id"]]
    summary = payload["recommendation_summary"]
    assert summary["recommended"] == 1
    assert summary["needs_recipient"] == 1
    assert summary["named_recipients"] == 1
    assert summary["policy"]["recommended_min_fit"] == 70
    assert summary["policy"]["role_inbox_fallback_min_fit"] == 75

    assert [item["id"] for item in service.list_partner_prospects(recipient="recommended")["prospects"]] == [ready["id"]]
    assert [item["id"] for item in service.list_partner_prospects(recipient="named_recipient")["prospects"]] == [ready["id"]]
    assert service.list_partner_prospects(recipient="role_inbox_fallback")["prospects"] == []
    priority = service.list_partner_prospects(sort="priority")
    assert priority["filters"]["sort"] == "priority"
    assert priority["prospects"][0]["id"] == ready["id"]
