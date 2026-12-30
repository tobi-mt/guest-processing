# SPDX-FileCopyrightText: 2024-present Guest Database Manager <admin@example.com>
#
# SPDX-License-Identifier: MIT
"""Tests for the direct web interface service layer."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from threading import Barrier
from datetime import datetime, timedelta, timezone
from io import BytesIO
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from openpyxl import load_workbook

from guest_database_manager.web_interface import (
    AGENCY_REFERRAL_SOURCE_NAME,
    ASK_MIRROR_TALK_BASE_URL_ENV_VAR,
    ASK_MIRROR_TALK_PASSWORD_ENV_VAR,
    ASK_MIRROR_TALK_USERNAME_ENV_VAR,
    API_TOKEN_ENV_VAR,
    BOOKING_BASE_URL_ENV_VAR,
    BOOKING_MONTHS_AHEAD_ENV_VAR,
    EMAIL_FROM_ENV_VAR,
    EMAIL_FROM_NAME_ENV_VAR,
    EMAIL_PASSWORD_ENV_VAR,
    EMAIL_CC_ENV_VAR,
    EMAIL_RESEND_API_KEY_ENV_VAR,
    GOOGLE_CALENDAR_ID_ENV_VAR,
    GOOGLE_DELEGATED_USER_ENV_VAR,
    GOOGLE_SERVICE_ACCOUNT_BASE64_ENV_VAR,
    GOOGLE_SERVICE_ACCOUNT_FILE_ENV_VAR,
    GOOGLE_CLIENT_ID_ENV_VAR,
    GOOGLE_CLIENT_SECRET_ENV_VAR,
    GOOGLE_REFRESH_TOKEN_ENV_VAR,
    EMAIL_SMTP_PORT_ENV_VAR,
    EMAIL_SMTP_SERVER_ENV_VAR,
    EMAIL_USERNAME_ENV_VAR,
    FORM_SOURCE_NAME,
    INTAKE_SOURCE_NAME,
    EpisodeConflictError,
    PUBLIC_INTAKE_URL_ENV_VAR,
    GuestWebRequestHandler,
    GuestWebService,
    WebInterfaceError,
    build_guest_payload,
    validate_intake_payload,
)
from guest_database_manager.guest_research import _candidate_urls, build_release_timing_recommendation
from guest_database_manager import guest_research
from guest_database_manager import web_interface
from guest_database_manager.email_manager import EmailManager
from guest_database_manager.episode_planner import build_editorial_fit, build_release_recommendations, next_release_slot
from guest_database_manager.google_calendar_sync import GoogleCalendarSyncClient, GoogleCalendarSyncError
from guest_database_manager.google_service_account_calendar import GoogleServiceAccountCalendarClient
from guest_database_manager.openai_scheduling_copilot import OpenAISchedulingCopilot
from guest_database_manager.openai_config import DEFAULT_OPENAI_MODEL
from guest_database_manager.rss_release_reconciliation import RSSReleaseReconciler


SELF_INTAKE_DEFAULTS = {
    "application_role": "self",
    "self_attestation": "yes",
    "website": "https://example.com",
    "motivation": "I am motivated by helping people find clarity, connection, and hope through honest conversations.",
    "life_experiences": "Loss, recovery, and community care have shaped my perspective and taught me to lead with compassion.",
    "core_values": "Compassion, courage, honesty, and curiosity guide my work, relationships, and decisions.",
    "alignment": "No",
}


def test_build_guest_payload_requires_name():
    """Direct entry should reject nameless guests."""
    with pytest.raises(WebInterfaceError):
        build_guest_payload({"email": "guest@example.com"})


def test_build_guest_payload_sets_source_metadata():
    """Direct entry records should be marked as coming from the web interface."""
    payload = build_guest_payload({"full_name": "Jane Doe", "email": "jane@example.com"})

    assert payload["original_file_name"] == FORM_SOURCE_NAME
    assert json.loads(payload["original_data"])["full_name"] == "Jane Doe"


def test_build_guest_payload_accepts_custom_source_name():
    """Public intake submissions should keep their own source label."""
    payload = build_guest_payload(
        {"full_name": "Jane Doe", "email": "jane@example.com"},
        source_name=INTAKE_SOURCE_NAME,
    )

    assert payload["original_file_name"] == INTAKE_SOURCE_NAME


def test_build_guest_payload_normalizes_website_without_scheme():
    """Website values starting with www should be normalized into valid URLs."""
    payload = build_guest_payload(
        {"full_name": "Jane Doe", "email": "jane@example.com", "website": "www.example.com"},
        source_name=INTAKE_SOURCE_NAME,
    )

    assert payload["website"] == "https://www.example.com"


def test_guest_research_candidate_urls_split_multiline_website_field():
    """Bulk guest research should tolerate multiple website URLs in one stored field."""
    urls = _candidate_urls(
        {
            "website": "Www.peakhealthandfitness.co.uk\nWww.thelifeorganic.com",
            "social_media_handles": "",
        }
    )

    assert "https://Www.peakhealthandfitness.co.uk" in urls
    assert "https://Www.thelifeorganic.com" in urls


def test_guest_research_candidate_urls_extract_urls_from_messy_website_text():
    """Website parsing should recover usable URLs from messy pasted text."""
    urls = _candidate_urls(
        {
            "website": "Website [https://vft23.com/] and www.example.org",
            "social_media_handles": "",
        }
    )

    assert "https://vft23.com/" in urls
    assert "https://www.example.org" in urls


def test_guest_research_candidate_urls_accept_full_social_profile_urls():
    urls = _candidate_urls(
        {
            "website": "",
            "social_media_handles": (
                "https://instagram.com/example https://linkedin.com/in/example\n"
                "https://youtube.com/@example"
            ),
        }
    )

    assert urls == [
        "https://instagram.com/example",
        "https://linkedin.com/in/example",
        "https://youtube.com/@example",
    ]


def test_guest_research_candidate_urls_accept_social_handles_alias():
    urls = _candidate_urls(
        {
            "website": "",
            "social_handles": "Instagram: @alias_example",
        }
    )

    assert urls == ["https://www.instagram.com/alias_example"]


def test_guest_research_extracts_grounded_future_launch_event():
    events = guest_research._time_sensitive_events(
        [{
            "url": "https://jordan.example.com/news",
            "title": "Jordan Rivers",
            "description": "Jordan's new book launches October 20, 2026 with a keynote appearance.",
        }],
        reference=datetime(2026, 8, 31, tzinfo=timezone.utc),
    )

    assert events[0]["date"] == "2026-10-20"
    assert events[0]["source_url"] == "https://jordan.example.com/news"
    assert "launch" in events[0]["title"]


def test_guest_research_rejects_generic_instagram_login_page(monkeypatch):
    """Generic social login pages should not be stored as useful guest research."""
    monkeypatch.setattr(
        guest_research,
        "_fetch_page",
        lambda url: {
            "url": url,
            "title": "Login • Instagram",
            "description": "Create an account or log in to Instagram - Share what you're into with the people who get you.",
            "heading": "",
            "text": "Create an account or log in to Instagram",
        },
    )

    with pytest.raises(ValueError):
        guest_research.research_guest_from_public_web(
            {
                "website": "",
                "social_media_handles": "Instagram: eva.hooft",
            }
        )


def test_guest_research_retries_transient_generic_instagram_login_page(monkeypatch):
    """A transient Instagram login shell should not discard a readable profile retry."""
    sources = iter(
        [
            {
                "url": "https://www.instagram.com/amy_mckiernan_author",
                "title": "Login • Instagram",
                "description": "Create an account or log in to Instagram",
                "heading": "",
                "text": "Create an account or log in to Instagram",
            },
            {
                "url": "https://www.instagram.com/amy_mckiernan_author",
                "title": "Amy McKiernan (@amy_mckiernan_author) • Instagram photos and videos",
                "description": "Author of More Than a Survivor and speaker on healing from trauma.",
                "heading": "Amy McKiernan",
                "text": "Author and speaker on healing from trauma.",
            },
        ]
    )
    monkeypatch.setattr(guest_research, "_fetch_page", lambda url: next(sources))

    research = guest_research.research_guest_from_public_web(
        {
            "website": "",
            "social_media_handles": "Instagram: amy_mckiernan_author",
        }
    )

    assert research["likely_topics"] == ["Healing", "Trauma", "Authorship", "Speaking"]
    assert research["sources"][0]["title"].startswith("Amy McKiernan")


def test_guest_research_fetch_reads_full_body_past_large_head_scripts(monkeypatch):
    raw_html = (
        "<html><head><title>Home - Example</title>"
        + "<style>" + ("body{font-family:Arial;color:#111;}" * 5000) + "</style>"
        + "<script>" + ("window.config=" + "{" * 200 + "}" * 200 + ";" * 50) * 200 + "</script>"
        + "</head><body><h1>Jordan Rivers</h1>"
        + "<p>Jordan is an author, speaker, and leadership coach focused on healing and resilience.</p>"
        + "</body></html>"
    ).encode("utf-8")

    class FakeHeaders:
        def get(self, name, default=""):
            return "text/html; charset=utf-8" if name.lower() == "content-type" else default

        def get_content_charset(self):
            return "utf-8"

    class FakeResponse:
        headers = FakeHeaders()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, limit=-1):
            return raw_html[:limit] if limit and limit > 0 else raw_html

    monkeypatch.setattr(guest_research, "urlopen", lambda request, timeout=0: FakeResponse())
    page = guest_research._fetch_page("https://example.com/about")

    assert page["title"] == "Home - Example"
    assert "author, speaker, and leadership coach" in page["text"]
    assert "font-family" not in page["text"]
    assert "window.config" not in page["text"]
    assert {"Healing", "Leadership", "Authorship", "Speaking"} <= set(
        guest_research._topic_matches(page["text"] + " " + page["description"])
    )


def test_guest_research_skips_dropped_connection_and_reads_next_candidate(monkeypatch):
    from http.client import RemoteDisconnected

    calls = []

    def fake_fetch(url):
        calls.append(url)
        if "broken" in url:
            raise RemoteDisconnected("Remote end closed connection")
        return {
            "url": url,
            "title": "Jordan Rivers",
            "description": "Author and speaker on healing and resilience.",
            "heading": "Jordan Rivers",
            "text": "Jordan Rivers is an author and speaker focused on healing.",
        }

    monkeypatch.setattr(guest_research, "_fetch_page", fake_fetch)
    research = guest_research.research_guest_from_public_web(
        {
            "website": "https://broken.example.com\nhttps://jordan.example.com",
            "social_media_handles": "",
        }
    )

    assert calls == ["https://broken.example.com", "https://jordan.example.com"]
    assert [source["url"] for source in research["sources"]] == ["https://jordan.example.com"]
    assert {"Healing", "Authorship", "Speaking"} <= set(research["likely_topics"])


def test_google_search_fallback_uses_comprehensive_search_and_keeps_website(monkeypatch):
    guest = {
        "full_name": "Paige Arnof-Fenn",
        "website": "https://mavensandmoguls.com",
        "profession": "Marketing consultant",
    }
    focused_queries = []
    monkeypatch.setattr(guest_research, "_google_html_search", lambda query, **kwargs: [])
    monkeypatch.setattr(
        guest_research,
        "_openai_web_search_results",
        lambda current, queries: focused_queries.extend(queries) or [
            {
                "url": "https://www.entrepreneur.com/author/paige-arnof-fenn?utm_source=openai",
                "title": "Paige Arnof-Fenn | Entrepreneur",
                "snippet": "",
            },
            {
                "url": "https://mavensandmoguls.com/about-us/?utm_source=openai",
                "title": "About Us - Mavens and Moguls",
                "snippet": "",
            },
        ],
    )
    pages = {
        "https://mavensandmoguls.com/about-us/": {
            "url": "https://mavensandmoguls.com/about-us/",
            "title": "About Paige Arnof-Fenn - Mavens and Moguls",
            "description": "Paige is a marketing and branding expert, entrepreneur, author, and speaker.",
            "heading": "About Paige",
            "text": "Paige Arnof-Fenn founded Mavens & Moguls after a career in branding and marketing.",
        },
        "https://www.entrepreneur.com/author/paige-arnof-fenn": {
            "url": "https://www.entrepreneur.com/author/paige-arnof-fenn",
            "title": "Paige Arnof-Fenn | Entrepreneur",
            "description": "Articles by Paige Arnof-Fenn on marketing and entrepreneurship.",
            "heading": "Paige Arnof-Fenn",
            "text": "Paige writes about marketing, leadership, and entrepreneurship.",
        },
        "https://mavensandmoguls.com": {
            "url": "https://mavensandmoguls.com",
            "title": "Home - Mavens and Moguls",
            "description": "Mavens & Moguls strategic marketing and branding.",
            "heading": "Mavens & Moguls",
            "text": "Paige Arnof-Fenn is the founder of Mavens & Moguls.",
        },
    }
    monkeypatch.setattr(guest_research, "_fetch_page", lambda url: pages[url])

    research = guest_research.research_guest_from_google_search(guest)

    assert len(focused_queries) > 1
    assert any("mavensandmoguls.com" in query for query in focused_queries)
    assert any("interview" in query for query in focused_queries)
    fallback = research["search_fallback"]
    assert "openai_web_search" in fallback["provider"]
    assert "https://mavensandmoguls.com/about-us/" in fallback["result_urls"]
    assert "https://www.entrepreneur.com/author/paige-arnof-fenn" in fallback["result_urls"]
    assert all("utm_source=openai" not in url for url in fallback["result_urls"])
    assert "https://mavensandmoguls.com/about-us/" in fallback["sources_tried"]
    assert "Marketing" in research["likely_topics"] or "Authorship" in research["likely_topics"]
    assert research["sources"]


def test_google_search_fallback_uses_bing_when_primary_search_is_blocked(monkeypatch):
    guest = {
        "full_name": "Jordan Rivers",
        "website": "https://jordan.example.com",
    }
    monkeypatch.setattr(guest_research, "_google_html_search", lambda query, **kwargs: [])
    monkeypatch.setattr(guest_research, "_openai_web_search_results", lambda current, queries: [])
    monkeypatch.setattr(
        guest_research,
        "_bing_search",
        lambda query, **kwargs: [{
            "url": "https://jordan.example.com/about",
            "title": "Jordan Rivers - Author and Speaker",
            "snippet": "Jordan Rivers is an author and speaker focused on healing.",
        }],
    )
    monkeypatch.setattr(
        guest_research,
        "_fetch_page",
        lambda url: {
            "url": url,
            "title": "Jordan Rivers - Author and Speaker",
            "description": "Author and speaker focused on healing and resilience.",
            "heading": "Jordan Rivers",
            "text": "Jordan Rivers writes and speaks about healing and resilience.",
        },
    )

    research = guest_research.research_guest_from_google_search(guest)

    assert "bing" in research["search_fallback"]["provider"]
    assert research["search_fallback"]["result_urls"] == ["https://jordan.example.com/about"]
    assert {"Healing", "Authorship", "Speaking"} <= set(research["likely_topics"])


def test_guest_research_rejects_generic_facebook_shell_page(monkeypatch):
    """Generic Facebook shell pages should not be stored as useful guest research."""
    monkeypatch.setattr(
        guest_research,
        "_fetch_page",
        lambda url: {
            "url": url,
            "title": "Facebook",
            "description": "Facebook",
            "heading": "",
            "text": "Facebook",
        },
    )

    with pytest.raises(ValueError):
        guest_research.research_guest_from_public_web(
            {
                "website": "",
                "social_media_handles": "Facebook: example.profile",
            }
        )


def test_web_service_can_create_and_update_guest(temp_db):
    """The service layer should write and update guests through the shared database."""
    service = GuestWebService(temp_db.db_path)

    created_guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "background": "Host and storyteller",
        }
    )
    assert created_guest["original_file_name"] == FORM_SOURCE_NAME

    updated_guest = service.update_guest_status(created_guest["id"], "accepted")
    assert updated_guest["email_status"] == "accepted"

    listed_guests = service.list_guests()["guests"]
    assert len(listed_guests) == 1
    assert listed_guests[0]["full_name"] == "Jordan Rivers"


def test_ai_analysis_is_saved_and_reused_for_the_same_guest_data(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Cached Guest", "email": "cached@example.com", "background": "A test story"})

    class StubAssistant:
        model = "test-model"

        @staticmethod
        def _guest_context(data):
            return "|".join(str(data.get(key) or "") for key in ("full_name", "background"))

        def research_guest_from_text(self, data):
            return {"summary": "Saved result", "fit_score": 8, "analyzed_at": "2026-08-09T12:00:00"}

    assistant = StubAssistant()
    monkeypatch.setattr(service, "_get_ai_assistant", lambda: assistant)

    first = service.analyze_guest_with_ai(guest["id"])
    assert first["cached"] is False
    assert first["analysis"]["summary"] == "Saved result"

    monkeypatch.setattr(assistant, "research_guest_from_text", lambda data: pytest.fail("OpenAI should not be called for saved analysis"))
    second = service.analyze_guest_with_ai(guest["id"])
    assert second["cached"] is True
    assert second["analysis"] == first["analysis"]


def test_web_service_generates_complete_interview_manuscript(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Manuscript Guest", "email": "manuscript@example.com"})
    expected = {
        "core_theme": "A human theme",
        "introduction": "A short introduction.",
        "main_questions": [f"Question {index}?" for index in range(1, 11)],
        "closing_questions": [f"Closing {index}?" for index in range(1, 4)],
        "listener_takeaways": ["One", "Two", "Three"],
        "producer_note": "",
    }

    class StubAssistant:
        last_error = None
        model = "test-model"
        calls = 0

        def generate_interview_manuscript(self, data, settings=None):
            self.calls += 1
            assert data["full_name"] == "Manuscript Guest"
            return expected

    assistant = StubAssistant()
    monkeypatch.setattr(service, "_get_ai_assistant", lambda: assistant)

    result = service.generate_interview_manuscript(guest["id"])
    assert result["guest_name"] == "Manuscript Guest"
    assert result["manuscript"] == expected
    assert result["cached"] is False
    assert result["artifact_id"]

    reused = service.generate_interview_manuscript(guest["id"])
    assert reused["cached"] is True
    assert reused["artifact_id"] == result["artifact_id"]
    assert assistant.calls == 1

    current = service.database.get_guest_by_id(guest["id"])
    service.update_guest(guest["id"], {"row_version": current["row_version"], "profession": "Updated profession"})
    regenerated = service.generate_interview_manuscript(guest["id"])
    assert regenerated["cached"] is False
    assert regenerated["artifact_id"] != result["artifact_id"]
    assert assistant.calls == 2

    deleted = service.delete_guest_ai_artifact(guest["id"], result["artifact_id"], actor="tester")
    assert deleted["deleted"] is True
    assert service.database.list_audit_events("guest", guest["id"])[0]["event_type"] == "ai_artifact_deleted"


def test_created_guest_invalidates_preloaded_guest_list_cache(temp_db):
    service = GuestWebService(temp_db.db_path)
    assert service.list_guests(skip_expensive_enrichment=True)["stats"]["total"] == 0

    service.create_guest({"full_name": "Immediately Visible", "email": "visible@example.com"})

    refreshed = service.list_guests(skip_expensive_enrichment=True)
    assert refreshed["stats"]["total"] == 1
    assert refreshed["guests"][0]["full_name"] == "Immediately Visible"


def test_assignments_and_editorial_disposition_persist_across_workspaces(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Assigned Person", "email": "assigned@example.com"})
    guest = service.update_guest(guest["id"], {"owner": "assistant@example.com", "row_version": guest["row_version"]})
    interview = service.create_interview(
        {
            "guest_id": guest["id"],
            "guest_name": guest["full_name"],
            "scheduled_for": "2026-08-10T10:00",
            "owner": "producer@example.com",
        }
    )
    episode = service.create_episode(
        {
            "guest_id": "",
            "interview_id": "",
            "guest_name": guest["full_name"],
            "episode_title": "Assignment Workflow",
            "owner": "editor@example.com",
            "editorial_disposition": "hold",
        }
    )

    assert guest["owner"] == "assistant@example.com"
    assert interview["owner"] == "producer@example.com"
    assert episode["guest_id"] is None
    assert episode["interview_id"] is None
    assert episode["owner"] == "editor@example.com"
    assert episode["editorial_disposition"] == "hold"


def test_unified_action_queue_prioritizes_cross_workspace_next_actions(monkeypatch, temp_db):
    monkeypatch.setenv(
        "MIRROR_TALK_DASHBOARD_USERS_JSON",
        json.dumps(
            {
                "producer@example.com": {"password": "secret", "role": "operator"},
                "editor@example.com": {"password": "secret", "role": "viewer"},
            }
        ),
    )
    service = GuestWebService(temp_db.db_path)
    service.create_guest({"full_name": "Queue Guest", "email": "queue-guest@example.com"})
    service.create_interview(
        {
            "guest_name": "Queue Interview",
            "guest_email": "queue-interview@example.com",
            "scheduled_for": (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
            "confirmation_status": "pending",
            "owner": "producer@example.com",
        }
    )
    service.create_episode(
        {
            "guest_name": "Queue Episode Guest",
            "episode_title": "Queue Episode",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    queue = service._build_action_queue()
    domains = {item["domain"] for item in queue["items"]}
    members = service._team_members_payload()

    assert {"guest", "interview", "episode"} <= domains
    assert queue["total"] >= 3
    assert queue["counts"]["unassigned"] >= 2
    assert queue["items"][0]["priority_score"] >= queue["items"][-1]["priority_score"]
    assert members == [
        {"username": "editor@example.com", "label": "editor@example.com", "role": "viewer"},
        {"username": "producer@example.com", "label": "producer@example.com", "role": "operator"},
    ]
    assert all("password" not in member for member in members)


def test_action_queue_owns_release_heads_up_until_it_is_approved(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Heads Up Guest",
            "guest_email": "heads-up@example.com",
            "episode_title": "Heads Up Episode",
            "topic": "Purpose",
            "category": "Personal growth",
            "production_status": "ready",
            "promotion_status": "ready",
            "release_status": "scheduled",
            "release_date": (datetime.now() + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M"),
        }
    )

    before = service._build_action_queue(limit=100)
    heads_up = next(item for item in before["items"] if item["key"] == f"episode:{episode['id']}:release-heads-up")
    assert heads_up["next_action"] == "Review guest release heads-up"
    assert "action=release_heads_up" in heads_up["href"]

    service.schedule_episode_release_heads_up(episode["id"], actor="producer")
    after = service._build_action_queue(limit=100)

    assert not any(item["key"] == f"episode:{episode['id']}:release-heads-up" for item in after["items"])
    assert any(item["key"] == f"episode:{episode['id']}:release" for item in after["items"])


def test_using_recommended_slot_records_audited_positive_learning_evidence(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Learning Guest",
        "episode_title": "Learning Episode",
        "production_status": "ready",
        "promotion_status": "ready",
    })

    scheduled = service.update_episode(episode["id"], {
        **episode,
        "release_status": "scheduled",
        "release_date": "2026-11-03T05:00",
        "enforce_readiness": True,
        "recommendation_decision": {
            "idempotency_key": "accepted-recommendation-1",
            "recommendation": {
                "priority_score": 88,
                "recommended_release_date": "2026-11-03T05:00",
                "promotion_readiness": {"score": 100},
                "watchouts": [],
            },
        },
    })

    assert scheduled["learning_capture"]["status"] == "recorded"
    with sqlite3.connect(temp_db.db_path) as conn:
        observation = conn.execute(
            "SELECT episode_id, correlation_id FROM recommendation_observations WHERE episode_id = ?",
            (episode["id"],),
        ).fetchone()
        outcome = conn.execute(
            "SELECT outcome_type, value, idempotency_key FROM recommendation_outcomes WHERE episode_id = ?",
            (episode["id"],),
        ).fetchone()
    assert observation == (episode["id"], "accepted-recommendation-1")
    assert outcome == ("accepted", 0.7, "recommendation-accepted:accepted-recommendation-1")


def test_growth_import_links_released_performance_to_prior_recommendation(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Outcome Guest",
        "episode_title": "Outcome Episode",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "release_date": "2026-09-01",
    })
    service.recommendation_learning.observe(
        [{**episode, "priority_score": 82, "promotion_readiness": {"score": 100}}],
        actor="producer",
        correlation_id="outcome-recommendation-1",
    )
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            "UPDATE recommendation_observations SET created_at = '2026-08-31 12:00:00' WHERE episode_id = ?",
            (episode["id"],),
        )
    common = {
        "episode_id": episode["id"],
        "provider": "youtube",
        "traffic_scope": "all",
        "period_start": "2026-09-01",
        "period_end": "2026-09-07",
        "source_reference": "week-one.csv",
    }
    observations = [
        {**common, "metric_name": "organic_reach", "metric_value": 1800, "traffic_scope": "organic"},
        {**common, "metric_name": "consumption_depth_pct", "metric_value": 55},
        {**common, "metric_name": "conversion_rate_pct", "metric_value": 18},
        {**common, "metric_name": "return_rate_pct", "metric_value": 32},
    ]

    result = service.record_growth_observations({"observations": observations}, actor="producer")

    assert result["learning_outcomes"] == 1
    with sqlite3.connect(temp_db.db_path) as conn:
        outcome = conn.execute(
            "SELECT outcome_type, source, observation_id FROM recommendation_outcomes WHERE episode_id = ?",
            (episode["id"],),
        ).fetchone()
    assert outcome[0:2] == ("performance", "growth_intelligence_import")
    assert outcome[2] is not None


def test_action_queue_omits_guest_intake_after_any_downstream_workflow(temp_db):
    service = GuestWebService(temp_db.db_path)
    released_guest = service.create_guest(
        {"full_name": "Released Queue Guest", "email": "released-queue@example.com"}
    )
    cancelled_guest = service.create_guest(
        {"full_name": "Cancelled Queue Guest", "email": "cancelled-queue@example.com"}
    )
    operations_guest = service.create_guest(
        {"full_name": "Operations Queue Guest", "email": "operations-queue@example.com"}
    )
    planning_guest = service.create_guest(
        {"full_name": "Planning Queue Guest", "email": "planning-queue@example.com"}
    )
    service.create_guest(
        {"full_name": "Active Queue Guest", "email": "active-queue@example.com"}
    )
    service.create_episode(
        {
            "guest_id": released_guest["id"],
            "guest_name": "Released Queue Guest",
            "guest_email": "released-queue@example.com",
            "episode_title": "Released Queue Episode",
            "release_status": "released",
            "production_status": "released",
        }
    )
    service.create_interview(
        {
            "guest_id": cancelled_guest["id"],
            "guest_name": "Cancelled Queue Guest",
            "guest_email": "cancelled-queue@example.com",
            "scheduled_for": (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
            "status": "cancelled",
            "calendar_event_id": "stale-cancelled-event",
        }
    )
    service.create_interview(
        {
            "guest_id": operations_guest["id"],
            "guest_name": "Operations Queue Guest",
            "guest_email": "operations-queue@example.com",
            "scheduled_for": (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
            "confirmation_status": "pending",
        }
    )
    service.create_episode(
        {
            "guest_id": planning_guest["id"],
            "guest_name": "Planning Queue Guest",
            "guest_email": "planning-queue@example.com",
            "episode_title": "Planning Queue Episode",
            "production_status": "recorded",
        }
    )

    queue = service._build_action_queue()
    guest_titles = {item["title"] for item in queue["items"] if item["domain"] == "guest"}
    interview_titles = {item["title"] for item in queue["items"] if item["domain"] == "interview"}
    episode_titles = {item["title"] for item in queue["items"] if item["domain"] == "episode"}

    assert "Released Queue Guest" not in guest_titles
    assert "Cancelled Queue Guest" not in guest_titles
    assert "Operations Queue Guest" not in guest_titles
    assert "Planning Queue Guest" not in guest_titles
    assert "Active Queue Guest" in guest_titles
    assert "Cancelled Queue Guest" not in interview_titles
    assert "Operations Queue Guest" in interview_titles
    assert "Planning Queue Episode" in episode_titles


def test_cancelled_interview_never_enters_action_queue_even_with_calendar_cleanup(temp_db):
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Cancelled Terminal Interview",
            "guest_email": "cancelled-terminal@example.com",
            "scheduled_for": (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
            "status": "cancelled",
            "confirmation_status": "declined",
            "calendar_event_id": "stale-calendar-event",
        }
    )

    queue = service._build_action_queue(limit=100)
    operations = service.list_operations()

    assert all(not item["key"].startswith(f"interview:{interview['id']}:") for item in queue["items"])
    assert any(
        alert["id"] == interview["id"]
        for alert in operations["booking_alerts"]["calendar_cleanup"]
    )


def test_action_queue_omits_episode_with_exact_rss_release_evidence(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Released Guest",
            "episode_title": "A Released Conversation",
            "production_status": "ready",
            "promotion_status": "ready",
            "release_status": "scheduled",
            "release_date": "2026-10-09T03:00:00Z",
        }
    )
    payload = """<?xml version="1.0"?><rss><channel><item>
      <title>A Released Conversation</title><guid>released-conversation</guid>
      <pubDate>Fri, 09 Oct 2026 03:00:00 GMT</pubDate>
      <link>https://example.com/released-conversation</link>
    </item></channel></rss>"""
    RSSReleaseReconciler(temp_db.db_path, feed_url="https://example.com/feed.xml").reconcile(
        actor="rss-preview", payload=payload, apply_lifecycle=True
    )

    queue = service._build_action_queue(limit=100)
    assert not any(entry["key"].startswith(f"episode:{episode['id']}") for entry in queue["items"])
    assert service.database.get_episode_by_id(episode["id"])["release_status"] == "released"


def test_rss_confirms_legacy_archive_episode_without_release_date(temp_db):
    service = GuestWebService(temp_db.db_path)
    service.import_episode_file(
        "MT Guest List - 2020.csv",
        (
            b"Name,Email,Website,Topic,Category,Riverside FM Status,Release Date\n"
            b"Legacy Guest,legacy@example.com,https://example.com,An Old Conversation,History,,\n"
        ),
    )
    episode = service.database.list_episodes()[0]

    assert episode["source_type"] == "released_archive"
    assert episode["release_status"] == "unplanned"
    assert episode["production_status"] == "ready"
    assert any(
        item["key"].startswith(f"episode:{episode['id']}:")
        for item in service._build_action_queue(limit=100)["items"]
    )

    feed = """<?xml version="1.0"?><rss><channel><item>
      <title>An Old Conversation</title><guid>legacy-release</guid>
      <pubDate>Mon, 14 Sep 2020 12:00:00 GMT</pubDate>
      <link>https://example.com/episodes/legacy-release</link>
    </item></channel></rss>"""
    result = RSSReleaseReconciler(
        temp_db.db_path, feed_url="https://example.com/feed.xml"
    ).reconcile(actor="rss-release-automation", payload=feed, apply_lifecycle=True)

    updated = service.database.get_episode_by_id(episode["id"])
    assert result["lifecycle_updates"] == 1
    assert updated["release_status"] == "released"
    assert updated["production_status"] == "released"
    assert updated["working_title"] == "An Old Conversation"
    assert updated["published_title"] == "An Old Conversation"
    assert not any(
        item["key"].startswith(f"episode:{episode['id']}:")
        for item in service._build_action_queue(limit=100)["items"]
    )


def test_rss_does_not_auto_release_fuzzy_unplanned_episode_match(temp_db):
    episode_id, _ = temp_db.upsert_episode({
        "guest_name": "Legacy Guest",
        "episode_title": "A Historic Conversation",
        "release_status": "unplanned",
        "source_type": "released_archive",
    })
    feed = """<?xml version="1.0"?><rss><channel><item>
      <title>A Historic Conversations</title><guid>fuzzy-legacy-release</guid>
      <pubDate>Mon, 14 Sep 2020 12:00:00 GMT</pubDate>
    </item></channel></rss>"""
    result = RSSReleaseReconciler(
        temp_db.db_path, feed_url="https://example.com/feed.xml"
    ).reconcile(actor="rss-release-automation", payload=feed, apply_lifecycle=True)

    assert result["lifecycle_updates"] == 0
    assert result["counts"] == {"review_required": 1}
    assert temp_db.get_episode_by_id(episode_id)["release_status"] == "unplanned"


def test_reviewed_rss_duplicate_is_archived_without_merging_or_losing_metadata(temp_db):
    service = GuestWebService(temp_db.db_path)
    canonical_id, _ = temp_db.upsert_episode({
        "guest_name": "Legacy Guest", "guest_email": "legacy@example.com",
        "episode_title": "A Distinct Conversation", "interview_date": "2020-08-01",
        "release_date": "2020-09-14", "release_status": "released",
        "production_status": "released",
    })
    with temp_db._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, working_title, interview_date,
                release_status, production_status, promotion_status, source_type, notes)
               VALUES (?, ?, ?, ?, ?, 'unplanned', 'ready', 'ready', 'release_queue', ?)""",
            ("Legacy Guest", "legacy@example.com", "A Distinct Conversation",
             "Editorial title", "2020-08-01", "Keep this note"),
        )
        duplicate_id = cursor.lastrowid
    feed_url = "https://example.com/feed.xml"
    feed = """<rss><channel><item><guid>duplicate-candidate</guid>
      <title>A Distinct Conversation</title><pubDate>Mon, 14 Sep 2020 12:00:00 GMT</pubDate>
      </item></channel></rss>"""
    RSSReleaseReconciler(temp_db.db_path, feed_url=feed_url).reconcile(actor="test", payload=feed)

    before_queue = service._build_action_queue()
    assert any(item["key"].startswith(f"episode:{duplicate_id}:") for item in before_queue["items"])
    candidate = temp_db.list_released_duplicate_candidates(feed_url)[0]
    assert candidate["episode_id"] == duplicate_id
    assert candidate["canonical_id"] == canonical_id
    assert temp_db.get_episode_by_id(duplicate_id)["editorial_disposition"] == "active"

    archived = temp_db.archive_reviewed_released_duplicate(
        **{key: candidate[key] for key in (
            "episode_id", "row_version", "canonical_id", "canonical_row_version",
            "rss_item_id", "rss_content_hash",
        )},
        feed_url=feed_url, actor="editor",
    )
    assert archived["editorial_disposition"] == "archive"
    assert archived["release_status"] == "unplanned"
    assert archived["working_title"] == "Editorial title"
    assert archived["notes"] == "Keep this note"
    assert temp_db.get_episode_by_id(canonical_id)["release_status"] == "released"
    assert not any(
        item["key"].startswith(f"episode:{duplicate_id}:")
        for item in service._build_action_queue()["items"]
    )
    events = temp_db.list_audit_events("episode", duplicate_id)
    assert any(event["event_type"] == "duplicate_archived" and event["actor"] == "editor" for event in events)
    with pytest.raises(ValueError, match="changed"):
        temp_db.archive_reviewed_released_duplicate(
            **{key: candidate[key] for key in (
                "episode_id", "row_version", "canonical_id", "canonical_row_version",
                "rss_item_id", "rss_content_hash",
            )},
            feed_url=feed_url, actor="editor",
        )


def test_rss_duplicate_review_rejects_stale_or_ambiguous_evidence(temp_db):
    canonical_id, _ = temp_db.upsert_episode({
        "guest_name": "Review Guest", "guest_email": "review@example.com",
        "episode_title": "A Unique Review", "interview_date": "2020-08-01",
        "release_date": "2020-09-14", "release_status": "released",
    })
    with temp_db._connect() as conn:
        duplicate_id = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, interview_date, release_status,
                production_status, source_type)
               VALUES (?, ?, ?, ?, 'unplanned', 'ready', 'release_queue')""",
            ("Review Guest", "review@example.com", "A Unique Review", "2020-08-01"),
        ).lastrowid
    feed_url = "https://example.com/feed.xml"
    feed = """<rss><channel><item><guid>review-candidate</guid>
      <title>A Unique Review</title><pubDate>Mon, 14 Sep 2020 12:00:00 GMT</pubDate>
      </item></channel></rss>"""
    RSSReleaseReconciler(temp_db.db_path, feed_url=feed_url).reconcile(actor="test", payload=feed)
    candidate = temp_db.list_released_duplicate_candidates(feed_url)[0]
    with temp_db._connect() as conn:
        conn.execute("UPDATE episodes SET row_version = row_version + 1 WHERE id = ?", (canonical_id,))
    with pytest.raises(ValueError, match="changed"):
        temp_db.archive_reviewed_released_duplicate(
            **{key: candidate[key] for key in (
                "episode_id", "row_version", "canonical_id", "canonical_row_version",
                "rss_item_id", "rss_content_hash",
            )},
            feed_url=feed_url, actor="editor",
        )
    assert temp_db.get_episode_by_id(duplicate_id)["editorial_disposition"] == "active"
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO episodes (guest_name, guest_email, episode_title, interview_date,
               release_status) VALUES (?, ?, ?, ?, 'released')""",
            ("Review Guest", "review@example.com", "A Unique Review", "2020-08-01"),
        )
    assert temp_db.list_released_duplicate_candidates(feed_url) == []


def test_duplicate_review_rechecks_rss_and_pending_delivery(temp_db):
    canonical_id, _ = temp_db.upsert_episode({
        "guest_name": "Safety Guest", "guest_email": "safety@example.com",
        "episode_title": "A Safety Conversation", "interview_date": "2020-08-01",
        "release_date": "2020-09-14", "release_status": "released",
    })
    with temp_db._connect() as conn:
        duplicate_id = conn.execute(
            """INSERT INTO episodes (guest_name, guest_email, episode_title, interview_date,
               release_status, production_status, source_type)
               VALUES (?, ?, ?, ?, 'unplanned', 'ready', 'release_queue')""",
            ("Safety Guest", "safety@example.com", "A Safety Conversation", "2020-08-01"),
        ).lastrowid
    feed_url = "https://example.com/feed.xml"
    RSSReleaseReconciler(temp_db.db_path, feed_url=feed_url).reconcile(
        actor="test", payload="""<rss><channel><item><guid>safety</guid>
        <title>A Safety Conversation</title><pubDate>Mon, 14 Sep 2020 12:00:00 GMT</pubDate>
        </item></channel></rss>"""
    )
    candidate = temp_db.list_released_duplicate_candidates(feed_url)[0]
    fields = {key: candidate[key] for key in (
        "episode_id", "row_version", "canonical_id", "canonical_row_version",
        "rss_item_id", "rss_content_hash",
    )}

    def approve():
        return temp_db.archive_reviewed_released_duplicate(**fields, feed_url=feed_url, actor="admin")

    with temp_db._connect() as conn:
        conn.execute("UPDATE rss_feed_items SET content_hash = ? WHERE id = ?", ("a" * 64, candidate["rss_item_id"]))
    with pytest.raises(ValueError, match="changed"):
        approve()
    with temp_db._connect() as conn:
        conn.execute("UPDATE rss_feed_items SET content_hash = ? WHERE id = ?", (candidate["rss_content_hash"], candidate["rss_item_id"]))
        conn.execute(
            """INSERT INTO rss_feed_items
               (feed_url, item_key, title, normalized_title, published_at, content_hash, first_seen_at, last_seen_at)
               SELECT feed_url, 'second', title, normalized_title, published_at, content_hash, first_seen_at, last_seen_at
               FROM rss_feed_items WHERE id = ?""", (candidate["rss_item_id"],)
        )
    assert temp_db.list_released_duplicate_candidates(feed_url) == []
    with pytest.raises(ValueError, match="changed"):
        approve()
    with temp_db._connect() as conn:
        conn.execute("DELETE FROM rss_feed_items WHERE item_key = 'second'")
        conn.execute(
            "UPDATE rss_release_reconciliations SET status = 'auto_linked', episode_id = ? WHERE rss_item_id = ?",
            (duplicate_id, candidate["rss_item_id"]),
        )
    assert temp_db.list_released_duplicate_candidates(feed_url) == []
    with temp_db._connect() as conn:
        conn.execute(
            """UPDATE rss_release_reconciliations SET status = 'review_required',
               episode_id = NULL WHERE rss_item_id = ?""", (candidate["rss_item_id"],)
        )
        conn.execute("UPDATE rss_feed_items SET published_at = '2999-01-01T00:00:00Z' WHERE id = ?", (candidate["rss_item_id"],))
    assert temp_db.list_released_duplicate_candidates(feed_url) == []
    with temp_db._connect() as conn:
        conn.execute("UPDATE rss_feed_items SET published_at = ? WHERE id = ?", (candidate["published_at"], candidate["rss_item_id"]))
        conn.execute("UPDATE episodes SET release_date = '2021-01-01' WHERE id = ?", (canonical_id,))
    assert temp_db.list_released_duplicate_candidates(feed_url) == []
    with temp_db._connect() as conn:
        conn.execute("UPDATE episodes SET release_date = '2020-09-14' WHERE id = ?", (canonical_id,))
        conn.execute(
            """INSERT INTO email_outbox (email_type, sent_to, subject, body, status, correlation_id)
               VALUES ('episode_release_heads_up', 'safety@example.com', 'test', 'test', 'sending', ?)""",
            (f"episode:{duplicate_id}",),
        )
    with pytest.raises(ValueError, match="pending communication"):
        approve()
    assert temp_db.get_episode_by_id(duplicate_id)["editorial_disposition"] == "active"


def test_action_queue_duplicate_review_handles_repeated_imports_and_invalidates_cache(temp_db):
    feed_items = []
    for index in range(10):
        title = f"Conversation Number {index}"
        name = f"Guest {index}"
        email = f"guest{index}@example.com"
        temp_db.upsert_episode({
            "guest_name": name, "guest_email": email, "episode_title": title,
            "interview_date": "2020-08-01", "release_date": "2020-09-14",
            "release_status": "released",
        })
        with temp_db._connect() as conn:
            conn.execute(
                """INSERT INTO episodes (guest_name, guest_email, episode_title, interview_date,
                   release_status, production_status, source_type)
                   VALUES (?, ?, ?, '2020-08-01', 'unplanned', 'ready', 'release_queue')""",
                (name, email, title),
            )
        feed_items.append(f"<item><guid>item-{index}</guid><title>{title}</title>"
                          "<pubDate>Mon, 14 Sep 2020 12:00:00 GMT</pubDate></item>")
    feed_url = "https://example.com/feed.xml"
    RSSReleaseReconciler(temp_db.db_path, feed_url=feed_url).reconcile(
        actor="test", payload="<rss><channel>" + "".join(feed_items) + "</channel></rss>"
    )
    service = GuestWebService(temp_db.db_path)
    service.rss_release_reconciler.feed_url = feed_url
    preview = service.preview_action_queue_duplicates()
    assert preview["episode_actions"] == 10
    assert len(preview["candidates"]) == 10
    for key in ("guests", "guests_lite", "planning", "planning_compact", "planning_ai_copilot", "operations"):
        service._payload_cache[key] = (0, {})
    service.archive_action_queue_duplicate(preview["candidates"][0], actor="admin")
    assert not service._payload_cache
    assert len(service.preview_action_queue_duplicates()["candidates"]) == 9


def test_queue_review_covers_different_titles_and_unresolved_actions(temp_db):
    canonical_id, _ = temp_db.upsert_episode({
        "guest_name": "Review Example", "guest_email": "review@example.com",
        "episode_title": "A Conversation with Review Example", "interview_date": "2020-08-01",
        "release_date": "2020-09-14", "release_status": "released",
    })
    feed_url = "https://example.com/feed.xml"
    RSSReleaseReconciler(temp_db.db_path, feed_url=feed_url).reconcile(
        actor="test", payload="""<rss><channel><item><guid>review</guid>
        <title>A Conversation with Review Example</title>
        <pubDate>Mon, 14 Sep 2020 12:00:00 GMT</pubDate>
        </item></channel></rss>"""
    )
    with temp_db._connect() as conn:
        duplicate_id = conn.execute(
            """INSERT INTO episodes (guest_name, guest_email, episode_title, interview_date,
               release_status, production_status, source_type)
               VALUES ('Review Example', 'review@example.com', 'Review Example', '2020-08-01',
               'unplanned', 'ready', 'release_queue')"""
        ).lastrowid
        unrelated_id = conn.execute(
            """INSERT INTO episodes (guest_name, guest_email, episode_title, interview_date,
               release_status, production_status, source_type)
               VALUES ('Review Example', 'review@example.com', 'A different conversation', '2021-08-01',
               'unplanned', 'ready', 'release_queue')"""
        ).lastrowid
    service = GuestWebService(temp_db.db_path)
    service.rss_release_reconciler.feed_url = feed_url
    service.create_interview({
        "guest_name": "Upcoming Person",
        "scheduled_for": (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
        "confirmation_status": "pending",
    })
    preview = service.preview_action_queue_duplicates()
    assert preview["rss_feed_available"] is True
    assert len(preview["candidates"]) == 1
    candidate = preview["candidates"][0]
    assert candidate["episode_id"] == duplicate_id
    assert candidate["canonical_id"] == canonical_id
    assert candidate["evidence_type"] == "released_record"
    assert candidate["rss_title"] == "A Conversation with Review Example"
    remaining = preview["remaining_actions"]
    episode_action = next(item for item in remaining if item["key"].startswith(f"episode:{unrelated_id}:"))
    assert episode_action["rss_hint_count"] == 1
    assert episode_action["rss_hints"][0]["signal"] == "Guest name in title"
    assert episode_action["rss_hints"][0]["timing"] == "Publication precedes the interview"
    assert any(item["domain"] == "interview" for item in remaining)
    assert len(preview["candidates"]) + len(remaining) == service._build_action_queue()["total"]
    with temp_db._connect() as conn:
        conn.execute("UPDATE rss_release_reconciliations SET status = 'conflict' WHERE episode_id = ?", (canonical_id,))
    with pytest.raises(WebInterfaceError, match="changed"):
        service.archive_action_queue_duplicate(candidate, actor="admin")
    assert temp_db.get_episode_by_id(duplicate_id)["editorial_disposition"] == "active"
    refreshed = service.preview_action_queue_duplicates()
    assert refreshed["candidates"] == []
    duplicate_action = next(item for item in refreshed["remaining_actions"] if item["key"].startswith(f"episode:{duplicate_id}:"))
    assert duplicate_action["released_hint_count"] == 1
    assert duplicate_action["released_hints"][0]["episode_id"] == canonical_id


def test_queue_review_reports_absent_feed_and_never_treats_name_as_proof(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Unmatched Guest", "episode_title": "Unmatched Guest",
        "interview_date": "2020-01-01", "production_status": "ready",
    })
    preview = service.preview_action_queue_duplicates()
    assert preview["rss_feed_available"] is False
    assert preview["candidates"] == []
    remaining = next(item for item in preview["remaining_actions"] if item["key"].startswith(f"episode:{episode['id']}:"))
    assert remaining["rss_hint_count"] == 0


def test_episode_governance_metadata_is_validated_and_persisted(temp_db):
    service = GuestWebService(temp_db.db_path)

    episode = service.create_episode(
        {
            "guest_name": "Governed Guest",
            "episode_title": "A truthful conversation",
            "content_class": "flagship",
            "format_type": "guest_conversation",
            "primary_pillar": "heal",
            "secondary_pillar": "purpose",
            "governance_version": "1.0",
            "governance_exception_reason": "",
        }
    )

    assert episode["content_class"] == "flagship"
    assert episode["format_type"] == "guest_conversation"
    assert episode["primary_pillar"] == "HEAL"
    assert episode["secondary_pillar"] == "PURPOSE"
    assert episode["governance_version"] == "1.0"

    with pytest.raises(WebInterfaceError, match="Secondary pillar must differ"):
        service.create_episode(
            {
                "guest_name": "Invalid Pillars",
                "episode_title": "Invalid classification",
                "content_class": "flagship",
                "format_type": "guest_conversation",
                "primary_pillar": "LOVE",
                "secondary_pillar": "LOVE",
            }
        )

    with pytest.raises(WebInterfaceError, match="Content class"):
        service.create_episode(
            {
                "guest_name": "Invalid Class",
                "episode_title": "Invalid classification",
                "content_class": "advertisement",
            }
        )

    with pytest.raises(WebInterfaceError, match="Flagship episodes require"):
        service.create_episode(
            {
                "guest_name": "Missing Format",
                "episode_title": "Incomplete flagship classification",
                "content_class": "flagship",
            }
        )


def test_episode_conflict_exposes_latest_safe_version_without_losing_draft(temp_db):
    service = GuestWebService(temp_db.db_path)
    created = service.create_episode(
        {
            "guest_name": "Concurrent Guest",
            "episode_title": "Original Working Title",
            "transcript_text": "Private full transcript content",
            "production_status": "recorded",
        }
    )
    stale_payload = dict(created)
    service.update_episode(
        created["id"],
        {
            "row_version": created["row_version"],
            "episode_title": "Newer Saved Title",
        },
    )

    stale_payload["episode_title"] = "Operator Draft Title"
    with pytest.raises(EpisodeConflictError) as conflict_info:
        service.update_episode(created["id"], stale_payload)

    conflict = conflict_info.value
    assert str(conflict) == "A newer version of this episode was saved while you were editing."
    assert conflict.current["episode_title"] == "Newer Saved Title"
    assert conflict.current["row_version"] == created["row_version"] + 1
    safe_current = service._summarize_episode_for_list(service._normalize_episode_record(conflict.current))
    assert safe_current["transcript_text"] == ""
    assert safe_current["transcript_omitted"] is True


def test_action_queue_payload_keeps_each_workspace_represented_under_large_backlog(temp_db):
    service = GuestWebService(temp_db.db_path)
    for index in range(22):
        service.create_guest(
            {
                "full_name": f"Backlog Guest {index:02d}",
                "email": f"backlog-{index:02d}@example.com",
            }
        )
    service.create_episode(
        {
            "guest_name": "Production Queue Guest",
            "episode_title": "Production Queue Episode",
            "production_status": "recorded",
        }
    )

    queue = service._build_action_queue(limit=18)

    assert queue["total"] == 23
    assert len(queue["items"]) > 18
    assert any(item["domain"] == "episode" for item in queue["items"])


def test_default_action_queue_payload_is_complete(temp_db):
    service = GuestWebService(temp_db.db_path)
    for index in range(24):
        service.create_guest({"full_name": f"Visible Guest {index:02d}"})

    queue = service._build_action_queue()

    assert queue["total"] == 24
    assert len(queue["items"]) == 24
    assert queue["remaining"] == 0


def test_incomplete_information_workflow_updates_latest_application(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Incomplete Applicant", "email": "missing@example.com"})

    application = service.update_guest_application_status(
        guest["id"], "needs_information", reason="Please add a website", actor="producer@example.com"
    )

    assert application["status"] == "needs_information"
    event = service.database.list_audit_events("application", application["id"])[0]
    assert event["actor"] == "producer@example.com"
    assert event["reason"] == "Please add a website"


def test_needs_information_application_waits_on_guest_outside_action_queue(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Waiting Applicant", "email": "waiting@example.com"})

    service.update_guest_application_status(
        guest["id"],
        "needs_information",
        reason="Please complete the personal information form",
        actor="producer@example.com",
    )

    queue = service._build_action_queue()
    payload = service.list_guests(skip_expensive_enrichment=True)
    waiting_guest = next(item for item in payload["guests"] if item["id"] == guest["id"])

    assert all(item["key"] != f"guest:{guest['id']}" for item in queue["items"])
    assert waiting_guest["application_summary"]["status"] == "needs_information"
    assert waiting_guest["application_summary"]["sla_breached"] is False


def test_episode_rejects_guest_identity_mismatch(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Canonical Guest", "email": "canonical@example.com"})

    with pytest.raises(WebInterfaceError, match="must match the linked guest"):
        service.create_episode(
            {
                "guest_id": guest["id"],
                "guest_name": "Different Guest",
                "episode_title": "Mismatched Episode",
            }
        )


def test_web_service_create_guest_updates_existing_match(temp_db):
    """Public and dashboard writes should not create duplicate guests."""
    service = GuestWebService(temp_db.db_path)

    first_guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "background": "First version",
        }
    )
    second_guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "background": "Refined version",
            "profession": "Coach",
        }
    )

    assert first_guest["id"] == second_guest["id"]
    guests = service.list_guests()["guests"]
    assert len(guests) == 1
    assert guests[0]["background"] == "Refined version"
    assert guests[0]["profession"] == "Coach"


def test_web_service_can_update_guest_details_without_resetting_status(temp_db):
    """Dashboard edits should update guest details while preserving decision metadata."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "background": "First version",
        }
    )
    service.update_guest_status(guest["id"], "accepted")

    updated_guest = service.update_guest(
        guest["id"],
        {
            "profession": "Coach",
            "website": "https://jordan.example.com",
            "background": "Updated version",
        },
    )

    assert updated_guest["profession"] == "Coach"
    assert updated_guest["website"] == "https://jordan.example.com"
    assert updated_guest["background"] == "Updated version"
    assert updated_guest["email_status"] == "accepted"


def test_guest_editor_preserves_unedited_application_fields(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "faith": "Contemplative prayer",
            "alignment": "Values honest stories",
            "message": "Boundaries are an act of care",
            "experience": "Two prior podcast appearances",
        }
    )

    updated = service.update_guest(guest["id"], {"row_version": guest["row_version"], "profession": "Coach"})

    assert updated["faith_practice"] == "Contemplative prayer"
    assert updated["beliefs_align"] == "Values honest stories"
    assert updated["message_takeaway"] == "Boundaries are an act of care"
    assert updated["podcast_experience"] == "Two prior podcast appearances"


def test_guest_editor_reports_stale_save_as_a_refreshable_conflict(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    current = temp_db.get_guest_by_id(guest["id"])
    assert current is not None
    current["background"] = "Saved by another operator"
    temp_db.update_guest_by_id(guest["id"], current)

    with pytest.raises(WebInterfaceError, match="changed while you were editing"):
        service.update_guest(guest["id"], {"row_version": guest["row_version"], "profession": "Coach"})


def test_delete_processed_guest_requires_exact_name_confirmation(temp_db):
    """Processed guests should need a typed full-name confirmation before deletion."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Luke Aulin",
            "email": "luke@example.com",
            "background": "Guest profile",
        }
    )
    service.update_guest_status(guest["id"], "accepted")

    with pytest.raises(WebInterfaceError, match='Type "Luke Aulin" to delete this processed guest.'):
        service.delete_guest(guest["id"])

    result = service.delete_guest(guest["id"], confirm_name="Luke Aulin")
    assert result["deleted"] is True
    assert service.database.get_guest_by_id(guest["id"]) is None


def test_delete_unprocessed_guest_still_works_without_typed_confirmation(temp_db):
    """Unprocessed guests can still be deleted without the stronger name gate."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Fresh Guest",
            "email": "fresh@example.com",
        }
    )

    result = service.delete_guest(guest["id"])
    assert result["deleted"] is True
    assert service.database.get_guest_by_id(guest["id"]) is None


def test_delete_interview_requires_exact_label_confirmation(temp_db):
    """Interview deletion should require a typed guest label."""
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "scheduled_for": "2026-04-10 18:00:00",
        }
    )

    with pytest.raises(WebInterfaceError, match='Type "Jordan Rivers" to delete this interview.'):
        service.delete_interview(interview["id"])

    result = service.delete_interview(interview["id"], confirm_label="Jordan Rivers")
    assert result["deleted"] is True
    assert service.database.get_interview_by_id(interview["id"]) is None


def test_delete_episode_requires_exact_label_confirmation(temp_db):
    """Episode deletion should require a typed episode label."""
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Healing Through Honest Conversations",
        }
    )

    with pytest.raises(WebInterfaceError, match='Type "Healing Through Honest Conversations" to delete this episode.'):
        service.delete_episode(episode["id"])

    result = service.delete_episode(episode["id"], confirm_label="Healing Through Honest Conversations")
    assert result["deleted"] is True
    assert service.database.get_episode_by_id(episode["id"]) is None


def test_web_service_can_research_guest_and_store_public_profile_context(monkeypatch, temp_db):
    """Dashboard research should save structured public-profile evidence on the guest."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )

    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_public_web",
        lambda current: {
            "summary": "Public profile research suggests strong conversation angles around healing and leadership.",
            "likely_topics": ["Healing", "Leadership"],
            "timely_signals": ["public profile emphasizes speaking experience"],
            "sources": [{"url": "https://jordan.example.com", "host": "jordan.example.com", "title": "Jordan Rivers"}],
            "updated_at": "2026-04-03T10:00:00Z",
        },
    )

    researched_guest = service.research_guest(guest["id"])

    assert researched_guest["guest_research"]["likely_topics"] == ["Healing", "Leadership"]
    assert researched_guest["guest_research_updated_at"] == "2026-04-03T10:00:00Z"
    assert researched_guest["guest_research"]["research_mode"] == "manual"
    timing = researched_guest["guest_research"]["release_timing_recommendation"]
    assert timing["recommended_windows"]
    first_window = timing["recommended_windows"][0]
    assert set(first_window["matched_signals"]).intersection({"healing", "leadership"})
    assert datetime.fromisoformat(first_window["window_start"]).date() > datetime.now(timezone.utc).date()
    assert timing["basis"].startswith("Saved public-profile topics")
    assert researched_guest["guest_research"]["freshness"]["status"] in {"fresh", "aging", "stale", "unknown"}


def test_guest_research_builds_ranked_future_release_windows():
    timing = build_release_timing_recommendation(
        {
            "summary": "A therapist focused on mental health and healing after trauma.",
            "likely_topics": ["Mental Health", "Healing", "Trauma"],
            "timely_signals": ["public work centers emotional wellbeing"],
        },
        reference=datetime(2026, 8, 31, 12, 0, 0),
    )

    assert timing["status"] == "seasonal_match"
    assert timing["recommended_windows"][0]["month_label"] == "October 2026"
    assert timing["recommended_windows"][0]["window_start"] == "2026-10-01"
    assert timing["recommended_windows"][0]["matched_signals"] == ["healing", "trauma", "mental"]
    assert timing["confidence"] == "high"


def test_legacy_saved_guest_research_gets_non_mutating_release_timing(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({
        "full_name": "Legacy Research Guest",
        "email": "legacy-research@example.com",
    })
    stored_guest = service.database.get_guest_by_id(guest["id"])
    service.database.update_guest_by_id(guest["id"], {
        **stored_guest,
        "guest_research": json.dumps({
            "summary": "A public profile focused on healing and mental health.",
            "likely_topics": ["Healing", "Mental Health"],
            "timely_signals": [],
            "sources": [],
            "updated_at": "2026-08-01T10:00:00Z",
        }),
        "guest_research_updated_at": "2026-08-01T10:00:00Z",
    })

    decorated = next(item for item in service.list_guests()["guests"] if item["id"] == guest["id"])
    stored = service.database.get_guest_by_id(guest["id"])

    assert decorated["guest_research"]["release_timing_recommendation"]["recommended_windows"]
    assert "release_timing_recommendation" not in json.loads(stored["guest_research"])


def test_web_service_research_guest_falls_back_to_comprehensive_search(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Paige Arnof-Fenn",
            "email": "paige@example.com",
            "website": "https://mavensandmoguls.com",
            "profession": "Marketing consultant",
        }
    )
    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_public_web",
        lambda current: (_ for _ in ()).throw(ValueError("403 Forbidden")),
    )
    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_google_search",
        lambda current: {
            "summary": "Comprehensive search found a founder, author, and speaker profile.",
            "likely_topics": ["Business", "Authorship"],
            "timely_signals": ["public profile highlights books or authorship"],
            "sources": [{
                "url": "https://mavensandmoguls.com/about-us/",
                "host": "mavensandmoguls.com",
                "title": "About Paige",
            }],
            "search_fallback": {
                "provider": "openai_web_search",
                "queries": ['"Paige Arnof-Fenn" mavensandmoguls.com'],
                "result_urls": ["https://mavensandmoguls.com/about-us/"],
            },
            "updated_at": "2026-12-22T09:00:00Z",
        },
    )

    researched = service.research_guest(guest["id"])

    assert researched["guest_research"]["cache_status"] == "ready"
    assert researched["guest_research"]["likely_topics"] == ["Business", "Authorship"]
    assert researched["guest_research"]["search_fallback"]["triggered_by"] == "direct_public_web_failed"
    assert researched["guest_research"]["search_fallback"]["direct_error"] == "403 Forbidden"


def test_web_service_can_retry_failed_research_with_search(monkeypatch, temp_db):
    """Failed research should be recoverable via the search-assisted retry path."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://broken.example.com",
        }
    )
    service._persist_guest_research_failure(guest, "403 Forbidden", mode="manual")

    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_google_search",
        lambda current: {
            "summary": "Search-assisted research suggests strong conversation angles around healing and leadership.",
            "likely_topics": ["Healing", "Leadership"],
            "timely_signals": ["public profile emphasizes speaking experience"],
            "sources": [{"url": "https://jordan.example.com", "host": "jordan.example.com", "title": "Jordan Rivers"}],
            "search_fallback": {
                "query_url": "https://www.google.com/search?q=Jordan+Rivers",
                "result_urls": ["https://jordan.example.com"],
            },
            "updated_at": "2026-04-04T10:00:00Z",
        },
    )

    researched_guest = service.retry_guest_research_with_search(guest["id"])

    assert researched_guest["guest_research"]["likely_topics"] == ["Healing", "Leadership"]
    assert researched_guest["guest_research"]["cache_status"] == "ready"
    assert researched_guest["guest_research"]["search_fallback"]["result_urls"] == ["https://jordan.example.com"]


def test_retry_failed_research_with_search_requires_failed_cache(temp_db):
    """Search-assisted retry should only run on guests whose research previously failed."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )

    with pytest.raises(WebInterfaceError, match="only available for guests whose research has already failed"):
        service.retry_guest_research_with_search(guest["id"])


def test_planning_uses_guest_research_as_copilot_context(monkeypatch, temp_db):
    """Planning should attach stored guest research and reuse it in copy suggestions."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )

    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_public_web",
        lambda current: {
            "summary": "Public profile research suggests strong conversation angles around healing and leadership.",
            "likely_topics": ["Healing", "Leadership"],
            "timely_signals": ["public profile emphasizes speaking experience"],
            "sources": [{"url": "https://jordan.example.com", "host": "jordan.example.com", "title": "Jordan Rivers"}],
            "updated_at": "2026-04-03T10:00:00Z",
        },
    )
    service.research_guest(guest["id"])
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Jordan Rivers",
            "category": "Leadership",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()
    episode = next(item for item in planning["episodes"] if item["guest_email"] == "jordan@example.com")

    assert episode["guest_research"]["likely_topics"] == ["Healing", "Leadership"]
    assert "public work in healing, leadership" in episode["copy_assist"]["summary"].lower()


def test_direct_web_openai_clients_use_supported_default_model(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setenv(web_interface.OPENAI_API_KEY_ENV_VAR, "test-key")
    monkeypatch.delenv(web_interface.OPENAI_MODEL_ENV_VAR, raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    assistant = service._get_ai_assistant()
    copilot = service._build_openai_scheduling_copilot()

    assert assistant is not None
    assert copilot is not None
    assert assistant.model == DEFAULT_OPENAI_MODEL
    assert copilot.model == DEFAULT_OPENAI_MODEL


def test_planning_can_attach_openai_scheduling_copilot(monkeypatch, temp_db):
    """Planning recommendations should expose optional OpenAI scheduling copilot evidence."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Healing Through Honest Conversations",
            "topic": "Healing and leadership",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    class StubCopilot:
        def enrich_recommendations(self, recommendations, *, reference, released_history):
            enriched = []
            for item in recommendations:
                enriched_item = dict(item)
                enriched_item["ai_copilot"] = {
                    "model": "gpt-6-luna",
                    "alignment_score": 82,
                    "summary": "Research-backed fit for the current release window.",
                    "why_now": ["guest research supports a timely healing angle"],
                    "watchouts": ["keep the framing grounded and specific"],
                    "monthly_theme": "Renewal after hard seasons",
                    "source_evidence": [{"source": "Guest website", "detail": "Mentions healing and leadership work"}],
                }
                enriched.append(enriched_item)
            return {
                "status": "active",
                "message": "AI copilot enriched the recommendations.",
                "model": "gpt-6-luna",
                "current_month_context": {"month_label": "April 2026", "theme": "Renewal, resurrection, and new life"},
                "recommendations": enriched,
            }

    monkeypatch.setattr(service, "_build_openai_scheduling_copilot", lambda: StubCopilot())

    planning = service.list_planning()
    ai_planning = service.list_planning_ai_copilot()
    recommendation = ai_planning["recommendations"][0]

    assert planning["ai_scheduling_enabled"] is True
    assert "ai_copilot" not in planning["recommendations"][0]
    assert planning["ai_copilot_status"]["status"] == "configured"
    assert ai_planning["ai_scheduling_enabled"] is True
    assert ai_planning["ai_copilot_status"]["status"] == "active"
    assert ai_planning["ai_copilot_status"]["current_month_context"]["theme"] == "Renewal, resurrection, and new life"
    assert recommendation["ai_copilot"]["model"] == "gpt-6-luna"
    assert recommendation["ai_copilot"]["alignment_score"] == 82


def test_planning_ai_copilot_never_researches_or_writes_during_get(monkeypatch, temp_db):
    """Planning AI planning is a read-only projection; missing research is not fetched or persisted."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
            "profession": "Speaker",
            "background": "Jordan helps people heal through honest conversations and resilient leadership.",
            "passionate_topics": "Healing",
        }
    )
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Jordan Rivers",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_public_web",
        lambda current: {
            "summary": "Public profile research suggests strong conversation angles around healing and leadership.",
            "likely_topics": ["Healing", "Leadership"],
            "timely_signals": ["public profile emphasizes speaking experience"],
            "sources": [{"url": "https://jordan.example.com", "host": "jordan.example.com", "title": "Jordan Rivers"}],
            "updated_at": "2026-04-03T10:00:00Z",
        },
    )

    class StubCopilot:
        def enrich_recommendations(self, recommendations, *, reference, released_history):
            assert not recommendations[0].get("guest_research")
            return {
                "status": "active",
                "message": "AI copilot enriched the recommendations.",
                "model": "gpt-6-luna",
                "current_month_context": {"month_label": "April 2026", "theme": "Renewal, resurrection, and new life"},
                "recommendations": recommendations,
            }

    monkeypatch.setattr(service, "_build_openai_scheduling_copilot", lambda: StubCopilot())
    original_guest = service.database.find_existing_guest({"full_name": "", "email": "jordan@example.com"})
    ai_planning = service.list_planning_ai_copilot()
    researched_guest = service.database.get_guest_by_id(original_guest["id"])

    assert ai_planning["ai_copilot_status"]["status"] == "active"
    assert "auto-researched" not in ai_planning["ai_copilot_status"]["message"].lower()
    assert not researched_guest["guest_research"]
    assert researched_guest["row_version"] == original_guest["row_version"]


def test_planning_ai_copilot_does_not_rerun_existing_auto_research(monkeypatch, temp_db):
    """Stored guest research should be reused until the operator manually refreshes it."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )
    stored_research = {
        "summary": "Stored profile evidence around healing and leadership.",
        "likely_topics": ["Healing", "Leadership"],
        "timely_signals": ["public profile emphasizes speaking experience"],
        "sources": [{"url": "https://jordan.example.com", "host": "jordan.example.com", "title": "Jordan Rivers"}],
        "updated_at": "2025-01-01T10:00:00Z",
        "research_mode": "auto",
    }
    service.database.update_guest_by_id(
        guest["id"],
        {
            **service.database.get_guest_by_id(guest["id"]),
            "guest_research": json.dumps(stored_research, ensure_ascii=False),
            "guest_research_updated_at": "2025-01-01T10:00:00Z",
        },
    )
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Jordan Rivers",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    def should_not_run(_current):
        raise AssertionError("Planning should not rerun guest research when cached research already exists.")

    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_public_web",
        should_not_run,
    )

    class StubCopilot:
        def enrich_recommendations(self, recommendations, *, reference, released_history):
            assert recommendations[0]["guest_research"]["research_mode"] == "auto"
            return {
                "status": "active",
                "message": "AI copilot enriched the recommendations.",
                "model": "gpt-6-luna",
                "current_month_context": {"month_label": "April 2026", "theme": "Renewal, resurrection, and new life"},
                "recommendations": recommendations,
            }

    monkeypatch.setattr(service, "_build_openai_scheduling_copilot", lambda: StubCopilot())

    ai_planning = service.list_planning_ai_copilot()

    assert "auto-researched" not in ai_planning["ai_copilot_status"]["message"].lower()


def test_planning_ai_copilot_thin_context_message_explains_candidate_coverage(monkeypatch, temp_db):
    """Thin-context status should explain how much grounded data the AI candidate window had."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Jordan Rivers",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    class ThinContextCopilot:
        def enrich_recommendations(self, recommendations, *, reference, released_history):
            return {
                "status": "thin_context",
                "message": "AI copilot was configured, but the current candidates had too little grounded context to add trustworthy guidance.",
                "model": "gpt-6-luna",
                "current_month_context": {"month_label": "April 2026", "theme": "Renewal, resurrection, and new life"},
                "recommendations": recommendations,
            }

    monkeypatch.setattr(service, "_build_openai_scheduling_copilot", lambda: ThinContextCopilot())

    ai_planning = service.list_planning_ai_copilot()

    assert ai_planning["ai_copilot_status"]["status"] == "thin_context"
    assert "0 of 1 ai candidates had matched guest profile data" in ai_planning["ai_copilot_status"]["message"].lower()
    assert ai_planning["ai_copilot_status"]["diagnostics"]["with_guest_research"] == 0


def test_planning_ai_copilot_can_research_episode_directly_without_guest_match(monkeypatch, temp_db):
    """AI planning should use the episode website directly when no dashboard guest match exists."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Jordan Rivers",
            "website": "https://jordan.example.com",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_public_web",
        lambda current: {
            "summary": "Direct episode research found a healing and leadership profile.",
            "likely_topics": ["Healing", "Leadership"],
            "timely_signals": ["public profile emphasizes speaking experience"],
            "sources": [{"url": "https://jordan.example.com", "host": "jordan.example.com", "title": "Jordan Rivers"}],
            "updated_at": "2026-04-04T10:00:00Z",
        },
    )

    class StubCopilot:
        def enrich_recommendations(self, recommendations, *, reference, released_history):
            assert not recommendations[0].get("guest_research")
            return {
                "status": "active",
                "message": "AI copilot enriched the recommendations.",
                "model": "gpt-6-luna",
                "current_month_context": {"month_label": "April 2026", "theme": "Renewal, resurrection, and new life"},
                "recommendations": recommendations,
            }

    monkeypatch.setattr(service, "_build_openai_scheduling_copilot", lambda: StubCopilot())

    ai_planning = service.list_planning_ai_copilot()

    assert ai_planning["ai_copilot_status"]["status"] == "active"
    assert not ai_planning["recommendations"][0].get("guest_research")
    saved_episode = service.database.get_episode_by_id(ai_planning["recommendations"][0]["id"])
    assert not service._research_payload(saved_episode.get("guest_research"))


def test_openai_scheduling_copilot_builds_grounded_fallback_when_model_returns_no_analyses():
    """Researched candidates should still get cautious copilot guidance when the model returns an empty analysis list."""
    copilot = OpenAISchedulingCopilot(api_key="test", model="gpt-6-luna")

    recommendations = [
        {
            "id": 1,
            "guest_name": "Jordan Rivers",
            "website": "https://jordan.example.com",
            "episode_title": "Jordan Rivers",
            "topic": "",
            "category": "Mental Health",
            "recommended_release_date": "2026-04-08 17:00:00",
            "production_status": "ready",
            "promotion_status": "ready",
            "priority_score": 100,
            "promotion_readiness": {"score": 76, "label": "Nearly ready"},
            "archive_overlap": {"status": "clear", "message": ""},
            "topic_cluster_warning": {"status": "clear", "message": ""},
            "guest_profile_context": None,
            "guest_research": {
                "summary": "Public profile research suggests strong conversation angles around healing and leadership.",
                "likely_topics": ["Healing", "Leadership"],
                "timely_signals": ["public profile emphasizes speaking experience"],
                "sources": [{"title": "Jordan Rivers", "description": "Jordan helps people heal through honest conversations."}],
                "research_mode": "auto_episode",
            },
            "why_now": [],
            "watchouts": [],
        }
    ]

    copilot._call_openai = lambda payload: {"status": "active", "analyses": []}  # type: ignore[method-assign]
    result = copilot.enrich_recommendations(recommendations, reference=pd.Timestamp("2026-04-04").to_pydatetime(), released_history=[])

    assert result["status"] == "active"
    assert "fallback guidance" in result["message"].lower()
    assert result["recommendations"][0]["ai_copilot"]["alignment_score"] >= 58


def test_openai_copilot_preserves_unreviewed_horizon_recommendations():
    copilot = OpenAISchedulingCopilot(api_key="test", model="gpt-6-luna", live_month_signals_enabled=False)
    recommendations = [
        {
            "id": index,
            "guest_name": f"Guest {index}",
            "episode_title": f"Episode {index}",
            "topic": "healing and purpose",
            "recommended_release_date": f"2026-05-{index + 4:02d} 05:00:00",
            "priority_score": 100 - index,
            "production_status": "ready",
            "promotion_status": "ready",
            "why_now": [],
            "watchouts": [],
        }
        for index in range(1, 7)
    ]
    captured = {}

    def fake_call(payload):
        captured["reviewed_ids"] = [item["id"] for item in payload["recommendations"]]
        return {"status": "active", "analyses": []}

    copilot._call_openai = fake_call  # type: ignore[method-assign]
    result = copilot.enrich_recommendations(
        recommendations,
        reference=datetime(2026, 5, 1),
        released_history=[],
    )

    assert captured["reviewed_ids"] == [1, 2, 3, 4]
    assert {item["id"] for item in result["recommendations"]} == {1, 2, 3, 4, 5, 6}


def test_openai_scheduling_copilot_adds_cached_live_month_signals(monkeypatch):
    """The scheduling copilot should merge cached live month headlines into the month context."""
    captured = {}

    class StubResponse:
        text = """
        <rss>
          <channel>
            <item>
              <title>Mental Health Awareness Month inspires communities to expand support</title>
              <link>https://example.com/mental-health-month</link>
            </item>
            <item>
              <title>Caregiving stories lead timely conversations this May</title>
              <link>https://example.com/caregiving-stories</link>
            </item>
          </channel>
        </rss>
        """

        def raise_for_status(self):
            return None

    monkeypatch.setattr(
        "guest_database_manager.openai_scheduling_copilot.requests.get",
        lambda *args, **kwargs: StubResponse(),
    )

    copilot = OpenAISchedulingCopilot(
        api_key="test",
        model="gpt-6-luna",
        live_month_signals_enabled=True,
        live_month_signals_timeout_seconds=2,
        live_month_signals_ttl_seconds=3600,
    )

    def fake_call(payload):
        captured["month_context"] = payload["current_month_context"]
        return {"status": "active", "analyses": []}

    copilot._call_openai = fake_call  # type: ignore[method-assign]
    result = copilot.enrich_recommendations(
        [
            {
                "id": 1,
                "guest_name": "Jordan Rivers",
                "episode_title": "Jordan Rivers",
                "category": "Mental Health",
                "recommended_release_date": "2026-05-05 17:00:00",
                "priority_score": 90,
                "production_status": "ready",
                "promotion_status": "ready",
                "why_now": [],
                "watchouts": [],
                "guest_research": {
                    "summary": "Public profile research suggests strong conversation angles around healing and leadership.",
                    "likely_topics": ["Healing", "Leadership"],
                    "sources": [{"title": "Jordan Rivers", "description": "Jordan helps people heal through honest conversations."}],
                },
            }
        ],
        reference=datetime(2026, 5, 3, 12, 0, 0),
        released_history=[],
    )

    assert result["current_month_context"]["live_signal_status"] == "live"
    assert len(result["current_month_context"]["live_headlines"]) == 2
    assert captured["month_context"]["live_headlines"][0]["title"].startswith("Mental Health Awareness Month")


def test_planning_matches_guest_on_safe_name_variant(temp_db):
    """Planning should attach guest context when the episode name is a safe subset of the stored guest name."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan A Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
            "profession": "Coach",
            "background": "Leadership and healing mentor",
        }
    )
    service.database.update_guest_by_id(
        guest["id"],
        {
            **service.database.get_guest_by_id(guest["id"]),
            "guest_research": json.dumps(
                {
                    "summary": "Stored profile context",
                    "likely_topics": ["Healing"],
                    "updated_at": "2026-04-01T10:00:00Z",
                    "research_mode": "manual",
                    "cache_status": "ready",
                },
                ensure_ascii=False,
            ),
            "guest_research_updated_at": "2026-04-01T10:00:00Z",
        },
    )
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "episode_title": "Jordan Rivers",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()
    episode = next(item for item in planning["recommendations"] if item["guest_name"] == "Jordan A Rivers")

    assert episode["guest_profile_context"]["profession"] == "Coach"
    assert episode["guest_research"]["likely_topics"] == ["Healing"]


def test_planning_does_not_relabel_guest_when_short_name_matches_other_guests_prefix(temp_db):
    """A two-token name must not inherit a longer, different surname identity."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "John Graham Harper",
            "email": "harper@example.com",
            "website": "https://lumaflex.example.com",
            "profession": "Founder",
        }
    )
    created = service.create_episode(
        {
            "guest_name": "John Graham",
            "guest_email": "john@releasepanic.example.com",
            "website": "https://releasepanic.example.com",
            "episode_title": "Releasing Panic Attacks and Anxiety for Good with John Graham",
            "release_date": "2025-11-19",
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
        }
    )

    planning = service.list_planning(force_refresh=True)
    episode = next(item for item in planning["episodes"] if item["id"] == created["id"])

    assert service._name_match_score("John Graham", "John Graham Harper") == 0
    assert episode["guest_name"] == "John Graham"
    assert episode["guest_profile_context"] is None
    assert episode["guest_research"] is None


def test_episode_monthly_angle_review_state_is_persisted(temp_db):
    """Pinned or rejected monthly-angle decisions should persist on the episode record."""
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "episode_title": "Jordan Rivers",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    updated = service.update_episode(
        episode["id"],
        {
            "ai_monthly_angle_state": "pinned",
            "ai_monthly_angle_theme": "Renewal after hard seasons",
        },
    )

    assert updated["ai_monthly_angle_state"] == "pinned"
    assert updated["ai_monthly_angle_theme"] == "Renewal after hard seasons"


def test_planning_keeps_ambiguous_name_matches_out_of_recommendations(temp_db):
    """Planning should not recommend a name-only episode when multiple guests match equally well."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Jordan A Rivers",
            "email": "jordan1@example.com",
            "website": "https://jordan-one.example.com",
        }
    )
    service.create_guest(
        {
            "full_name": "Jordan B Rivers",
            "email": "jordan2@example.com",
            "website": "https://jordan-two.example.com",
        }
    )
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "episode_title": "Jordan Rivers",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()
    assert planning["recommendations"] == []


def test_planning_does_not_rewrite_distinct_title_case_guest_names(temp_db):
    """Capital letters must not disappear before guest identity matching."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "E2E Visual Guest",
            "email": "visual@example.com",
        }
    )
    created = service.create_episode(
        {
            "guest_name": "E2E Episode Guest",
            "guest_email": "episode@example.com",
            "episode_title": "A conversation with E2E Episode Guest",
        }
    )

    planning = service.list_planning(force_refresh=True)
    episode = next(item for item in planning["episodes"] if item["id"] == created["id"])

    assert episode["guest_name"] == "E2E Episode Guest"


def test_bulk_research_guests_skips_cached_and_missing_profiles(monkeypatch, temp_db):
    """Bulk guest research should only process guests who still need it and have usable profile hints."""
    service = GuestWebService(temp_db.db_path)
    cached_guest = service.create_guest(
        {
            "full_name": "Cached Guest",
            "email": "cached@example.com",
            "website": "https://cached.example.com",
        }
    )
    service.create_guest(
        {
            "full_name": "Missing Profile Guest",
            "email": "missing@example.com",
        }
    )
    needs_research_guest = service.create_guest(
        {
            "full_name": "Needs Research Guest",
            "email": "needs@example.com",
            "website": "https://needs.example.com",
        }
    )
    service.database.update_guest_by_id(
        cached_guest["id"],
        {
            **service.database.get_guest_by_id(cached_guest["id"]),
            "guest_research": json.dumps({"summary": "Stored", "updated_at": "2026-04-01T10:00:00Z", "research_mode": "manual"}, ensure_ascii=False),
            "guest_research_updated_at": "2026-04-01T10:00:00Z",
        },
    )

    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_public_web",
        lambda current: {
            "summary": f"Research for {str(current.get('full_name') or '').strip()}",
            "likely_topics": ["Healing"],
            "timely_signals": [],
            "sources": [{"url": str(current.get("website") or "").strip(), "host": "example.com", "title": str(current.get("full_name") or "").strip()}],
            "updated_at": "2026-04-03T10:00:00Z",
        },
    )

    result = service.bulk_research_guests(limit=10)
    refreshed_needs_research = service.database.get_guest_by_id(needs_research_guest["id"])

    assert result["researched"] == 1
    assert result["skipped_cached"] >= 1
    assert result["skipped_missing_profile"] >= 1
    assert result["remaining_eligible"] == 0
    assert json.loads(refreshed_needs_research["guest_research"])["research_mode"] == "manual"


def test_bulk_research_guests_caches_failures_and_skips_them_later(monkeypatch, temp_db):
    """Bulk research should cache repeated failures so later runs do not retry the same guest."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Broken Profile Guest",
            "email": "broken@example.com",
            "website": "https://broken.example.com",
        }
    )

    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_public_web",
        lambda current: (_ for _ in ()).throw(ValueError("403 Forbidden")),
    )
    monkeypatch.setattr(
        "guest_database_manager.web_interface.research_guest_from_google_search",
        lambda current: (_ for _ in ()).throw(ValueError("Search returned no readable profile links.")),
    )

    first_result = service.bulk_research_guests(limit=10)
    stored_guest = service.database.get_guest_by_id(guest["id"])
    second_result = service.bulk_research_guests(limit=10)

    assert first_result["researched"] == 0
    assert "403 forbidden" in first_result["errors"][0].lower()
    assert "search fallback" in first_result["errors"][0].lower()
    assert json.loads(stored_guest["guest_research"])["cache_status"] == "failed"
    assert second_result["skipped_failed"] >= 1
    assert second_result["remaining_eligible"] == 0


def test_web_service_create_guest_preserves_existing_source_label(temp_db):
    """Dashboard writes should not replace an existing guest's original source label."""
    service = GuestWebService(temp_db.db_path)

    first_guest_id, _ = temp_db.upsert_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "background": "First version",
            "original_file_name": "legacy-import.xlsx",
            "original_data": '{"source":"legacy"}',
            "is_processed": False,
        }
    )
    second_guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "background": "Refined version",
        }
    )

    assert first_guest_id == second_guest["id"]
    guest = service.list_guests()["guests"][0]
    assert guest["original_file_name"] == "legacy-import.xlsx"


def test_web_service_can_create_public_intake_submission(temp_db):
    """The public intake flow should write a guest with website-specific source metadata."""
    service = GuestWebService(temp_db.db_path)

    created_guest = service.create_intake_submission(
        {
            "application_role": "self",
            "self_attestation": "yes",
            "full_name": "Amara Stone",
            "email": "amara@example.com",
            "website": "https://amarastone.example",
            "background": "I am a speaker and advocate whose work focuses on healing, resilience, and community storytelling.",
            "profession": "I work as a coach and facilitator after years of leading programs centered on recovery and growth.",
            "motivation": "I am motivated by helping people find language, support, and hope during the seasons that test them most.",
            "life_experiences": "Grief, recovery, and rebuilding community after loss taught me to value honesty, patience, and shared healing.",
            "core_values": "Compassion, courage, curiosity, and integrity guide how I support others and share my own story.",
            "alignment": "Yes — I believe honest, reflective conversations can help people feel seen and less alone.",
            "passionate_topics": "I love discussing healing, resilience, faith, emotional honesty, and what it takes to rebuild after hard seasons.",
            "message": "I want listeners to remember that healing is possible, honesty is powerful, and small consistent steps can change a life.",
            "experience": "I have spoken on podcasts, live panels, and community events where I share my story and practical lessons from it.",
            "additional_info": "I care deeply about meaningful conversations that leave people encouraged, grounded, and more hopeful than before.",
        }
    )

    assert created_guest["original_file_name"] == INTAKE_SOURCE_NAME
    assert created_guest["email_status"] is None


def test_public_intake_submission_does_not_inherit_previous_acceptance(temp_db):
    """A fresh website intake should not silently inherit accepted status from an older reviewed guest."""
    service = GuestWebService(temp_db.db_path)
    original = service.create_guest(
        {
            "full_name": "Amar Dhall",
            "email": "amar@example.com",
            "website": "https://example.com",
        }
    )
    service.update_guest_status(original["id"], "accepted")

    created_guest = service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "full_name": "Amar Dhall",
            "email": "amar@example.com",
            "website": "https://example.com",
            "profession": "Author",
            "background": "I help people rebuild their confidence after hard seasons and major life transitions.",
            "passionate_topics": "Healing",
            "message": "Hope",
            "experience": "Yes - I have joined a few meaningful podcast conversations before.",
            "additional_info": "I would love to share practical hope and emotional resilience with your audience.",
            "social_handles": "Instagram: @amardhall",
            "has_social_media": "yes",
        }
    )

    assert created_guest["id"] == original["id"]
    # Re-applying must preserve an existing acceptance/booking eligibility and
    # append a new application instead of clearing the decision projection.
    assert created_guest["email_status"] == "accepted"
    assert created_guest["is_processed"] is False
    assert len(service.database.list_guest_applications(original["id"])) == 2

    original_after = service.database.get_guest_by_id(original["id"])
    assert original_after["email_status"] == "accepted"
    assert original_after["is_processed"] == 0


def test_public_intake_requires_self_attestation(temp_db):
    """Guests should explicitly confirm they are applying for themselves."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="confirm that you are the guest applying for yourself"):
        service.create_intake_submission(
            {
                "application_role": "self",
                "full_name": "Amara Stone",
                "email": "amara@example.com",
                "profession": "Author",
                "background": "I help people find hope and clarity after major life transitions and hard seasons.",
                "passionate_topics": "Healing",
                "message": "Hope",
                "experience": "Yes - I have joined a few meaningful podcast conversations before.",
                "additional_info": "I would love to encourage your audience with honest, grounded hope.",
                "social_handles": "Instagram: @amarastone",
            }
        )


def test_public_intake_requires_an_explicit_self_application_role(temp_db):
    """Direct requests cannot bypass guest ownership by omitting the application role."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="choose whether you are applying"):
        service.create_intake_submission({"full_name": "Amara Stone", "email": "amara@example.com"})


def test_public_intake_requires_server_side_required_answers(temp_db):
    """Direct requests cannot omit fields that the browser marks as required."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="required field: motivation"):
        service.create_intake_submission(
            {
                "application_role": "self",
                "self_attestation": "yes",
                "full_name": "Amara Stone",
                "email": "amara@example.com",
                "website": "https://amarastone.example",
                "background": "I am a speaker and advocate whose work focuses on healing, resilience, and community storytelling.",
                "profession": "Coach",
            }
        )


@pytest.mark.parametrize(
    "field_name",
    (
        "full_name",
        "email",
        "background",
        "profession",
        "motivation",
        "life_experiences",
        "core_values",
        "alignment",
        "passionate_topics",
        "message",
    ),
)
def test_public_intake_rejects_whitespace_only_required_answers(temp_db, field_name):
    """Whitespace must not bypass any required editorial or contact question."""
    service = GuestWebService(temp_db.db_path)
    payload = {
        **SELF_INTAKE_DEFAULTS,
        "full_name": "Whitespace Guest",
        "email": "whitespace@example.com",
        "background": "I am a writer and facilitator shaped by recovery, community care, and honest conversations.",
        "profession": "Writer",
        "passionate_topics": "Healing",
        "message": "Hope",
        field_name: "   \n\t  ",
    }

    expected_field = field_name.replace("_", " ")
    with pytest.raises(WebInterfaceError, match=rf"required field: {expected_field}"):
        service.create_intake_submission(payload)


def test_public_intake_requires_email_server_side(temp_db):
    """Direct requests cannot bypass the browser's required email field."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="required field: email"):
        service.create_intake_submission(
            {
                **SELF_INTAKE_DEFAULTS,
                "full_name": "Amara Stone",
                "background": "I am a speaker and advocate whose work focuses on healing, resilience, and community storytelling.",
                "profession": "Coach",
                "passionate_topics": "Healing",
                "message": "Hope",
            }
        )


def test_public_intake_rejects_shared_email_used_for_other_guest(temp_db):
    """A guest should not be able to submit using an email already tied to another name."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest({"full_name": "Agency Client One", "email": "shared@example.com"})

    with pytest.raises(WebInterfaceError, match="own personal or professional email address"):
        service.create_intake_submission(
            {
                "application_role": "self",
                "self_attestation": "yes",
                "full_name": "Agency Client Two",
                "email": "shared@example.com",
                "profession": "Coach",
                "background": "I work with people rebuilding their confidence after grief, burnout, and identity loss.",
                "passionate_topics": "Resilience",
                "message": "Healing",
                "experience": "Yes - I have spoken on a few podcasts and community events before.",
                "additional_info": "I would love to share a grounded message of resilience and hope.",
                "social_handles": "Instagram: @clienttwo",
            }
        )


def test_agency_referral_sends_personal_application_link(monkeypatch, temp_db):
    """Agency submissions should trigger a guest-owned intake invitation instead of a full intake approval flow."""

    sent = {}

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_personal_application_request_email(self, guest_name, to_email, intake_url, agency_name="", idempotency_key=""):
            sent["guest_name"] = guest_name
            sent["to_email"] = to_email
            sent["intake_url"] = intake_url
            sent["agency_name"] = agency_name
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    created_guest = service.create_intake_submission(
        {
            "application_role": "on_behalf",
            "agency_name": "Bright Talent Agency",
            "agency_email": "hello@brighttalent.example",
            "represented_guest_name": "Amar Dhall",
            "represented_guest_email": "amar@example.com",
        }
    )

    assert created_guest["original_file_name"] == AGENCY_REFERRAL_SOURCE_NAME
    assert created_guest["submission_mode"] == "agency_referral"
    with temp_db._connect() as conn:
        queued = conn.execute(
            "SELECT sent_to, subject, body FROM email_outbox ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert queued[0] == "amar@example.com"
    assert "personal Mirror Talk guest application" in queued[1]
    assert "Bright Talent Agency" in queued[2]
    assert "full_name=" not in queued[2]
    assert "email=amar" not in queued[2]
    with temp_db._connect() as conn:
        contacts = conn.execute(
            "SELECT COUNT(*) FROM guest_communication_contacts WHERE email = ?",
            ("hello@brighttalent.example",),
        ).fetchone()[0]
    assert contacts == 0


def test_agency_referral_rejects_malformed_optional_agency_email(temp_db):
    """An optional representative email must still be usable when supplied."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="valid agency email address"):
        service.create_intake_submission(
            {
                "application_role": "on_behalf",
                "agency_name": "Bright Talent Agency",
                "agency_email": "not-an-email",
                "represented_guest_name": "Amar Dhall",
                "represented_guest_email": "amar@example.com",
            }
        )


def test_public_intake_link_reuses_booking_domain_when_public_url_missing(monkeypatch):
    """Agency referral links should fall back to the hosted intake route, not the marketing page."""
    monkeypatch.delenv(PUBLIC_INTAKE_URL_ENV_VAR, raising=False)
    monkeypatch.setenv(BOOKING_BASE_URL_ENV_VAR, "https://mirror.example.com/book")

    url = GuestWebService._public_intake_link("Dhruva Gulur", "dhruva@dhruvamd.com")

    assert url == "https://mirror.example.com/intake"
    assert "Dhruva" not in url
    assert "dhruva" not in url.lower()


def test_list_guests_exposes_agency_submission_meta(monkeypatch, temp_db):
    """Dashboard payload should surface structured agency referral context."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_personal_application_request_email(self, guest_name, to_email, intake_url, agency_name="", idempotency_key=""):
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    service.create_intake_submission(
        {
            "application_role": "on_behalf",
            "agency_name": "Bright Talent Agency",
            "agency_email": "hello@brighttalent.example",
            "represented_guest_name": "Amar Dhall",
            "represented_guest_email": "amar@example.com",
        }
    )

    payload = service.list_guests()
    guest = next(item for item in payload["guests"] if item["full_name"] == "Amar Dhall")

    assert guest["submission_meta"] == {
        "mode": "agency_referral",
        "label": "Agency referral",
        "guest_name": "Amar Dhall",
        "guest_email": "amar@example.com",
        "agency_name": "Bright Talent Agency",
        "agency_email": "hello@brighttalent.example",
        "personal_application_required": True,
        "personal_application_status": "Awaiting the guest's own application.",
    }


def test_resend_guest_personal_application_email(monkeypatch, temp_db):
    """Agency referrals should support resending the guest-owned application link from the dashboard."""
    sent = {}

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_personal_application_request_email(self, guest_name, to_email, intake_url, agency_name="", idempotency_key=""):
            sent["guest_name"] = guest_name
            sent["to_email"] = to_email
            sent["intake_url"] = intake_url
            sent["agency_name"] = agency_name
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")
    monkeypatch.setenv(PUBLIC_INTAKE_URL_ENV_VAR, "https://guest-processing-production.up.railway.app/intake")

    service = GuestWebService(temp_db.db_path)
    created_guest = service.create_intake_submission(
        {
            "application_role": "on_behalf",
            "agency_name": "Kay Villanueva",
            "agency_email": "kay@example.com",
            "represented_guest_name": "Dhruva Gulur",
            "represented_guest_email": "dhruva@dhruvamd.com",
        }
    )
    sent.clear()

    resent_guest = service.resend_guest_personal_application_email(created_guest["id"])

    assert resent_guest["id"] == created_guest["id"]
    with temp_db._connect() as conn:
        queued = conn.execute(
            "SELECT sent_to, body FROM email_outbox ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert queued[0] == "dhruva@dhruvamd.com"
    assert "Kay Villanueva" in queued[1]
    assert "https://guest-processing-production.up.railway.app/intake" in queued[1]
    assert "dhruva@dhruvamd.com&" not in queued[1]
    assert "full_name=" not in queued[1]


def test_resend_guest_personal_application_email_requires_agency_referral(monkeypatch, temp_db):
    """The resend action should not appear as a generic email sender for normal guests."""
    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amara Stone", "email": "amara@example.com"})

    with pytest.raises(WebInterfaceError, match="not created through an agency referral"):
        service.resend_guest_personal_application_email(guest["id"])


def test_resend_guest_booking_link(monkeypatch, temp_db):
    """Accepted guests should support resending their personal booking link from the dashboard."""
    sent = {}

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_booking_link_email(self, guest_name, to_email, booking_url, idempotency_key=""):
            sent["guest_name"] = guest_name
            sent["to_email"] = to_email
            sent["booking_url"] = booking_url
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")
    monkeypatch.setenv(BOOKING_BASE_URL_ENV_VAR, "https://guest-processing-production.up.railway.app/book")

    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "David Strickel", "email": "david@example.com"})
    service.update_guest_status(guest["id"], "accepted")

    resent_guest = service.resend_guest_booking_link(guest["id"])

    assert resent_guest["id"] == guest["id"]
    with temp_db._connect() as conn:
        queued = conn.execute(
            "SELECT sent_to, body FROM email_outbox ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert queued[0] == "david@example.com"
    assert "https://guest-processing-production.up.railway.app/book?token=" in queued[1]


def test_resend_guest_booking_link_requires_accepted_status(monkeypatch, temp_db):
    """The resend booking action should stay tied to accepted guests only."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Lina Harrow", "email": "lina@example.com"})

    with pytest.raises(WebInterfaceError, match="Only accepted guests"):
        service.resend_guest_booking_link(guest["id"])


def test_list_guests_exposes_self_submission_meta(temp_db):
    """Dashboard payload should show direct self-application context."""
    service = GuestWebService(temp_db.db_path)
    service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "application_role": "self",
            "self_attestation": "yes",
            "full_name": "Amara Stone",
            "email": "amara@example.com",
            "profession": "Author",
            "background": "I help people find hope and clarity after major life transitions and hard seasons.",
            "passionate_topics": "Healing",
            "message": "Hope",
            "experience": "Yes - I have joined a few meaningful podcast conversations before.",
            "additional_info": "I would love to encourage your audience with honest, grounded hope.",
            "social_handles": "Instagram: @amarastone",
        }
    )

    payload = service.list_guests()
    guest = next(item for item in payload["guests"] if item["full_name"] == "Amara Stone")

    assert guest["submission_meta"] == {
        "mode": "self_application",
        "label": "Self application",
        "guest_name": "Amara Stone",
        "guest_email": "amara@example.com",
        "agency_name": "",
        "agency_email": "",
        "personal_application_required": True,
        "personal_application_status": "Confirmed by the guest.",
    }


def test_list_guests_exposes_compact_planning_summary(temp_db):
    """Dashboard payload should include lightweight planning context for linked guests."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )
    episode = service.create_episode(
        {
            "guest_id": guest["id"],
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "website": "https://jordan.example.com",
            "episode_title": "Healing Through Honest Conversations",
            "release_date": "2099-05-12 17:00:00",
            "release_status": "scheduled",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    payload = service.list_guests()
    saved_guest = next(item for item in payload["guests"] if item["id"] == guest["id"])

    assert saved_guest["planning_summary"] == {
        "episode_count": 1,
        "open_count": 1,
        "scheduled_count": 1,
        "featured_episode_id": episode["id"],
        "featured_title": "Healing Through Honest Conversations",
        "featured_release_status": "scheduled",
        "featured_production_status": "ready",
        "featured_release_date": "2099-05-12 17:00:00",
        "next_scheduled_release_date": "2099-05-12 17:00:00",
        "summary_label": "1 linked episode · 1 scheduled · 1 still active in planning",
    }


def test_list_guests_treats_interviewed_guest_as_processed_in_dashboard(temp_db):
    """Dashboard should not keep already-interviewed guests in the unprocessed bucket."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
        }
    )
    service.create_interview(
        {
            "guest_id": guest["id"],
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Jordan Rivers and Tobi Ojekunle",
            "scheduled_for": "2026-03-01 19:00:00",
            "timezone": "Europe/Berlin",
            "status": "scheduled",
        }
    )

    payload = service.list_guests()
    saved_guest = next(item for item in payload["guests"] if item["id"] == guest["id"])

    assert saved_guest["dashboard_processed"] is True
    assert saved_guest["dashboard_status"] == "interviewed"
    assert payload["stats"]["processed"] == 1
    assert payload["stats"]["unprocessed"] == 0


def test_create_interview_creates_dashboard_guest_when_missing(temp_db):
    """Operations interviews without a guest record should create a lightweight dashboard guest automatically."""
    service = GuestWebService(temp_db.db_path)

    interview = service.create_interview(
        {
            "guest_name": "Bishop Foreman",
            "guest_email": "bishop@example.com",
            "title": "Bishop Foreman and Tobi Ojekunle",
            "scheduled_for": "2026-06-11T18:00:00+00:00",
            "timezone": "Europe/Berlin",
            "status": "scheduled",
        }
    )

    payload = service.list_guests()
    dashboard_guest = next(item for item in payload["guests"] if item["full_name"] == "Bishop Foreman")

    assert interview["guest_id"] == dashboard_guest["id"]
    assert dashboard_guest["email"] == "bishop@example.com"
    assert dashboard_guest["original_file_name"] == "Interview Operations Entry"


def test_google_calendar_sync_creates_dashboard_guest_when_missing(monkeypatch, temp_db):
    """Calendar-synced interviews should also surface as dashboard guests when no guest row exists yet."""
    service = GuestWebService(temp_db.db_path)

    class StubCalendarClient:
        def list_upcoming_events(self, **kwargs):
            return [{"id": "evt_123"}]

        def normalize_event(self, _event):
            return {
                "guest_name": "Calendar Guest",
                "guest_email": "calendar@example.com",
                "calendar_event_id": "evt_123",
                "calendar_source": "google_calendar",
                "title": "Calendar Guest and Tobi Ojekunle",
                "scheduled_for": "2026-06-18T18:00:00+00:00",
                "timezone": "Europe/Berlin",
                "status": "scheduled",
                "confirmation_status": "pending",
                "reminder_status": "not_scheduled",
            }

    monkeypatch.setattr(service, "_build_google_calendar_client", lambda: StubCalendarClient())

    result = service.sync_google_calendar_interviews()
    applied = service.apply_calendar_reconciliation_proposals([result["proposals"][0]["id"]])
    payload = service.list_guests()
    dashboard_guest = next(item for item in payload["guests"] if item["full_name"] == "Calendar Guest")

    assert result["count"] == 1
    assert applied["interviews"][0]["guest_id"] == dashboard_guest["id"]
    assert dashboard_guest["email"] == "calendar@example.com"


def test_list_guests_flags_shared_identity_patterns(temp_db):
    """Dashboard review assist should flag reused email and shared website domains across different names."""
    service = GuestWebService(temp_db.db_path)
    temp_db.insert_guest(
        {
            "full_name": "Agency Client One",
            "email": "shared@example.com",
            "website": "https://shared-domain.example.com",
            "background": "A grounded and thoughtful story about healing after burnout.",
            "profession": "Coach",
            "passionate_topics": "Healing",
            "message": "Hope",
        }
    )
    temp_db.insert_guest(
        {
            "full_name": "Agency Client Two",
            "email": "shared@example.com",
            "website": "https://shared-domain.example.com/about",
            "background": "A grounded and thoughtful story about resilience after loss.",
            "profession": "Speaker",
            "passionate_topics": "Resilience",
            "message": "Faith",
        }
    )

    payload = service.list_guests()
    guest = next(item for item in payload["guests"] if item["full_name"] == "Agency Client Two")

    assert "Agency Client One" in guest["decision_support"]["identity_flags"]["email_conflicts"]
    assert "Agency Client One" in guest["decision_support"]["identity_flags"]["host_conflicts"]
    cautions = " ".join(guest["decision_support"]["cautions"]).lower()
    assert "same email appears" in cautions


def test_public_intake_submission_sends_confirmation_email_when_configured(monkeypatch, temp_db):
    """Public intake should send a best-effort confirmation email when hosted email is configured."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_intake_confirmation_email(self, guest_name, to_email, intake_submission=None, idempotency_key=""):
            assert guest_name == "Amara Stone"
            assert to_email == "amara@example.com"
            assert intake_submission["full_name"] == "Amara Stone"
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    created_guest = service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "full_name": "Amara Stone",
            "email": "amara@example.com",
            "background": "I am a speaker and advocate whose work focuses on healing, resilience, and community storytelling.",
            "profession": "Coach",
            "passionate_topics": "Healing",
            "message": "Hope",
            "additional_info": "I care deeply about meaningful conversations that leave people encouraged and grounded.",
        }
    )

    assert created_guest["original_file_name"] == INTAKE_SOURCE_NAME


def test_intake_confirmation_email_attaches_a_pdf_copy_of_answers(monkeypatch):
    """Applicants should receive a readable copy of the answers they submitted."""
    from guest_database_manager.email_manager import EmailManager

    captured = {}
    manager = EmailManager()

    def fake_send_email(to_email, subject, body, attachments=None, idempotency_key=""):
        captured["to_email"] = to_email
        captured["attachments"] = attachments or []
        return True

    monkeypatch.setattr(manager, "send_email", fake_send_email)
    sent = manager.send_intake_confirmation_email(
        "Amara Stone",
        "amara@example.com",
        intake_submission={
            "full_name": "Amara Stone",
            "email": "amara@example.com",
            "original_data": json.dumps(
                {
                    "full_name": "Amara Stone",
                    "email": "amara@example.com",
                    "background": "I help people build resilient communities through honest storytelling.",
                    "profession": "Community coach",
                    "alignment_choice": "Yes",
                    "alignment_detail": "My work makes room for healing, reflection, and connection.",
                    "message": "Hope can be practised together.",
                }
            ),
        },
    )

    assert sent is True
    assert captured["to_email"] == "amara@example.com"
    assert len(captured["attachments"]) == 1
    attachment = captured["attachments"][0]
    assert attachment["filename"] == "mirror-talk-application.pdf"
    assert bytes(attachment["content"]).startswith(b"%PDF-")
    assert len(bytes(attachment["content"])) > 1_000


def test_public_intake_submission_ignores_confirmation_email_failures(monkeypatch, temp_db):
    """Confirmation email failures should not block the intake submission itself."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_intake_confirmation_email(self, guest_name, to_email, intake_submission=None, idempotency_key=""):
            raise RuntimeError("delivery failed")

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    created_guest = service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "full_name": "Amara Stone",
            "email": "amara@example.com",
            "background": "I am a speaker and advocate whose work focuses on healing, resilience, and community storytelling.",
            "profession": "Coach",
            "passionate_topics": "Healing",
            "message": "Hope",
            "additional_info": "I care deeply about meaningful conversations that leave people encouraged and grounded.",
        }
    )

    assert created_guest["full_name"] == "Amara Stone"


def test_public_intake_validation_allows_concise_profession_answer(temp_db):
    """Profession answers should not require an essay to pass the intake checks."""
    service = GuestWebService(temp_db.db_path)

    created_guest = service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "full_name": "Amara Stone",
            "email": "amara@example.com",
            "website": "www.amarastone.com",
            "background": "I am a speaker and advocate whose work focuses on healing, resilience, and community storytelling.",
            "profession": "Trauma-informed coach and speaker.",
            "passionate_topics": "I love discussing healing, resilience, faith, emotional honesty, and what it takes to rebuild after hard seasons.",
            "message": "I want listeners to remember that healing is possible, honesty is powerful, and small consistent steps can change a life.",
            "experience": "I have spoken on podcasts and community panels about resilience, leadership, and emotional healing.",
            "additional_info": "I care deeply about meaningful conversations that leave people encouraged and grounded.",
        }
    )

    assert created_guest["website"] == "https://www.amarastone.com"


def test_public_intake_validation_allows_one_word_profession_answer(temp_db):
    """Very normal one-word profession answers should not be rejected."""
    service = GuestWebService(temp_db.db_path)

    created_guest = service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "full_name": "Jordan Hale",
            "email": "jordan@example.com",
            "background": "I am a storyteller and coach who helps people rebuild confidence after difficult seasons of life.",
            "profession": "Author",
            "passionate_topics": "I care about healing, courage, resilience, emotional honesty, and the power of meaningful conversations.",
            "message": "I want listeners to leave with more hope, more honesty, and more trust in their ability to begin again.",
            "additional_info": "I would love to contribute a grounded and thoughtful conversation to Mirror Talk.",
        }
    )

    assert created_guest["profession"] == "Author"


def test_public_intake_validation_allows_one_word_passionate_topics_answer(temp_db):
    """One-word passionate topics answers can still be perfectly valid."""
    service = GuestWebService(temp_db.db_path)

    created_guest = service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "full_name": "Amina Lane",
            "email": "amina@example.com",
            "background": "I am a coach and storyteller who helps people rebuild confidence after painful seasons of life.",
            "profession": "Coach",
            "passionate_topics": "God",
            "message": "I want listeners to leave with more hope, honesty, and courage for their own journey.",
            "additional_info": "I would love to contribute a grounded and meaningful conversation to Mirror Talk.",
        }
    )

    assert created_guest["passionate_topics"] == "God"


def test_public_intake_validation_allows_one_word_message_answer(temp_db):
    """One-word takeaways can still be meaningful and should not be rejected."""
    service = GuestWebService(temp_db.db_path)

    created_guest = service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "full_name": "Amina Lane",
            "email": "amina@example.com",
            "background": "I am a coach and storyteller who helps people rebuild confidence after painful seasons of life.",
            "profession": "Coach",
            "passionate_topics": "Healing",
            "message": "Hope",
            "additional_info": "I would love to contribute a grounded and meaningful conversation to Mirror Talk.",
        }
    )

    assert created_guest["message_takeaway"] == "Hope"


@pytest.mark.parametrize(
    "website",
    (
        "javascript:alert(1)",
        "mailto:guest@example.com",
        "https://user:password@example.com/profile",
        "not-a-public-host",
    ),
)
def test_public_intake_rejects_unsafe_or_malformed_profile_urls(temp_db, website):
    """Optional profile links must be safe to render later in staff tools."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="valid public website or profile link"):
        service.create_intake_submission(
            {
                **SELF_INTAKE_DEFAULTS,
                "full_name": "Safe Link Guest",
                "email": "safe-link@example.com",
                "website": website,
                "background": "I am a writer and facilitator shaped by recovery, community care, and honest conversations.",
                "profession": "Writer",
                "passionate_topics": "Healing",
                "message": "Hope",
            }
        )


def test_public_intake_rejects_structured_values_in_text_fields(temp_db):
    """Unexpected nested JSON must not be stringified into stored guest data."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="plain text for: core values"):
        service.create_intake_submission(
            {
                **SELF_INTAKE_DEFAULTS,
                "full_name": "Nested Payload Guest",
                "email": "nested@example.com",
                "background": "I am a writer and facilitator shaped by recovery, community care, and honest conversations.",
                "profession": "Writer",
                "core_values": {"value": "hope"},
                "passionate_topics": "Healing",
                "message": "Hope",
            }
        )


def test_public_intake_rejects_excessively_long_individual_answers(temp_db):
    """Bounded fields protect storage without imposing hidden minimums on optional answers."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="Please shorten: motivation"):
        service.create_intake_submission(
            {
                **SELF_INTAKE_DEFAULTS,
                "full_name": "Long Answer Guest",
                "email": "long-answer@example.com",
                "background": "I am a writer and facilitator shaped by recovery, community care, and honest conversations.",
                "profession": "Writer",
                "motivation": "x" * 10_001,
                "passionate_topics": "Healing",
                "message": "Hope",
            }
        )


@pytest.mark.parametrize("email", ("guest@localhost", "guest @example.com", "guest@@example.com", "@example.com"))
def test_public_intake_rejects_malformed_email_addresses(temp_db, email):
    """Server validation must stay close to the browser so follow-up addresses are usable."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="valid email address"):
        service.create_intake_submission(
            {
                **SELF_INTAKE_DEFAULTS,
                "full_name": "Email Validation Guest",
                "email": email,
                "background": "I am a writer and facilitator shaped by recovery, community care, and honest conversations.",
                "profession": "Writer",
                "passionate_topics": "Healing",
                "message": "Hope",
            }
        )


def test_public_intake_request_accepts_configured_token():
    """Public intake should still accept explicit API-token requests."""
    handler = GuestWebRequestHandler.__new__(GuestWebRequestHandler)
    handler.headers = {"X-Api-Token": "secret-token"}

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv(API_TOKEN_ENV_VAR, "secret-token")
        assert handler._is_authorized_request() is True


def test_public_intake_request_accepts_known_origin_without_token():
    """Public intake should trust the approved website origin even when a token is configured."""
    handler = GuestWebRequestHandler.__new__(GuestWebRequestHandler)
    handler.headers = {"Origin": "https://mirrortalkpodcast.com"}
    handler.server = type("Server", (), {"server_port": 8000})()

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv(API_TOKEN_ENV_VAR, "secret-token")
        assert handler._is_authorized_request() is True


def test_public_intake_request_accepts_live_service_origin_without_token():
    """Public intake should trust submissions that originate from the live intake service itself."""
    handler = GuestWebRequestHandler.__new__(GuestWebRequestHandler)
    handler.headers = {
        "Origin": "https://guest-processing-production.up.railway.app",
        "X-Forwarded-Proto": "https",
        "Host": "guest-processing-production.up.railway.app",
    }
    handler.server = type("Server", (), {"server_port": 8000})()

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv(API_TOKEN_ENV_VAR, "secret-token")
        assert handler._is_authorized_request() is True


def test_public_intake_request_rejects_unknown_origin_without_token():
    """Public intake should still reject untrusted cross-site submissions when a token is configured."""
    handler = GuestWebRequestHandler.__new__(GuestWebRequestHandler)
    handler.headers = {"Origin": "https://example.com"}
    handler.server = type("Server", (), {"server_port": 8000})()

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv(API_TOKEN_ENV_VAR, "secret-token")
        assert handler._is_authorized_request() is False


def test_web_service_can_import_uploaded_csv(temp_db):
    """Uploaded CSV imports should reuse the shared import pipeline and keep the source filename."""
    service = GuestWebService(temp_db.db_path)
    csv_bytes = (
        "Full name,Email,Website\n"
        "Jordan Rivers,jordan@example.com,https://jord.example.com\n"
    ).encode("utf-8")

    result = service.import_guest_file("guest-intake.csv", csv_bytes)

    assert result["imported"] == 1
    imported_guest = service.list_guests()["guests"][0]
    assert imported_guest["original_file_name"] == "guest-intake.csv"
    assert imported_guest["email"] == "jordan@example.com"


def test_web_service_skips_blank_uploaded_guest_rows(temp_db):
    """Uploaded guest files should ignore rows that are completely empty."""
    service = GuestWebService(temp_db.db_path)
    csv_bytes = (
        "Full name,Email,Website\n"
        "Jordan Rivers,jordan@example.com,https://jord.example.com\n"
        ",,\n"
    ).encode("utf-8")

    result = service.import_guest_file("guest-intake.csv", csv_bytes)

    assert result["imported"] == 1
    assert result["skipped"] == 1
    assert len(service.list_guests()["guests"]) == 1


def test_web_service_can_import_uploaded_excel_with_timestamp_columns(temp_db, tmp_path):
    """Excel imports should tolerate timestamp metadata columns from form exports."""
    service = GuestWebService(temp_db.db_path)
    excel_path = tmp_path / "guest-intake.xlsx"
    dataframe = pd.DataFrame(
        [
            {
                "Start time": pd.Timestamp("2026-01-20 21:51:28"),
                "Completion time": pd.Timestamp("2026-01-20 21:54:39"),
                "Full name": "David Fullmer",
                "Guest's Email": "becomeseven808@gmail.com",
                "Website": "https://www.becomingseven.com",
            }
        ]
    )
    dataframe.to_excel(excel_path, index=False)

    result = service.import_guest_file(excel_path.name, excel_path.read_bytes())

    assert result["imported"] == 1
    imported_guest = service.list_guests()["guests"][0]
    assert imported_guest["full_name"] == "David Fullmer"
    assert imported_guest["email"] == "becomeseven808@gmail.com"


def test_web_service_can_import_episode_history_and_queue_csvs(temp_db):
    """Episode planning imports should normalize both released history and the unreleased queue."""
    service = GuestWebService(temp_db.db_path)
    released_csv = (
        "Name,Email,Website,Topic,Category,Interview Date,Release Date,Episode Number\n"
        "Amina Hart,amina@example.com,https://amina.example.com,Healing With Honesty,Personal Development,14/10/2024,07/01/2025,423\n"
    ).encode("utf-8")
    queue_csv = (
        " Names,Email,Website,Topic,Category,Interview Date,Riverside FM Status\n"
        "Jordan Rivers,jordan@example.com,https://jordan.example.com,Building Calm Under Pressure,Finance,11/03/2026,Processing\n"
    ).encode("utf-8")

    released_result = service.import_episode_file("MT Guest List - 2026.csv", released_csv)
    queue_result = service.import_episode_file("MT Guest List - Not Yet Released.csv", queue_csv)

    episodes = service.list_planning()["episodes"]

    assert released_result["imported"] == 1
    assert queue_result["imported"] == 1
    assert len(episodes) == 2
    released_episode = next(item for item in episodes if item["guest_name"] == "Amina Hart")
    queue_episode = next(item for item in episodes if item["guest_name"] == "Jordan Rivers")
    assert released_episode["release_status"] == "released"
    assert released_episode["legacy_episode_number"] == "423"
    assert released_episode["promotion_status"] == "released"
    assert queue_episode["source_type"] == "release_queue"
    assert queue_episode["production_status"] == "editing"
    assert queue_episode["promotion_status"] == "needs_assets"
    assert queue_episode["website"] == "https://jordan.example.com"


def test_web_service_episode_import_preserves_distinct_recording_dates(temp_db):
    """Episode imports retain an actual recording date when it differs from the interview."""
    service = GuestWebService(temp_db.db_path)
    episode_csv = (
        "Name,Email,Topic,Interview Date,Recording Date,Release Date\n"
        "Amina Hart,amina@example.com,Healing With Honesty,14/10/2024,16/10/2024,07/01/2025\n"
        "Jordan Rivers,jordan@example.com,Building Calm,,11/03/2026,07/04/2026\n"
    ).encode("utf-8")

    result = service.import_episode_file("MT Guest List - 2026.csv", episode_csv)
    episodes = {item["guest_name"]: item for item in service.list_planning()["episodes"]}

    assert result["imported"] == 2
    assert episodes["Amina Hart"]["interview_date"] == "2024-10-14"
    assert episodes["Amina Hart"]["recording_date"] == "2024-10-16"
    assert episodes["Jordan Rivers"]["interview_date"] == "2026-03-11"
    assert episodes["Jordan Rivers"]["recording_date"] == "2026-03-11"


def test_imported_queue_rows_generate_release_recommendations_without_guest_profiles(temp_db):
    """Not Yet Released rows should be usable recommendations even before guest profiles exist."""
    service = GuestWebService(temp_db.db_path)
    queue_csv = (
        "Names,Email,Website,Topic,Category,Interview Date,Riverside FM Status\n"
        "Jordan Rivers,jordan@example.com,https://jordan.example.com,Building Calm Under Pressure,Finance,11/03/2026,Ready\n"
    ).encode("utf-8")

    service.import_episode_file("MT Guest List - Not Yet Released.csv", queue_csv)
    planning = service.list_planning(force_refresh=True)

    assert planning["recommendations"]
    assert planning["recommendations"][0]["guest_name"] == "Jordan Rivers"
    assert planning["ai_copilot_status"]["diagnostics"]["trusted_recommendations"] == 1


def test_untrusted_top_candidate_is_removed_before_slot_assignment(temp_db):
    """Identity safeguards must trigger a recalculation, not leave the first open date blank."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest({"full_name": "Known Guest", "email": "shared@example.com"})
    service.create_episode(
        {
            "guest_name": "AAA Wrong Guest",
            "guest_email": "shared@example.com",
            "episode_title": "Gratitude Service and Community Care",
            "topic": "gratitude giving service legacy impact",
            "category": "Community",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    safe_ids = []
    for index in range(5):
        safe = service.create_episode(
            {
                "guest_name": f"Safe Standalone Guest {index}",
                "guest_email": f"safe-standalone-{index}@example.com",
                "episode_title": f"A Safe Available Conversation {index}",
                "topic": f"purpose and personal growth {index}",
                "category": "Personal Development",
                "production_status": "ready",
                "promotion_status": "ready",
            }
        )
        safe_ids.append(safe["id"])

    planning = service.list_planning(force_refresh=True)
    first_slot = next_release_slot(datetime.now()).strftime("%Y-%m-%d %H:%M:%S")

    recommended_ids = {item["id"] for item in planning["recommendations"]}
    recommended_dates = {item["recommended_release_date"] for item in planning["recommendations"]}
    fifth_open_slot = next_release_slot(datetime.now()) + timedelta(weeks=4)

    assert recommended_ids == set(safe_ids)
    assert planning["recommendations"][0]["recommended_release_date"] == first_slot
    assert fifth_open_slot.strftime("%Y-%m-%d %H:%M:%S") in recommended_dates
    assert planning["ai_copilot_status"]["diagnostics"]["trust_excluded_candidates"] == 1


def test_ai_scheduling_copilot_receives_imported_queue_candidates(monkeypatch, temp_db):
    """AI scheduling should not report no_candidates for trusted standalone queue rows."""
    service = GuestWebService(temp_db.db_path)
    queue_csv = (
        "Names,Email,Website,Topic,Category,Interview Date,Riverside FM Status\n"
        "Jordan Rivers,jordan@example.com,https://jordan.example.com,Building Calm Under Pressure,Finance,11/03/2026,Ready\n"
    ).encode("utf-8")
    service.import_episode_file("MT Guest List - Not Yet Released.csv", queue_csv)

    class StubCopilot:
        def enrich_recommendations(self, recommendations, *, reference, released_history):
            assert recommendations
            return {
                "status": "active",
                "message": "AI copilot enriched the recommendations.",
                "model": "gpt-6-luna",
                "current_month_context": {"month_label": "June 2026", "theme": "Identity, fatherhood, resilience, and community"},
                "recommendations": recommendations,
            }

    monkeypatch.setattr(service, "_build_openai_scheduling_copilot", lambda: StubCopilot())

    ai_planning = service.list_planning_ai_copilot()

    assert ai_planning["ai_copilot_status"]["status"] == "active"
    assert ai_planning["recommendations"][0]["guest_name"] == "Jordan Rivers"


def test_web_service_imports_future_release_dates_as_scheduled(temp_db):
    """Imported archive rows with future release dates should stay scheduled, not released."""
    service = GuestWebService(temp_db.db_path)
    future_csv = (
        "Name,Email,Website,Topic,Category,Interview Date,Release Date,Episode Number\n"
        "Future Guest,future@example.com,https://future.example.com,The Next Chapter,Personal Development,14/10/2098,07/01/2099,999\n"
    ).encode("utf-8")

    result = service.import_episode_file("MT Guest List - 2099.csv", future_csv)
    episode = service.list_planning()["episodes"][0]

    assert result["imported"] == 1
    assert episode["release_status"] == "scheduled"
    assert episode["production_status"] == "ready"


def test_list_planning_normalizes_stale_future_release_states(temp_db):
    """Episodes already stored with future release dates should not remain marked as released."""
    service = GuestWebService(temp_db.db_path)
    temp_db.upsert_episode(
        {
            "guest_name": "Future Guest",
            "guest_email": "future@example.com",
            "episode_title": "The Next Chapter",
            "release_date": "2099-04-01",
            "release_status": "released",
            "production_status": "released",
        }
    )

    episode = service.list_planning()["episodes"][0]

    assert episode["release_status"] == "scheduled"
    assert episode["production_status"] == "ready"


def test_web_service_episode_import_ignores_blank_rows_and_headers(temp_db):
    """Episode planning imports should ignore empty rows and unnamed columns."""
    service = GuestWebService(temp_db.db_path)
    queue_csv = (
        "Names,Email,,Topic,Category,Interview Date,Riverside FM Status\n"
        "Jordan Rivers,jordan@example.com,,Building Calm Under Pressure,Finance,11/03/2026,Processing\n"
        ",,,,,,\n"
    ).encode("utf-8")

    result = service.import_episode_file("MT Guest List - Not Yet Released.csv", queue_csv)
    planning = service.list_planning()

    assert result["imported"] == 1
    assert result["updated"] == 0
    assert len(planning["episodes"]) == 1
    assert planning["episodes"][0]["guest_name"] == "Jordan Rivers"


def test_web_service_episode_import_reimport_updates_instead_of_creating_duplicates(temp_db):
    """Re-importing the same episode CSV should update existing rows, not flood the database."""
    service = GuestWebService(temp_db.db_path)
    released_csv = (
        "Name,Email,Website,Topic,Category,Interview Date,Release Date\n"
        "Amina Hart,amina@example.com,https://amina.example.com,Healing With Honesty,Personal Development,14/10/2024,07/01/2025\n"
    ).encode("utf-8")
    queue_csv = (
        "Names,Email,Website,Topic,Category,Interview Date,Riverside FM Status\n"
        "Jordan Rivers,jordan@example.com,https://jordan.example.com,Building Calm Under Pressure,Finance,11/03/2026,Processing\n"
    ).encode("utf-8")

    first_released = service.import_episode_file("MT Guest List - 2026.csv", released_csv)
    second_released = service.import_episode_file("MT Guest List - 2026.csv", released_csv)
    first_queue = service.import_episode_file("MT Guest List - Not Yet Released.csv", queue_csv)
    second_queue = service.import_episode_file("MT Guest List - Not Yet Released.csv", queue_csv)
    planning = service.list_planning()

    assert first_released["imported"] == 1
    assert second_released["imported"] == 0
    assert second_released["updated"] == 1
    assert first_queue["imported"] == 1
    assert second_queue["imported"] == 0
    assert second_queue["updated"] == 1
    assert len(planning["episodes"]) == 2


def test_web_service_can_export_guests_to_csv(temp_db):
    """Dashboard exports should return a CSV with the imported guest data."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Amina Hart",
            "email": "amina@example.com",
            "website": "https://amina.example.com",
            "background": "Author and speaker",
            "marketing_opt_in": True,
        }
    )

    exported_csv = service.export_guests_csv()

    assert "full_name,email,website" in exported_csv
    assert "Amina Hart,amina@example.com,https://amina.example.com" in exported_csv
    assert "marketing_opt_in" in exported_csv
    assert ",1,0," in exported_csv


def test_marketing_opt_in_is_explicit_and_available_for_flexible_export(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Consent Guest", "email": "consent@example.com", "marketing_opt_in": True})

    assert guest["marketing_opt_in"] == 1
    content, filename, _content_type = service.export_records("guests", ["full_name", "email", "marketing_opt_in"], "csv")

    assert filename == "mirror-talk-guests.csv"
    assert content.decode("utf-8") == "full_name,email,marketing_opt_in\r\nConsent Guest,consent@example.com,1\r\n"


def test_guest_updates_without_a_consent_value_preserve_existing_marketing_opt_in(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Consent Guest", "email": "consent@example.com", "marketing_opt_in": True})

    updated = service.create_guest({"full_name": "Consent Guest", "email": "consent@example.com", "background": "Updated profile"})

    assert updated["id"] == guest["id"]
    assert updated["marketing_opt_in"] == 1


def test_create_episode_with_release_date_defaults_to_scheduled(temp_db):
    """Saving a dated episode should automatically classify it as scheduled unless released explicitly."""
    service = GuestWebService(temp_db.db_path)

    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Building Calm Under Pressure",
            "release_date": "2099-04-14T17:00",
        }
    )

    assert episode["release_status"] == "scheduled"


def test_next_legacy_episode_number_ignores_future_polluted_numbers(temp_db):
    """Episode numbering should not jump through future/imported queue ranges."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Released Anchor",
            "guest_email": "anchor@example.com",
            "episode_title": "Released Anchor",
            "release_date": "2026-05-26T17:00",
            "release_status": "released",
            "production_status": "released",
            "legacy_episode_number": "302",
        }
    )
    service.create_episode(
        {
            "guest_name": "Future Polluted Row",
            "guest_email": "future@example.com",
            "episode_title": "Future Polluted Row",
            "release_date": "2026-12-29T17:00",
            "release_status": "scheduled",
            "legacy_episode_number": "773",
        }
    )

    episode = service.create_episode(
        {
            "guest_name": "Next Real Release",
            "guest_email": "next@example.com",
            "episode_title": "Next Real Release",
            "release_date": "2026-06-02T17:00",
            "release_status": "scheduled",
        }
    )

    assert episode["legacy_episode_number"] == "303"


def test_next_legacy_episode_number_uses_latest_release_date_not_highest_old_number(temp_db):
    """A high old import number should not outrank the latest chronological release."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Old Polluted Row",
            "guest_email": "old@example.com",
            "episode_title": "Old Polluted Row",
            "release_date": "2024-01-02T17:00",
            "release_status": "released",
            "legacy_episode_number": "773",
        }
    )
    service.create_episode(
        {
            "guest_name": "Current Anchor",
            "guest_email": "current@example.com",
            "episode_title": "Current Anchor",
            "release_date": "2026-05-26T17:00",
            "release_status": "released",
            "legacy_episode_number": "302",
        }
    )

    episode = service.create_episode(
        {
            "guest_name": "Next Current Release",
            "guest_email": "next-current@example.com",
            "episode_title": "Next Current Release",
            "release_date": "2026-06-02T17:00",
            "release_status": "scheduled",
        }
    )

    assert episode["legacy_episode_number"] == "303"


def test_next_legacy_episode_number_understands_formatted_numbers(temp_db):
    """Autofill should increment common formatted episode labels instead of treating them as missing."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Formatted Anchor",
            "guest_email": "formatted@example.com",
            "episode_title": "Formatted Anchor",
            "release_date": "2026-05-26T17:00",
            "release_status": "released",
            "production_status": "released",
            "legacy_episode_number": "EP-042",
        }
    )

    episode = service.create_episode(
        {
            "guest_name": "Next Formatted Release",
            "guest_email": "next-formatted@example.com",
            "episode_title": "Next Formatted Release",
            "release_date": "2026-06-02T17:00",
            "release_status": "scheduled",
        }
    )

    assert episode["legacy_episode_number"] == "EP-043"


def test_future_scheduled_episode_numbers_adjust_when_earlier_slot_is_added(temp_db):
    """Scheduling a new earlier release should renumber future planned episodes in order."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Released Anchor",
            "guest_email": "anchor@example.com",
            "episode_title": "Released Anchor",
            "release_date": "2026-06-02T17:00",
            "release_status": "released",
            "production_status": "released",
            "legacy_episode_number": "302",
        }
    )
    later = service.create_episode(
        {
            "guest_name": "Later Scheduled",
            "guest_email": "later@example.com",
            "episode_title": "Later Scheduled",
            "release_date": "2099-06-16T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
            "legacy_episode_number": "999",
        }
    )

    earlier = service.create_episode(
        {
            "guest_name": "Earlier Scheduled",
            "guest_email": "earlier@example.com",
            "episode_title": "Earlier Scheduled",
            "release_date": "2099-06-09T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
        }
    )
    refreshed_later = service.get_episode(later["id"])

    assert earlier["legacy_episode_number"] == "303"
    assert refreshed_later["legacy_episode_number"] == "304"


def test_dashboard_handoff_renumbers_orphaned_future_episode_without_request_failure(temp_db):
    """Sequence maintenance must not rewrite unrelated legacy foreign-key fields."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Released Anchor",
            "episode_title": "Released Anchor",
            "release_date": "2026-06-02T17:00",
            "release_status": "released",
            "production_status": "released",
            "legacy_episode_number": "500",
        }
    )
    future = service.create_episode(
        {
            "guest_name": "Legacy Future Guest",
            "episode_title": "Legacy Future Episode",
            "release_date": "2099-06-16T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
            "legacy_episode_number": "999",
        }
    )
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(
            "UPDATE episodes SET interview_id = ?, legacy_episode_number = ? WHERE id = ?",
            (999999, "999", future["id"]),
        )

    guest = service.create_guest(
        {"full_name": "Dashboard Handoff Guest", "email": "handoff-orphan@example.com"}
    )
    handoff = service.create_episode_from_guest(guest["id"])
    refreshed_future = service.get_episode(future["id"])

    assert handoff["dashboard_handoff"] is True
    assert handoff.get("sequence_maintenance_status") is None
    assert refreshed_future["legacy_episode_number"] == "501"
    assert refreshed_future["interview_id"] == 999999
    sequence_events = temp_db.list_audit_events("episode", future["id"])
    assert sequence_events[0]["event_type"] == "sequence_renumbered"


def test_dashboard_handoff_remains_idempotent_when_sequence_maintenance_is_deferred(monkeypatch, temp_db):
    """A post-save maintenance failure must not invite duplicate handoffs on retry."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {"full_name": "Retry Safe Guest", "email": "retry-safe@example.com"}
    )

    def fail_sequence_maintenance():
        raise sqlite3.IntegrityError("simulated legacy consistency failure")

    monkeypatch.setattr(service, "_renumber_future_scheduled_episodes", fail_sequence_maintenance)

    first = service.create_episode_from_guest(guest["id"])
    second = service.create_episode_from_guest(guest["id"])

    assert first["id"] == second["id"]
    assert first["sequence_maintenance_status"] == "pending"
    assert second["sequence_maintenance_status"] == "pending"
    assert len(service.database.list_episodes()) == 1
    event_types = {
        event["event_type"] for event in temp_db.list_audit_events("episode", first["id"])
    }
    assert "sequence_maintenance_deferred" in event_types


def test_future_scheduled_episode_numbers_adjust_when_episode_is_rescheduled(temp_db):
    """Moving a planned release earlier should resequence the future schedule."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Released Anchor",
            "guest_email": "anchor@example.com",
            "episode_title": "Released Anchor",
            "release_date": "2026-06-02T17:00",
            "release_status": "released",
            "production_status": "released",
            "legacy_episode_number": "302",
        }
    )
    first = service.create_episode(
        {
            "guest_name": "First Scheduled",
            "guest_email": "first@example.com",
            "episode_title": "First Scheduled",
            "release_date": "2099-06-09T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
        }
    )
    second = service.create_episode(
        {
            "guest_name": "Second Scheduled",
            "guest_email": "second@example.com",
            "episode_title": "Second Scheduled",
            "release_date": "2099-06-16T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
        }
    )

    moved_second = service.update_episode(second["id"], {"release_date": "2099-06-05T17:00", "release_status": "scheduled"})
    refreshed_first = service.get_episode(first["id"])

    assert moved_second["legacy_episode_number"] == "303"
    assert refreshed_first["legacy_episode_number"] == "304"


def test_future_scheduled_episode_numbers_preserve_anchor_format(temp_db):
    """Scheduled resequencing should keep the numbering style from the latest release anchor."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Formatted Anchor",
            "guest_email": "anchor@example.com",
            "episode_title": "Formatted Anchor",
            "release_date": "2026-06-02T17:00",
            "release_status": "released",
            "production_status": "released",
            "legacy_episode_number": "Episode 302",
        }
    )
    later = service.create_episode(
        {
            "guest_name": "Later Scheduled",
            "guest_email": "later-formatted@example.com",
            "episode_title": "Later Scheduled",
            "release_date": "2099-06-16T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
            "legacy_episode_number": "999",
        }
    )

    earlier = service.create_episode(
        {
            "guest_name": "Earlier Scheduled",
            "guest_email": "earlier-formatted@example.com",
            "episode_title": "Earlier Scheduled",
            "release_date": "2099-06-09T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
        }
    )
    refreshed_later = service.get_episode(later["id"])

    assert earlier["legacy_episode_number"] == "Episode 303"
    assert refreshed_later["legacy_episode_number"] == "Episode 304"


def test_episode_number_collision_never_overwrites_another_scheduled_guest(temp_db):
    """Sequence collisions are renumbered; they must never act as cross-guest identity."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Released Anchor",
            "guest_email": "anchor@example.com",
            "episode_title": "Released Anchor Title",
            "release_date": "2026-06-02T17:00",
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
            "legacy_episode_number": "501",
        }
    )
    first = service.create_episode(
        {
            "guest_name": "First Scheduled Guest",
            "guest_email": "first@example.com",
            "episode_title": "First Scheduled Title",
            "release_date": "2099-06-09T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
            "promotion_status": "ready",
            "legacy_episode_number": "503",
        }
    )
    second = service.create_episode(
        {
            "guest_name": "Second Scheduled Guest",
            "guest_email": "second@example.com",
            "episode_title": "Second Scheduled Title",
            "release_date": "2099-06-16T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
            "promotion_status": "ready",
            "legacy_episode_number": "502",
        }
    )

    episodes = service.database.list_episodes()
    scheduled = [item for item in episodes if item["release_status"] == "scheduled"]

    assert first["id"] != second["id"]
    assert [item["guest_name"] for item in scheduled] == [
        "First Scheduled Guest",
        "Second Scheduled Guest",
    ]
    assert [item["episode_title"] for item in scheduled] == [
        "First Scheduled Title",
        "Second Scheduled Title",
    ]
    assert [item["legacy_episode_number"] for item in scheduled] == ["502", "503"]


def test_web_service_can_delete_interview_and_episode(temp_db):
    """Operations records should be removable through the web service."""
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Jordan Rivers and Tobi Ojekunle",
            "scheduled_for": "2026-04-08T17:00",
        }
    )
    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Healing Through Hard Seasons",
            "topic": "Healing",
            "interview_id": interview["id"],
        }
    )

    assert service.delete_episode(
        episode["id"], confirm_label="Healing Through Hard Seasons"
    ) == {"deleted": True, "id": episode["id"]}
    assert service.delete_interview(
        interview["id"], confirm_label="Jordan Rivers"
    ) == {"deleted": True, "id": interview["id"]}
    assert service.list_planning()["episodes"] == []
    assert service.list_operations()["interviews"] == []


def test_web_service_can_move_completed_interview_into_planning(temp_db):
    """A completed interview should hand off into planning without creating duplicates."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Jordan Rivers and Tobi Ojekunle",
            "scheduled_for": "2026-04-08T17:00",
            "owner": "producer",
        }
    )

    created_episode = service.create_episode_from_interview(
        interview["id"], complete_interview=True
    )

    assert created_episode["interview_id"] == interview["id"]
    assert created_episode["guest_name"] == "Jordan Rivers"
    assert created_episode["guest_email"] == "jordan@example.com"
    assert created_episode["website"] == "https://jordan.example.com"
    assert created_episode["production_status"] == "recorded"
    assert created_episode["promotion_status"] == "needs_assets"
    assert created_episode["interview_date"] == "2026-04-08"
    assert created_episode["recording_date"] == "2026-04-08"
    assert created_episode["owner"] == "producer"
    assert service.database.get_interview_by_id(interview["id"])["status"] == "completed"

    refreshed_episode = service.create_episode_from_interview(interview["id"])

    planning = service.list_planning()
    operations = service.list_operations()

    assert refreshed_episode["id"] == created_episode["id"]
    assert len(planning["episodes"]) == 1
    assert operations["interviews"][0]["planning_episode_id"] == created_episode["id"]
    assert operations["interviews"][0]["workflow"]["next_action"]["key"] == "open_planning"


def test_interview_creation_autofills_derived_fields_on_the_server(temp_db):
    """Browser omissions must not produce incomplete workflow records."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Amina Hart",
            "email": "amina@example.com",
        }
    )
    guest = service.update_guest(
        guest["id"],
        {
            "row_version": guest["row_version"],
            "owner": "producer",
            "booking_override": {"timezone": "America/Toronto"},
        },
    )

    interview = service.create_interview(
        {
            "guest_id": guest["id"],
            "guest_name": "Amina Hart",
            "scheduled_for": "2026-12-10T17:00:00+00:00",
        }
    )

    assert interview["guest_email"] == "amina@example.com"
    assert interview["title"] == "A soulful conversation with Amina Hart"
    assert interview["owner"] == "producer"
    assert interview["guest_timezone"] == "America/Toronto"


def test_web_service_can_move_dashboard_guest_into_planning_without_interview(temp_db):
    """Dashboard guests should recover into planning even when the operations row is gone."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Dr Mike Ronsisvalle",
            "email": "mike@example.com",
            "website": "https://example.com",
            "profession": "Clinical psychologist",
            "passionate_topics": "Faith, healing, and emotional health",
            "email_status": "accepted",
        }
    )

    episode = service.create_episode_from_guest(guest["id"])

    assert episode["guest_id"] == guest["id"]
    assert episode["interview_id"] in ("", None)
    assert episode["guest_name"] == "Dr Mike Ronsisvalle"
    assert episode["guest_email"] == "mike@example.com"
    assert episode["website"] == "https://example.com"
    assert episode["episode_title"] == "Soulful Conversation with Dr Mike Ronsisvalle"
    assert episode["topic"] == "Faith, healing, and emotional health"
    assert episode["production_status"] == "recorded"
    assert episode["promotion_status"] == "needs_assets"
    assert episode["source_type"] == "dashboard_handoff"
    assert episode["handoff_ready_for_planning"] is True


def test_dashboard_guest_to_planning_handoff_refreshes_existing_episode(temp_db):
    """Repeating the dashboard handoff should refresh instead of duplicating planning rows."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )
    existing = service.create_episode(
        {
            "guest_id": guest["id"],
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Already Planned Title",
            "topic": "Existing Topic",
            "release_date": "2026-08-01",
            "production_status": "editing",
            "promotion_status": "ready",
        }
    )

    refreshed = service.create_episode_from_guest(guest["id"])
    planning = service.list_planning()

    assert refreshed["id"] == existing["id"]
    assert refreshed["episode_title"] == "Already Planned Title"
    assert refreshed["topic"] == "Existing Topic"
    assert refreshed["release_date"] == "2026-08-01"
    assert refreshed["production_status"] == "editing"
    assert refreshed["promotion_status"] == "ready"
    assert len(planning["episodes"]) == 1


def test_dashboard_guest_to_planning_handoff_does_not_match_email_only(temp_db):
    """Shared agency inboxes should not attach one guest to another guest's episode."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Agency Client One",
            "guest_email": "agency@example.com",
            "episode_title": "Existing Agency Client",
            "topic": "Existing Topic",
            "production_status": "editing",
        }
    )
    guest = service.create_guest(
        {
            "full_name": "Agency Client Two",
            "email": "agency@example.com",
            "website": "https://client-two.example.com",
            "email_status": "accepted",
        }
    )

    created = service.create_episode_from_guest(guest["id"])
    planning = service.list_planning()

    assert created["guest_name"] == "Agency Client Two"
    assert created["guest_id"] == guest["id"]
    assert len(planning["episodes"]) == 2


def test_interview_to_planning_handoff_strips_host_name_from_guest(temp_db):
    """Interview handoff should keep only the guest name when the title includes the host."""
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Patrick Kamba and Tobi Ojekunle",
            "guest_email": "patrick@example.com",
            "title": "Patrick Kamba and Tobi Ojekunle",
            "scheduled_for": "2026-04-08T17:00",
        }
    )

    episode = service.create_episode_from_interview(interview["id"])

    assert episode["guest_name"] == "Patrick Kamba"


def test_interview_to_planning_handoff_keeps_multiple_guests_without_host(temp_db):
    """Interview handoff should preserve multiple guests while dropping the host."""
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Alice Smith, Bob Jones and Tobi Ojekunle",
            "guest_email": "alice@example.com",
            "title": "Alice Smith, Bob Jones and Tobi Ojekunle",
            "scheduled_for": "2026-04-08T17:00",
        }
    )

    episode = service.create_episode_from_interview(interview["id"])

    assert episode["guest_name"] == "Alice Smith & Bob Jones"


def test_release_recommendations_skip_already_scheduled_episodes(temp_db):
    """Scheduled episodes should not be re-recommended for the next open slot."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Ready and Scheduled",
            "guest_email": "scheduled@example.com",
            "episode_title": "Already On The Calendar",
            "topic": "Already On The Calendar",
            "release_date": "2026-04-14T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Needs A Slot",
            "guest_email": "queue@example.com",
            "episode_title": "Still Waiting",
            "topic": "Still Waiting",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    recommendations = service.list_planning()["recommendations"]

    assert len(recommendations) == 1
    assert recommendations[0]["guest_name"] == "Needs A Slot"


def test_scheduling_intelligence_does_not_rewrite_shared_email_guest_names(temp_db):
    """Shared agency inboxes must not turn one guest's episode into another guest's card."""
    service = GuestWebService(temp_db.db_path)
    jonathan = service.create_guest(
        {
            "full_name": "Jonathan Robinson",
            "email": "agency@example.com",
            "website": "https://jonathan.example.com",
        }
    )
    valid_guest = service.create_guest(
        {
            "full_name": "Amina Hart",
            "email": "amina@example.com",
            "website": "https://amina.example.com",
        }
    )
    service.create_episode(
        {
            "guest_name": "Mark Robinson",
            "guest_email": "agency@example.com",
            "episode_title": "Black On Madison Avenue",
            "topic": "Black On Madison Avenue",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_id": valid_guest["id"],
            "guest_name": "Amina Hart",
            "guest_email": "amina@example.com",
            "episode_title": "Healing With Courage",
            "topic": "Healing With Courage",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    recommendations = service.list_planning()["recommendations"]

    assert jonathan["full_name"] == "Jonathan Robinson"
    assert [item["guest_name"] for item in recommendations] == ["Amina Hart"]
    assert all(item["episode_title"] != "Black On Madison Avenue" for item in recommendations)


def test_scheduling_intelligence_does_not_trust_wrong_guest_id_link(temp_db):
    """A stale wrong guest_id must not turn one guest's episode into another guest's recommendation."""
    service = GuestWebService(temp_db.db_path)
    jonathan = service.create_guest(
        {
            "full_name": "Jonathan Robinson",
            "email": "jonathan@example.com",
            "website": "https://jonathan.example.com",
        }
    )
    valid_guest = service.create_guest(
        {
            "full_name": "Amina Hart",
            "email": "amina@example.com",
            "website": "https://amina.example.com",
        }
    )
    # Seed a legacy-corrupt row below the guarded service boundary. New writes
    # reject this mismatch; planning must still defend against historical data.
    service.database.upsert_episode(
        {
            "guest_id": jonathan["id"],
            "guest_name": "Mark Robinson",
            "guest_email": "mark@example.com",
            "episode_title": "Black On Madison Avenue",
            "topic": "Black On Madison Avenue",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_id": valid_guest["id"],
            "guest_name": "Amina Hart",
            "guest_email": "amina@example.com",
            "episode_title": "Healing With Courage",
            "topic": "Healing With Courage",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    recommendations = service.list_planning()["recommendations"]

    assert [item["guest_name"] for item in recommendations] == ["Amina Hart"]
    assert all(item["episode_title"] != "Black On Madison Avenue" for item in recommendations)


def test_scheduling_intelligence_rejects_title_prefix_guest_mismatch(temp_db):
    """A trusted guest id is not enough when the episode title still names a different guest."""
    service = GuestWebService(temp_db.db_path)
    jonathan = service.create_guest(
        {
            "full_name": "Jonathan Robinson",
            "email": "jonathan@example.com",
            "website": "https://jonathan.example.com",
        }
    )
    service.create_episode(
        {
            "guest_id": jonathan["id"],
            "guest_name": "Jonathan Robinson",
            "guest_email": "jonathan@example.com",
            "website": "https://jonathan.example.com",
            "episode_title": "Mark Robinson: Black On Madison Avenue",
            "topic": "Black On Madison Avenue",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    recommendations = service.list_planning(force_refresh=True)["recommendations"]

    assert recommendations == []


def test_ai_scheduling_fallback_uses_filtered_recommendations(monkeypatch, temp_db):
    """AI fallback must not leak raw candidates that failed strict recommendation safeguards."""
    service = GuestWebService(temp_db.db_path)
    jonathan = service.create_guest(
        {
            "full_name": "Jonathan Robinson",
            "email": "jonathan@example.com",
            "website": "https://jonathan.example.com",
        }
    )
    valid_guest = service.create_guest(
        {
            "full_name": "Amina Hart",
            "email": "amina@example.com",
            "website": "https://amina.example.com",
        }
    )
    # Seed a legacy-corrupt row below the guarded service boundary. New writes
    # reject this mismatch; AI fallback must still filter historical data.
    service.database.upsert_episode(
        {
            "guest_id": jonathan["id"],
            "guest_name": "Mark Robinson",
            "guest_email": "mark@example.com",
            "episode_title": "Black On Madison Avenue",
            "topic": "Black On Madison Avenue",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_id": valid_guest["id"],
            "guest_name": "Amina Hart",
            "guest_email": "amina@example.com",
            "episode_title": "Healing With Courage",
            "topic": "Healing With Courage",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    class FallbackCopilot:
        def enrich_recommendations(self, recommendations, *, reference, released_history):
            return {
                "status": "fallback",
                "message": "AI unavailable; use deterministic recommendations.",
                "model": "gpt-6-luna",
                "current_month_context": {"month_label": "June 2026", "theme": "Health, freedom, and summer renewal"},
            }

    monkeypatch.setattr(service, "_build_openai_scheduling_copilot", lambda: FallbackCopilot())

    ai_planning = service.list_planning_ai_copilot()

    assert [item["guest_name"] for item in ai_planning["recommendations"]] == ["Amina Hart"]
    assert all(item["episode_title"] != "Black On Madison Avenue" for item in ai_planning["recommendations"])


def test_planning_force_refresh_bypasses_cached_payload(temp_db):
    """Forced planning refreshes should not reuse stale server-side planning payloads."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Fresh Planning Guest",
            "email": "fresh-planning@example.com",
            "website": "https://fresh-planning.example.com",
        }
    )

    cached_planning = service.list_planning(compact=True)
    assert cached_planning["episodes"] == []

    service.database.upsert_episode(
        {
            "guest_id": guest["id"],
            "guest_name": "Fresh Planning Guest",
            "guest_email": "fresh-planning@example.com",
            "website": "https://fresh-planning.example.com",
            "episode_title": "Fresh Planning Episode",
            "topic": "Fresh Planning Episode",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    assert service.list_planning(compact=True)["episodes"] == []
    refreshed = service.list_planning(compact=True, force_refresh=True)

    assert [item["guest_name"] for item in refreshed["episodes"]] == ["Fresh Planning Guest"]


def test_scheduling_intelligence_suppresses_released_duplicate_queue_rows(temp_db):
    """A stale open row should not be recommended when the same release is already archived."""
    service = GuestWebService(temp_db.db_path)
    mark = service.create_guest(
        {
            "full_name": "Mark Robinson",
            "email": "mark@example.com",
            "website": "https://mark.example.com",
        }
    )
    service.create_episode(
        {
            "guest_id": mark["id"],
            "guest_name": "Mark Robinson",
            "guest_email": "mark@example.com",
            "episode_title": "Black On Madison Avenue",
            "topic": "Black On Madison Avenue",
            "release_date": "2026-03-01T17:00",
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
            "legacy_episode_number": "302",
        }
    )
    service.create_episode(
        {
            "guest_id": mark["id"],
            "guest_name": "Mark Robinson",
            "guest_email": "mark@example.com",
            "episode_title": "Black On Madison Avenue",
            "topic": "Black On Madison Avenue",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    recommendations = service.list_planning()["recommendations"]

    assert recommendations == []


def test_release_recommendations_use_guest_research_for_seasonal_fit():
    """Seasonal intelligence should use saved research topics, not only literal title words."""
    recommendations = build_release_recommendations(
        [
            {
                "guest_name": "Research Fit Guest",
                "guest_email": "research@example.com",
                "episode_title": "A Grounded Conversation",
                "topic": "Personal story",
                "category": "Personal Development",
                "production_status": "ready",
                "promotion_status": "ready",
                "guest_research": {
                    "likely_topics": ["men's health", "fatherhood", "wellness"],
                    "timely_signals": ["public work centers emotional health for men"],
                },
            },
            {
                "guest_name": "Generic Ready Guest",
                "guest_email": "generic@example.com",
                "episode_title": "A Practical Business Conversation",
                "topic": "Business systems and operations",
                "category": "Business",
                "production_status": "ready",
                "promotion_status": "ready",
            },
        ],
        reference=datetime(2026, 6, 4, 12, 0, 0),
    )

    assert recommendations[0]["guest_name"] == "Research Fit Guest"
    assert recommendations[0]["seasonal_fit"]["month"] == "June"
    assert "men" in recommendations[0]["seasonal_fit"]["matched_keywords"]


def test_release_recommendations_apply_tuesday_flagship_and_editorial_pillars():
    recommendations = build_release_recommendations(
        [{
            "id": 1,
            "guest_name": "Aligned Guest",
            "episode_title": "Healing Shame and Trauma",
            "topic": "How to heal trauma and regulate the nervous system",
            "category": "Mental Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }],
        reference=datetime(2026, 9, 8, 12, 0, 0),
    )

    recommendation = recommendations[0]
    assert recommendation["recommended_release_date"] == "2026-09-15 05:00:00"
    assert recommendation["calendar_capacity"]["cadence"] == "Tuesday 05:00 flagship audio"
    assert recommendation["editorial_fit"]["pillar"] == "Heal"
    assert recommendation["editorial_fit"]["alignment"] == "strong"


def test_editorial_fit_uses_word_boundaries_and_preserves_multi_pillar_evidence():
    unclassified = build_editorial_fit({"topic": "Smother technical errors with weather data"})
    multi_pillar = build_editorial_fit({"topic": "Healing attachment and relationship anxiety"})

    assert unclassified["pillar"] == "Unclassified"
    assert unclassified["score_adjustment"] == -18
    assert multi_pillar["pillar"] == "Heal"
    assert multi_pillar["pillars"] == ["Heal", "Love"]


def test_editorial_fit_tolerates_malformed_research_topics():
    result = build_editorial_fit({"topic": "identity and confidence", "guest_research": {"likely_topics": None}})

    assert result["pillar"] == "Become"


def test_aligned_ready_episode_outranks_generic_technical_content():
    recommendations = build_release_recommendations(
        [
            {"id": 1, "guest_name": "Technical Guest", "episode_title": "Technical Systems", "topic": "weather systems and software tooling", "category": "Technology", "production_status": "ready", "promotion_status": "ready"},
            {"id": 2, "guest_name": "Healing Guest", "episode_title": "Healing Shame", "topic": "healing shame after trauma", "category": "Mental Health", "production_status": "ready", "promotion_status": "ready"},
        ],
        reference=datetime(2026, 9, 8, 12, 0, 0),
    )

    assert recommendations[0]["id"] == 2
    assert recommendations[1]["editorial_fit"]["pillar"] == "Unclassified"


def test_scheduling_honors_human_pillar_and_excludes_non_flagship_assets():
    recommendations = build_release_recommendations(
        [
            {
                "id": 1, "guest_name": "Human Classified", "episode_title": "Leading through grief",
                "topic": "leadership", "primary_pillar": "HEAL", "content_class": "flagship",
                "format_type": "guest_conversation", "production_status": "ready", "promotion_status": "ready",
            },
            {
                "id": 2, "guest_name": "Clip", "episode_title": "Healing clip", "topic": "healing trauma",
                "content_class": "spotify_clip", "production_status": "ready", "promotion_status": "ready",
            },
        ],
        reference=datetime(2026, 9, 7, 0, 0),
    )

    assert [item["id"] for item in recommendations] == [1]
    assert recommendations[0]["editorial_fit"]["pillar"] == "Heal"
    assert recommendations[0]["editorial_fit"]["classification_source"] == "human"


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        (datetime(2026, 9, 7, 0, 0), datetime(2026, 9, 8, 5, 0)),
        (datetime(2026, 9, 7, 16, 0), datetime(2026, 9, 15, 5, 0)),
        (datetime(2026, 9, 8, 0, 0), datetime(2026, 9, 15, 5, 0)),
    ],
)
def test_next_release_slot_always_leaves_flagship_preparation_time(reference, expected):
    assert next_release_slot(reference) == expected


def test_release_recommendations_honor_saved_guest_research_window():
    recommendations = build_release_recommendations(
        [
            {
                "guest_name": "Saved Window Guest",
                "episode_title": "An Evergreen Conversation",
                "topic": "Personal story",
                "production_status": "ready",
                "promotion_status": "ready",
                "guest_research": {
                    "release_timing_recommendation": {
                        "recommended_windows": [
                            {
                                "month": 9,
                                "year": 2026,
                                "month_label": "September 2026",
                                "matched_signals": ["resilience", "identity"],
                            }
                        ]
                    }
                },
            }
        ],
        reference=datetime(2026, 8, 31, 12, 0, 0),
    )

    assert recommendations[0]["recommended_release_date"].startswith("2026-09")
    assert recommendations[0]["seasonal_fit"]["month"] == "September"
    assert "saved guest-research release window" in recommendations[0]["seasonal_fit"]["reason"]


def test_release_recommendations_explain_capacity_forecast_fatigue_and_guest_event():
    episodes = [
        {
            "id": 1,
            "guest_name": "Intelligence Guest",
            "episode_title": "Healing After Trauma",
            "topic": "Mental health healing after trauma",
            "category": "Mental Health",
            "production_status": "editing",
            "promotion_status": "ready",
            "guest_research": {"time_sensitive_events": [
                {"title": "Guest book launch", "date": "2026-09-22", "source_url": "https://example.com/launch"}
            ]},
        },
        {
            "id": 2,
            "guest_name": "Already Scheduled",
            "episode_title": "Reserved",
            "release_date": "2026-09-01 17:00:00",
            "release_status": "scheduled",
        },
    ]
    for index in range(3, 6):
        episodes.append({
            "id": index,
            "guest_name": f"History Guest {index}",
            "episode_title": f"Mental Health Healing {index}",
            "topic": "Mental health healing after trauma",
            "category": "Mental Health",
            "release_status": "released",
            "release_date": f"2026-0{index + 3}-01",
        })

    recommendation = build_release_recommendations(
        episodes, reference=datetime(2026, 8, 31, 12, 0, 0)
    )[0]

    assert recommendation["recommended_release_date"].startswith("2026-09-08")
    assert recommendation["calendar_capacity"]["reserved_release_count"] == 1
    assert recommendation["production_readiness_forecast"]["estimated_lead_days"] == 10
    assert recommendation["production_readiness_forecast"]["feasible"] is False
    assert recommendation["audience_fatigue"]["level"] == "high"
    assert recommendation["time_sensitive_event_alignment"]["date"] == "2026-09-22"


def test_release_recommendations_exclude_human_rejected_candidates():
    recommendations = build_release_recommendations(
        [
            {
                "id": 1,
                "guest_name": "Rejected Guest",
                "episode_title": "Rejected Episode",
                "production_status": "ready",
                "promotion_status": "ready",
                "recommendation_feedback_state": "rejected",
            },
            {
                "id": 2,
                "guest_name": "Eligible Guest",
                "episode_title": "Eligible Episode",
                "production_status": "ready",
                "promotion_status": "ready",
            },
        ],
        reference=datetime(2026, 8, 2, 12, 0, 0),
    )

    assert [item["id"] for item in recommendations] == [2]


def test_planning_recommendation_feedback_suppresses_and_restores_candidate(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Feedback Guest",
            "episode_title": "Feedback Episode",
            "topic": "A distinct editorial topic",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    assert episode["id"] in {item["id"] for item in service.list_planning()["recommendations"]}

    feedback = service.update_scheduling_recommendation_feedback(
        episode["id"],
        {
            "action": "rejected",
            "reason": "Editorial mismatch",
            "idempotency_key": "service-reject-1",
        },
        actor="planning-editor",
    )
    planning = service.list_planning()
    assert feedback["state"] == "rejected"
    assert episode["id"] not in {item["id"] for item in planning["recommendations"]}
    assert episode["id"] in {item["id"] for item in planning["rejected_recommendations"]}
    assert planning["ai_copilot_status"]["diagnostics"]["human_suppressed_candidates"] == 1

    service.update_scheduling_recommendation_feedback(
        episode["id"],
        {
            "action": "restored",
            "reason": "Editorial timing changed",
            "idempotency_key": "service-restore-1",
        },
        actor="planning-editor",
    )
    restored = service.list_planning()
    assert episode["id"] in {item["id"] for item in restored["recommendations"]}
    assert restored["rejected_recommendations"] == []
    restored_episode = next(item for item in restored["recommendations"] if item["id"] == episode["id"])
    assert [item["event_type"] for item in restored_episode["recommendation_history"][:2]] == ["restored", "rejected"]


def test_planning_payload_includes_grounded_editorial_assist(temp_db):
    """Planning payload should expose deterministic readiness and copy/title suggestions."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "website": "https://jordan.example.com",
            "episode_title": "Building Calm Under Pressure",
            "topic": "Building Calm Under Pressure",
            "category": "Finance",
            "production_status": "ready",
            "promotion_status": "ready",
            "show_notes_url": "https://mirrortalkpodcast.com/episodes/building-calm",
            "release_files_url": "https://downloads.mirrortalkpodcast.com/building-calm",
            "transcript_text": "We explored how calm under pressure begins with honest self-awareness. Jordan reflected on building better financial boundaries through practice.",
        }
    )

    planning = service.list_planning()
    episode = planning["episodes"][0]
    recommendation = planning["recommendations"][0]

    assert episode["promotion_readiness"]["score"] >= 70
    assert "summary" in episode["copy_assist"]
    assert episode["copy_assist"]["show_notes_intro"]
    assert recommendation["promotion_readiness"]["score"] >= 70


def test_planning_payload_includes_outreach_system_and_episode_summary(temp_db):
    """Planning should expose the weekly outreach system and episode-level checklist summary."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Building Calm Under Pressure",
            "release_date": "2026-04-07T17:00",
            "release_status": "scheduled",
            "outreach_plan": {
                "monday_priority_brief": True,
                "monday_production_lock": True,
            },
        }
    )

    planning = service.list_planning()
    episode = planning["episodes"][0]

    assert planning["weekly_system"]["steps"][0]["key"] == "monday_priority_brief"
    assert planning["weekly_system"]["principles"]
    assert planning["weekly_system"]["steps"][0]["title"] == "Team priority brief"
    assert planning["weekly_system"]["editorial_pillars"][0] == {
        "name": "Heal + Become", "guardrail": "5–7 of 12 flagships"
    }
    assert "paid" in planning["weekly_system"]["measurement_note"].lower()
    assert episode["outreach_plan"]["monday_priority_brief"] is True
    assert episode["outreach_summary"]["completed_count"] == 2
    assert "Next outreach step" in episode["outreach_summary"]["next_step"]


def test_legacy_outreach_completion_does_not_complete_new_strategy_tasks(temp_db):
    service = GuestWebService(temp_db.db_path)
    service.create_episode({
        "guest_name": "Legacy Checklist Guest",
        "episode_title": "Legacy Checklist",
        "outreach_plan": {"monday_flagship": True, "tuesday_hero": True},
    })

    episode = service.list_planning()["episodes"][0]

    assert episode["outreach_summary"]["completed_count"] == 0
    assert episode["outreach_plan"]["monday_priority_brief"] is False
    assert episode["outreach_plan"]["_legacy"] == {"monday_flagship": True, "tuesday_hero": True}


def test_create_episode_prefills_priority_and_legacy_episode_number(temp_db):
    """Planning should auto-fill a sensible next legacy number and priority when omitted."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "episode_title": "Episode Forty One",
            "release_date": "2026-04-07T17:00",
            "legacy_episode_number": "41",
            "priority_score": 8,
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
        }
    )

    created = service.create_episode(
        {
            "guest_name": "Amara Stone",
            "episode_title": "A New Beginning",
            "release_status": "unplanned",
            "production_status": "recorded",
            "promotion_status": "needs_assets",
        }
    )

    assert created["legacy_episode_number"] == "42"
    assert float(created["priority_score"]) == 5.0


def test_create_episode_prefills_legacy_number_from_released_and_scheduled_sequence_first(temp_db):
    """Legacy autofill should prefer real release history over inflated unplanned queue values."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Released Anchor",
            "episode_title": "Released Anchor",
            "legacy_episode_number": "423",
            "release_date": "2026-04-01 17:00:00",
            "release_status": "released",
            "production_status": "released",
        }
    )
    service.create_episode(
        {
            "guest_name": "Queue Noise",
            "episode_title": "Queue Noise",
            "legacy_episode_number": "774",
            "release_status": "unplanned",
            "production_status": "ready",
        }
    )

    created = service.create_episode(
        {
            "guest_name": "Next Scheduled Episode",
            "episode_title": "Next Scheduled Episode",
            "release_status": "scheduled",
            "release_date": "2026-04-08 17:00:00",
            "production_status": "ready",
        }
    )

    assert created["legacy_episode_number"] == "424"


def test_create_episode_clamps_priority_score_to_editable_range(temp_db):
    """Editable episode priority should stay inside the planning form's 0-10 range."""
    service = GuestWebService(temp_db.db_path)

    created = service.create_episode(
        {
            "guest_name": "Spencer Vann",
            "episode_title": "Spencer Vann",
            "priority_score": 104,
            "release_status": "unplanned",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    assert float(created["priority_score"]) == 10.0


def test_recommendations_skip_release_dates_already_reserved_by_scheduled_episodes(temp_db):
    """Scheduled release dates should push later recommendations onto the next free slot."""
    service = GuestWebService(temp_db.db_path)
    reserved_slot = next_release_slot(datetime.now())
    expected_slot = next_release_slot(reserved_slot + timedelta(seconds=1))
    service.create_episode(
        {
            "guest_name": "Already Scheduled",
            "guest_email": "scheduled@example.com",
            "episode_title": "Already Scheduled",
            "topic": "Already Scheduled",
            "category": "Faith",
            "release_date": reserved_slot.strftime("%Y-%m-%d %H:%M:%S"),
            "release_status": "scheduled",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Healing Through Honest Conversations",
            "topic": "Healing Through Honest Conversations",
            "category": "Mental Health",
            "interview_date": "2026-03-01",
            "release_status": "unplanned",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Amara Stone",
            "guest_email": "amara@example.com",
            "episode_title": "Renewal After Hard Seasons",
            "topic": "Renewal After Hard Seasons",
            "category": "Faith",
            "interview_date": "2026-03-05",
            "release_status": "unplanned",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()

    recommended_dates = [item["recommended_release_date"] for item in planning["recommendations"][:2]]
    assert reserved_slot.strftime("%Y-%m-%d %H:%M:%S") not in recommended_dates
    assert recommended_dates[0] == expected_slot.strftime("%Y-%m-%d %H:%M:%S")


def test_recommendations_skip_scheduled_release_day_even_when_time_differs(temp_db):
    """A scheduled episode should reserve its release day even if the stored time is not 17:00."""
    service = GuestWebService(temp_db.db_path)
    reserved_slot = next_release_slot(datetime.now())
    same_day_different_time = reserved_slot.replace(hour=19, minute=0, second=0, microsecond=0)
    expected_slot = next_release_slot(reserved_slot + timedelta(seconds=1))
    service.create_episode(
        {
            "guest_name": "Different Time Scheduled",
            "guest_email": "different-time@example.com",
            "episode_title": "Different Time Scheduled",
            "topic": "Different Time Scheduled",
            "category": "Faith",
            "release_date": same_day_different_time.strftime("%Y-%m-%d %H:%M:%S"),
            "release_status": "scheduled",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Healing Through Honest Conversations",
            "topic": "Healing Through Honest Conversations",
            "category": "Mental Health",
            "interview_date": "2026-03-01",
            "release_status": "unplanned",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()

    assert planning["recommendations"][0]["recommended_release_date"] == expected_slot.strftime("%Y-%m-%d %H:%M:%S")


def test_recommendations_assign_each_candidate_a_distinct_available_slot(temp_db):
    """The ranked queue should be tailored again for each successive weekly slot."""
    service = GuestWebService(temp_db.db_path)
    for index, (guest_name, category) in enumerate(
        (("First Candidate", "Mental Health"), ("Second Candidate", "Faith"), ("Third Candidate", "Leadership")),
        start=1,
    ):
        service.create_episode(
            {
                "guest_name": guest_name,
                "guest_email": f"candidate-{index}@example.com",
                "episode_title": f"Release Candidate {index}",
                "topic": f"Distinct topic {index}",
                "category": category,
                "interview_date": f"2026-03-0{index}",
                "release_status": "unplanned",
                "production_status": "ready",
                "promotion_status": "ready",
            }
        )

    recommendations = service.list_planning()["recommendations"][:3]
    recommended_dates = [item["recommended_release_date"] for item in recommendations]

    assert len(recommendations) == 3
    assert len(set(recommended_dates)) == 3
    assert recommended_dates == sorted(recommended_dates)


def test_recommendations_fill_every_open_date_in_twelve_week_horizon():
    reference = datetime(2026, 10, 25, 12, 0, 0)
    first_slot = next_release_slot(reference)
    reserved_offsets = {2, 7}
    episodes = [
        {
            "id": 100 + offset,
            "guest_name": f"Scheduled Guest {offset}",
            "episode_title": f"Scheduled Episode {offset}",
            "release_status": "scheduled",
            "release_date": (first_slot + timedelta(weeks=offset)).strftime("%Y-%m-%d %H:%M:%S"),
        }
        for offset in reserved_offsets
    ]
    episodes.extend(
        {
            "id": index,
            "guest_name": f"Available Guest {index}",
            "episode_title": f"Available Episode {index}",
            "topic": f"Purpose and healing story {index}",
            "category": "Personal Development",
            "production_status": "ready",
            "promotion_status": "ready",
        }
        for index in range(1, 13)
    )

    recommendations = build_release_recommendations(episodes, reference=reference)
    recommended_days = {item["recommended_release_date"][:10] for item in recommendations}
    expected_open_days = {
        (first_slot + timedelta(weeks=offset)).date().isoformat()
        for offset in range(12)
        if offset not in reserved_offsets
    }

    assert recommended_days == expected_open_days
    assert len(recommendations) == 10
    assert recommendations[0]["slot_evaluation"]["evaluated_candidate_count"] == 12
    assert recommendations[-1]["slot_evaluation"]["evaluated_candidate_count"] == 3
    assert all(
        item["slot_evaluation"]["method"].startswith("All eligible unscheduled episodes")
        for item in recommendations
    )


def test_each_release_date_rescores_all_candidates_for_that_month_theme():
    recommendations = build_release_recommendations(
        [
            {
                "id": 1,
                "guest_name": "Gratitude Guest",
                "episode_title": "Gratitude and Community Service",
                "topic": "thankfulness, giving, service and community care",
                "category": "Community",
                "production_status": "ready",
                "promotion_status": "ready",
            },
            {
                "id": 2,
                "guest_name": "Advent Guest",
                "episode_title": "Advent Hope and Peace",
                "topic": "faith, hope, rest and year-end reflection",
                "category": "Faith",
                "production_status": "ready",
                "promotion_status": "ready",
            },
        ],
        reference=datetime(2026, 11, 22, 12, 0, 0),
    )

    assert [item["id"] for item in recommendations] == [1, 2]
    assert recommendations[0]["seasonal_fit"]["month"] == "November"
    assert recommendations[1]["seasonal_fit"]["month"] == "December"
    assert recommendations[0]["slot_evaluation"]["evaluated_candidate_count"] == 2
    assert recommendations[1]["slot_evaluation"]["evaluated_candidate_count"] == 1


def test_scheduling_recommendation_rejects_slot_taken_after_recommendations_loaded(temp_db):
    service = GuestWebService(temp_db.db_path)
    first = service.create_episode(
        {
            "guest_name": "First Scheduler",
            "episode_title": "First Scheduled Episode",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    second = service.create_episode(
        {
            "guest_name": "Stale Recommendation",
            "episode_title": "Stale Recommended Episode",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    slot = next_release_slot(datetime.now()).strftime("%Y-%m-%dT%H:%M")
    service.update_episode(
        first["id"],
        {**first, "release_status": "scheduled", "release_date": slot, "enforce_readiness": True},
    )

    with pytest.raises(WebInterfaceError, match="already taken.*Refresh planning"):
        service.update_episode(
            second["id"],
            {**second, "release_status": "scheduled", "release_date": slot, "enforce_readiness": True},
        )

    unchanged = temp_db.get_episode_by_id(second["id"])
    assert unchanged["release_status"] == "unplanned"
    assert not unchanged["release_date"]

    recalculated = service.list_planning()["recommendations"]
    second_recommendation = next(item for item in recalculated if item["id"] == second["id"])
    assert second_recommendation["recommended_release_date"] != slot.replace("T", " ") + ":00"


def test_released_episode_readiness_does_not_show_early_stage_blockers(temp_db):
    """Released episodes should not be described as too early in production."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Already Published",
            "topic": "Already Published",
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
            "show_notes_url": "https://mirrortalkpodcast.com/episodes/already-published",
        }
    )

    episode = service.list_planning()["episodes"][0]

    assert episode["promotion_readiness"]["label"] == "Released"
    assert "production stage is still too early" not in episode["promotion_readiness"]["blockers"]


def test_list_planning_normalizes_released_episode_production_state(temp_db):
    """Released episodes should display as released, not ready, in planning."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "A Meaningful Conversation",
            "release_date": "2026-03-31T17:00",
            "release_status": "released",
            "production_status": "ready",
        }
    )

    episode = service.list_planning()["episodes"][0]

    assert episode["release_status"] == "released"
    assert episode["production_status"] == "released"


def test_metadata_save_does_not_submit_display_normalization_as_lifecycle_rollback(temp_db):
    """Saving an edit must not turn a derived display state into released -> ready."""
    service = GuestWebService(temp_db.db_path)
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Legacy Scheduled Guest",
            "episode_title": "Legacy Scheduled Episode",
            "release_date": "2026-12-01T17:00",
            "release_status": "scheduled",
            "production_status": "released",
        }
    )
    displayed = service.get_episode(episode_id)
    assert displayed["production_status"] == "ready"

    saved = service.update_episode(
        episode_id,
        {
            "row_version": displayed["row_version"],
            "episode_title": "Edited Legacy Scheduled Episode",
            "production_status": displayed["production_status"],
        },
    )

    assert saved["episode_title"] == "Edited Legacy Scheduled Episode"
    assert saved["production_status"] == "released"
    assert temp_db.get_episode_by_id(episode_id)["production_status"] == "released"


def test_copy_assist_does_not_treat_guest_name_as_topic(temp_db):
    """Copy assist should not invent a fake topic by echoing the guest name."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Magic Barclay",
            "guest_email": "magic@example.com",
            "episode_title": "Magic Barclay",
            "topic": "",
            "category": "General Health",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    episode = service.list_planning()["episodes"][0]
    copy_assist = episode["copy_assist"]

    assert "about magic barclay" not in copy_assist["summary"].lower()
    assert "explore magic barclay" not in copy_assist["social_caption"].lower()
    assert "for magic barclay" not in copy_assist["newsletter_blurb"].lower()


def test_list_planning_reports_ask_sync_configuration(monkeypatch, temp_db):
    """Planning payload should signal when Ask Mirror Talk sync is configured."""
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")

    service = GuestWebService(temp_db.db_path)

    assert service.list_planning()["ask_sync_enabled"] is True


def test_web_service_can_sync_matching_transcripts_from_ask_mirror_talk(monkeypatch, temp_db):
    """Planning should be able to enrich matching episodes from Ask Mirror Talk."""

    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def export_episodes(self, **kwargs):
            assert kwargs["include_transcript"] is True
            return [
                {
                    "title": "Building Calm Under Pressure",
                    "transcript_text": "We explored how calm grows through honest practice.",
                },
                {
                    "title": "Another Episode",
                    "transcript_text": "Unused transcript.",
                },
            ]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Building Calm Under Pressure",
            "topic": "Building Calm Under Pressure",
        }
    )

    result = service.sync_ask_mirror_talk_transcripts()
    updated_episode = service.list_planning()["episodes"][0]

    assert result["updated"] == 1
    assert result["matched"] == 1
    assert result["matched_by_title"] == 1
    assert updated_episode["id"] == episode["id"]
    assert updated_episode["transcript_text"] == "We explored how calm grows through honest practice."


def test_ask_sync_backend_requires_approval_when_requested(monkeypatch, temp_db):
    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            pass

        def export_episodes(self, **kwargs):
            return [{
                "id": 901,
                "title": "Approval Boundary",
                "transcript_text": "This must not be imported without approval.",
            }]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Approval Guest", "episode_title": "Approval Boundary"
    })

    with pytest.raises(WebInterfaceError, match="Preview and approve"):
        service.sync_ask_mirror_talk_transcripts(require_explicit_approval=True)

    assert not service.database.get_episode_by_id(episode["id"])["transcript_text"]


@pytest.mark.parametrize("transcript", [{"unexpected": "object"}, "x" * 5_000_001])
def test_ask_sync_rejects_invalid_or_oversized_transcripts(
    monkeypatch, temp_db, transcript
):
    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            pass

        def export_episodes(self, **kwargs):
            return [{
                "id": 902,
                "title": "Unsafe Transcript Payload",
                "transcript_text": transcript,
            }]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")
    service = GuestWebService(temp_db.db_path)
    service.create_episode({
        "guest_name": "Safety Guest", "episode_title": "Unsafe Transcript Payload"
    })

    with pytest.raises(WebInterfaceError, match="invalid transcript|oversized transcript"):
        service.sync_ask_mirror_talk_transcripts(preview_only=True)


def test_ask_sync_preview_requires_approval_and_preserves_release_metadata(monkeypatch, temp_db):
    """A review pass must be non-mutating and an approved sync must be lossless."""

    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def export_episodes(self, **kwargs):
            return [
                {
                    "id": 501,
                    "title": "Published: Calm Under Pressure",
                    "description": "Jordan Rivers joins Mirror Talk to discuss calm leadership.",
                    "published_at": "2099-05-12T17:00:00Z",
                    "transcript_text": "A verified remote transcript.",
                }
            ]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Editorial Working Title",
            "topic": "Calm leadership",
            "release_date": "2099-05-12T17:00",
            "release_status": "scheduled",
            "production_status": "ready",
            "promotion_status": "ready",
            "legacy_episode_number": "501",
            "show_notes_url": "https://example.com/show-notes",
            "notes": "Keep this editorial note.",
        }
    )

    preview = service.sync_ask_mirror_talk_transcripts(preview_only=True)
    untouched = service.database.get_episode_by_id(episode["id"])

    assert preview["preview_only"] is True
    assert preview["updated"] == 0
    assert len(preview["proposed_matches"]) == 1
    assert not untouched["transcript_text"]
    assert not untouched["published_title"]

    proposal = preview["proposed_matches"][0]
    result = service.sync_ask_mirror_talk_transcripts(
        approved_matches=[
            {
                "local_episode_id": proposal["local_episode"]["id"],
                "remote_episode_ref": proposal["remote_episode"]["ref"],
            }
        ]
    )
    updated = service.database.get_episode_by_id(episode["id"])

    assert result["updated"] == 1
    assert updated["episode_title"] == "Editorial Working Title"
    assert updated["working_title"] == "Editorial Working Title"
    assert updated["published_title"] == "Published: Calm Under Pressure"
    assert updated["release_date"] == "2099-05-12T17:00"
    assert updated["release_status"] == "scheduled"
    assert updated["production_status"] == "ready"
    assert updated["promotion_status"] == "ready"
    assert updated["legacy_episode_number"] == "501"
    assert updated["show_notes_url"] == "https://example.com/show-notes"
    assert updated["notes"] == "Keep this editorial note."
    assert updated["transcript_text"] == "A verified remote transcript."


def test_web_service_can_match_ask_episode_and_preserve_working_title(monkeypatch, temp_db):
    """Planning sync stores the published title without replacing editorial work."""

    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def export_episodes(self, **kwargs):
            return [
                {
                    "id": 77,
                    "title": "Jordan Rivers on Building Calm Under Pressure",
                    "description": "Jordan Rivers joins Mirror Talk for a conversation about calm under pressure and financial resilience.",
                    "transcript_text": "Jordan explains how honest practice helps people stay calm under pressure.",
                }
            ]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")

    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Calm Under Pressure",
            "topic": "Building Calm Under Pressure",
        }
    )

    result = service.sync_ask_mirror_talk_transcripts()
    updated_episode = service.list_planning()["episodes"][0]

    assert result["updated"] == 1
    assert result["matched"] == 1
    assert result["matched_by_guest"] == 1
    assert result["updated_transcript"] == 1
    assert result["updated_title_only"] == 0
    assert updated_episode["episode_title"] == "Calm Under Pressure"
    assert updated_episode["working_title"] == "Calm Under Pressure"
    assert updated_episode["published_title"] == "Jordan Rivers on Building Calm Under Pressure"
    assert updated_episode["transcript_source_id"] == "77"
    assert updated_episode["transcript_match_method"] == "guest_title"
    assert updated_episode["transcript_match_score"] > 0
    assert updated_episode["transcript_synced_at"]
    assert updated_episode["transcript_text"] == "Jordan explains how honest practice helps people stay calm under pressure."


def test_web_service_can_use_date_proximity_for_guest_match(monkeypatch, temp_db):
    """Release-date proximity should strengthen an otherwise weak guest match."""

    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def export_episodes(self, **kwargs):
            return [
                {
                    "id": 51,
                    "title": "A Different Published Title",
                    "description": "A thoughtful Mirror Talk conversation with Jordan Rivers.",
                    "published_at": "2026-04-01T03:00:00",
                    "transcript_text": "Jordan reflects on healing and resilience with practical honesty.",
                }
            ]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")

    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Internal Working Title",
            "topic": "Healing and Resilience",
            "release_date": "2026-04-01T17:00",
        }
    )

    result = service.sync_ask_mirror_talk_transcripts()
    updated_episode = service.list_planning()["episodes"][0]

    assert result["matched"] == 1
    assert result["matched_by_guest"] == 1
    assert updated_episode["episode_title"] == "Internal Working Title"
    assert updated_episode["published_title"] == "A Different Published Title"


def test_web_service_can_match_by_first_or_last_name_with_date_anchor(monkeypatch, temp_db):
    """Partial guest-name matches should only work when another signal makes them safe."""

    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def export_episodes(self, **kwargs):
            return [
                {
                    "id": 61,
                    "title": "Volk on Grief, Healing and Spiritual Solace",
                    "description": "A moving Mirror Talk conversation about grief and healing.",
                    "published_at": "2026-04-02T03:00:00",
                    "transcript_text": "Catia reflects on healing through grief and finding spiritual solace.",
                }
            ]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")

    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Victoria Volk",
            "guest_email": "victoria@example.com",
            "episode_title": "Grief and Healing",
            "topic": "Grief and Healing",
            "release_date": "2026-04-01T17:00",
        }
    )

    result = service.sync_ask_mirror_talk_transcripts()
    updated_episode = service.list_planning()["episodes"][0]

    assert result["matched"] == 1
    assert result["matched_by_guest"] == 1
    assert updated_episode["episode_title"] == "Grief and Healing"
    assert updated_episode["published_title"] == "Volk on Grief, Healing and Spiritual Solace"


def test_web_service_reports_ambiguous_ask_matches(monkeypatch, temp_db):
    """Ambiguous Ask transcript matches should be surfaced with the top candidate details."""

    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def export_episodes(self, **kwargs):
            return [
                {
                    "id": 81,
                    "title": "Jordan Rivers on Building Calm",
                    "description": "Jordan Rivers joins Mirror Talk for a calm conversation about resilience.",
                    "published_at": "2026-04-01T03:00:00",
                    "transcript_text": "Jordan discusses calm and resilience.",
                },
                {
                    "id": 82,
                    "title": "Jordan Rivers on Building Calm and Courage",
                    "description": "Jordan Rivers joins Mirror Talk for a conversation about courage and calm.",
                    "published_at": "2026-04-03T03:00:00",
                    "transcript_text": "Jordan discusses courage and calm.",
                },
            ]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")

    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Internal Calm Working Title",
            "topic": "Calm and Courage",
            "release_date": "2026-04-02T17:00",
        }
    )

    result = service.sync_ask_mirror_talk_transcripts()

    assert result["matched"] == 0
    assert result["skipped_ambiguous"] == 1
    assert len(result["ambiguous_matches"]) == 1
    ambiguous = result["ambiguous_matches"][0]
    assert ambiguous["local_episode"]["guest_name"] == "Jordan Rivers"
    assert len(ambiguous["candidates"]) == 2
    assert {candidate["id"] for candidate in ambiguous["candidates"]} == {81, 82}
    assert all(candidate["method"] == "guest_title" for candidate in ambiguous["candidates"])


def test_ask_sync_keeps_duplicate_exact_titles_for_review(monkeypatch, temp_db):
    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            pass

        def export_episodes(self, **kwargs):
            return [
                {"id": 201, "title": "A Shared Title", "transcript_text": "First transcript."},
                {"id": 202, "title": "A Shared Title", "transcript_text": "Second transcript."},
            ]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "Shared", "episode_title": "A Shared Title"})

    result = service.sync_ask_mirror_talk_transcripts()

    assert result["updated"] == 0
    assert result["skipped_ambiguous"] == 1
    assert {item["id"] for item in result["ambiguous_matches"][0]["candidates"]} == {201, 202}
    assert not service.database.get_episode_by_id(episode["id"])["transcript_text"]


def test_approved_transcript_source_is_imported_automatically_when_available(monkeypatch, temp_db):
    remote = {
        "id": 301,
        "title": "Approved Transcript Episode",
        "published_at": "2026-10-02T12:00:00Z",
        "transcript_text": "",
        "updated_at": "v1",
    }

    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            pass

        def export_episodes(self, **kwargs):
            return [dict(remote)]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Approved Guest", "episode_title": "Approved Transcript Episode",
        "published_title": "Approved Transcript Episode", "release_status": "released",
        "production_status": "released", "promotion_status": "ready",
    })
    preview = service.sync_ask_mirror_talk_transcripts(preview_only=True)
    proposal = preview["proposed_matches"][0]
    service.sync_ask_mirror_talk_transcripts(approved_matches=[{
        "local_episode_id": episode["id"],
        "remote_episode_ref": proposal["remote_episode"]["ref"],
    }])

    remote["transcript_text"] = "The newly available approved transcript."
    remote["updated_at"] = "v2"
    result = service.sync_ask_mirror_talk_transcripts(
        approved_sources_only=True, actor="transcript-sync-automation"
    )
    updated = service.database.get_episode_by_id(episode["id"])

    assert result["updated_transcript"] == 1
    assert updated["transcript_text"] == remote["transcript_text"]
    assert updated["transcript_source_id"] == "301"
    assert updated["transcript_source_approved_at"]
    assert updated["transcript_content_hash"]
    assert updated["transcript_source_version"] == "v2"
    assert service.database.list_audit_events("episode", episode["id"])[0]["actor"] == "transcript-sync-automation"


def test_web_service_does_not_match_different_guest_on_shared_first_name(monkeypatch, temp_db):
    """Shared first names alone should not let Ask sync overwrite the wrong episode."""

    class StubAskMirrorTalkClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def export_episodes(self, **kwargs):
            return [
                {
                    "id": 91,
                    "title": "John Patrick Morgan: Becoming The Champion of Your Life - Overcoming The Fear of Taking Risks, Anxiety And The Lack of Drive",
                    "description": "A published Mirror Talk episode with John Patrick Morgan.",
                    "published_at": "2026-03-20T17:00:00",
                    "transcript_text": "John Patrick Morgan shares his story.",
                }
            ]

    monkeypatch.setattr("guest_database_manager.web_interface.AskMirrorTalkClient", StubAskMirrorTalkClient)
    monkeypatch.setenv(ASK_MIRROR_TALK_BASE_URL_ENV_VAR, "https://ask-mirror-talk.example.com")
    monkeypatch.setenv(ASK_MIRROR_TALK_USERNAME_ENV_VAR, "admin")
    monkeypatch.setenv(ASK_MIRROR_TALK_PASSWORD_ENV_VAR, "secret")

    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Patrick Kamba",
            "guest_email": "patrick@example.com",
            "episode_title": "A Different Unreleased Episode",
            "topic": "Purpose and Drive",
            "release_status": "unplanned",
        }
    )

    result = service.sync_ask_mirror_talk_transcripts()
    episode = service.list_planning()["episodes"][0]

    assert result["matched"] == 0
    assert result["updated"] == 0
    assert episode["episode_title"] == "A Different Unreleased Episode"
    assert not episode["transcript_text"]


def test_web_service_can_export_selected_episode_fields_as_csv(temp_db):
    """Flexible export should allow narrow CSV extracts for episode planning."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Amina Hart",
            "guest_email": "amina@example.com",
            "episode_title": "Healing With Honesty",
            "topic": "Healing With Honesty",
            "category": "Personal Development",
            "promotion_status": "ready",
        }
    )

    payload, filename, content_type = service.export_records(
        "episodes",
        ["guest_name", "guest_email"],
        "csv",
    )

    assert filename == "mirror-talk-episodes.csv"
    assert content_type.startswith("text/csv")
    exported_csv = payload.decode("utf-8")
    assert "guest_name,guest_email" in exported_csv
    assert "Amina Hart,amina@example.com" in exported_csv
    assert "category" not in exported_csv


def test_web_service_can_export_selected_episode_fields_as_excel(temp_db):
    """Flexible export should support Excel downloads with selected fields only."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Building Calm Under Pressure",
            "topic": "Building Calm Under Pressure",
            "category": "Finance",
            "promotion_status": "ready",
        }
    )

    payload, filename, content_type = service.export_records(
        "episodes",
        ["guest_name", "promotion_status"],
        "xlsx",
    )

    workbook = load_workbook(filename=BytesIO(payload))
    worksheet = workbook.active

    assert filename == "mirror-talk-episodes.xlsx"
    assert content_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert worksheet["A1"].value == "guest_name"
    assert worksheet["B1"].value == "promotion_status"
    assert worksheet["A2"].value == "Jordan Rivers"
    assert worksheet["B2"].value == "ready"


def test_rejected_recommendations_stay_out_of_recommendation_exports(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {"full_name": "Export Feedback Guest", "email": "export-feedback@example.com"}
    )
    episode = service.create_episode(
        {
            "guest_id": guest["id"],
            "guest_name": "Export Feedback Guest",
            "guest_email": "export-feedback@example.com",
            "episode_title": "Do Not Re-export This Recommendation",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.update_scheduling_recommendation_feedback(
        episode["id"],
        {
            "action": "rejected",
            "reason": "Editorial mismatch",
            "idempotency_key": "export-reject-1",
        },
        actor="planning-editor",
    )

    payload, _, _ = service.export_records(
        "recommendations",
        ["episode_title", "guest_name"],
        "csv",
    )

    assert "Do Not Re-export This Recommendation" not in payload.decode("utf-8")


def test_web_service_can_send_acceptance_email(monkeypatch, temp_db):
    """Hosted dashboard should be able to send an approval email and persist acceptance."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_smtp(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_acceptance_email(self, guest_name, to_email, custom_message="", booking_url="", idempotency_key=""):
            assert guest_name == "Amina Hart"
            assert to_email == "amina@example.com"
            assert custom_message == "Welcome aboard"
            assert booking_url
            return True

        def send_rejection_email(self, guest_name, to_email, custom_message="", idempotency_key=""):
            raise AssertionError("Rejection email should not be called")

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_SMTP_SERVER_ENV_VAR, "smtp.example.com")
    monkeypatch.setenv(EMAIL_SMTP_PORT_ENV_VAR, "587")
    monkeypatch.setenv(EMAIL_USERNAME_ENV_VAR, "mirror@example.com")
    monkeypatch.setenv(EMAIL_PASSWORD_ENV_VAR, "top-secret")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "mirror@example.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amina Hart", "email": "amina@example.com"})

    updated_guest = service.send_guest_decision_email(guest["id"], "accepted", "Welcome aboard")

    assert updated_guest["email_status"] == "accepted"


def test_list_guests_includes_decision_support_and_stats(temp_db):
    """The dashboard payload should include explainable guest recommendations."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Amina Hart",
            "email": "amina@example.com",
            "website": "https://amina.example.com",
            "background": "I help people heal, grow, and rebuild meaning after difficult seasons through honest storytelling and practical reflection.",
            "profession": "I work as a coach and speaker focused on healing, resilience, and emotional honesty.",
            "passionate_topics": "Healing, faith, identity, purpose, relationships, and resilient growth.",
                "message": "I want listeners to leave feeling hopeful and more courageous about their own next steps.",
                "additional_info": "I love meaningful conversations that are honest, reflective, and grounded in lived experience.",
                "experience": "I have spoken on community panels and reflective podcasts about resilience and healing.",
                "has_social_media": "Yes",
        }
    )
    service.create_guest(
        {
            "full_name": "Promo Person",
            "background": "SEO backlink opportunity.",
            "profession": "Growth hacker",
            "passionate_topics": "Lead generation and sales funnel wins.",
        }
    )

    payload = service.list_guests()

    assert "recommendation_stats" in payload
    assert payload["recommendation_stats"]["strong_fits"] >= 1
    assert payload["recommendation_stats"]["high_risk"] >= 1
    first_guest = next(guest for guest in payload["guests"] if guest["full_name"] == "Amina Hart")
    assert first_guest["decision_support"]["score"] >= 58
    assert first_guest["decision_support"]["suggested_decision"] == "approve"
    assert first_guest["decision_support"]["signals"]


def test_list_guests_includes_promotion_profile(temp_db):
    """Dashboard guests should include a promotion-profile summary for outreach readiness."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
            "social_handles": "Instagram: jordanrivers",
            "background": "Jordan helps people handle pressure with calm leadership and grounded habits.",
            "profession": "Coach",
        }
    )

    guest = service.list_guests()["guests"][0]

    assert guest["promotion_profile"]["score"] >= 80
    assert guest["promotion_profile"]["label"] == "Promotion-ready guest profile"
    assert guest["promotion_profile"]["strengths"]


def test_guest_decision_support_can_reference_previously_accepted_guests(temp_db):
    """Guest review assist should use Mirror Talk's own accepted history as context."""
    service = GuestWebService(temp_db.db_path)
    accepted = service.create_guest(
        {
            "full_name": "Accepted Reference",
            "email": "accepted@example.com",
            "background": "I speak about healing, purpose, resilience, and identity after hard life transitions.",
            "profession": "Coach and speaker focused on healing and resilience.",
            "passionate_topics": "Healing, identity, purpose, resilience.",
            "message": "I want listeners to leave with more hope and courage.",
        }
    )
    service.update_guest_status(accepted["id"], "accepted")
    service.create_guest(
        {
            "full_name": "New Similar Guest",
            "email": "new@example.com",
            "background": "My work focuses on healing, resilience, and identity after difficult seasons.",
            "profession": "Speaker focused on healing and personal growth.",
            "passionate_topics": "Healing, resilience, identity, and purpose.",
            "message": "I want listeners to leave feeling hopeful.",
        }
    )

    payload = service.list_guests()
    new_guest = next(guest for guest in payload["guests"] if guest["full_name"] == "New Similar Guest")

    assert "Accepted Reference" in new_guest["decision_support"]["accepted_guest_matches"]


def test_guest_decision_support_flags_worldview_fit_cautions(temp_db):
    """AI review assist should flag possible worldview mismatch without auto-deciding for the user."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Worldview Tension Guest",
            "email": "worldview@example.com",
            "background": "I help people find success through manifestation, spiritual energy, and intuitive guidance.",
            "profession": "Coach and guide",
            "passionate_topics": "Manifestation, tarot, psychic intuition, and energetic abundance.",
            "message": "I want listeners to trust manifestation fully.",
            "alignment": "No",
            "faith": "Yes — I teach a new age spiritual path.",
        }
    )

    payload = service.list_guests()
    guest = next(item for item in payload["guests"] if item["full_name"] == "Worldview Tension Guest")

    cautions = " ".join(guest["decision_support"]["cautions"]).lower()
    signals = [signal["label"] for signal in guest["decision_support"]["signals"]]

    assert "worldview" in cautions or "faith" in cautions
    assert "Worldview Caution" in signals


def test_guest_decision_support_does_not_penalize_grounded_faith_language(temp_db):
    """Christian or faith-sensitive language should not be treated as a caution by itself."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Faith Aligned Guest",
            "email": "faith@example.com",
            "background": "I speak about healing, Christian hope, honesty, and rebuilding life after difficult seasons.",
            "profession": "Speaker and mentor",
            "passionate_topics": "Faith, healing, resilience, purpose, and emotional honesty.",
            "message": "I want listeners to leave with more hope.",
            "alignment": "Yes — my perspective fits soulful conversations well.",
            "faith": "Yes — I am a Christian and my faith shapes how I serve people.",
        }
    )

    payload = service.list_guests()
    guest = next(item for item in payload["guests"] if item["full_name"] == "Faith Aligned Guest")

    cautions = " ".join(guest["decision_support"]["cautions"]).lower()

    assert "worldview" not in cautions


def test_web_service_prefers_resend_for_hosted_email(monkeypatch, temp_db):
    """Hosted dashboard should configure Resend when its API key is present."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.resend_used = False

        def configure_resend(self, **kwargs):
            self.configured = True
            self.resend_used = True
            self.from_email = kwargs["from_email"]
            self.cc_email = kwargs["cc_email"]

        def configure_smtp(self, **kwargs):
            raise AssertionError("SMTP should not be configured when Resend is available")

        def is_configured(self):
            return self.configured

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")
    monkeypatch.setenv(EMAIL_CC_ENV_VAR, "podcast.mirrortalk@gmail.com")

    service = GuestWebService(temp_db.db_path)

    assert service.list_guests()["email_enabled"] is True


def test_web_service_passes_cc_email_to_smtp(monkeypatch, temp_db):
    """Hosted dashboard should pass the CC address into SMTP config."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.cc_email = None

        def configure_smtp(self, **kwargs):
            self.configured = True
            self.cc_email = kwargs["cc_email"]

        def is_configured(self):
            return self.configured

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_SMTP_SERVER_ENV_VAR, "smtp.example.com")
    monkeypatch.setenv(EMAIL_SMTP_PORT_ENV_VAR, "587")
    monkeypatch.setenv(EMAIL_USERNAME_ENV_VAR, "mirror@example.com")
    monkeypatch.setenv(EMAIL_PASSWORD_ENV_VAR, "top-secret")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "mirror@example.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")
    monkeypatch.setenv(EMAIL_CC_ENV_VAR, "podcast.mirrortalk@gmail.com")

    service = GuestWebService(temp_db.db_path)

    assert service._build_email_manager().cc_email == "podcast.mirrortalk@gmail.com"


def test_web_service_can_return_email_template(monkeypatch, temp_db):
    """Dashboard should be able to fetch editable approval/decline templates."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_smtp(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_acceptance_template(self, guest_name, custom_message="", booking_url=""):
            assert guest_name == "Amina Hart"
            assert booking_url
            return {"subject": "Accepted", "body": "Welcome to Mirror Talk"}

        def get_rejection_template(self, guest_name, custom_message=""):
            assert guest_name == "Amina Hart"
            return {"subject": "Declined", "body": "Thank you for applying"}

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amina Hart", "email": "amina@example.com"})

    acceptance_template = service.get_guest_decision_email_template(guest["id"], "accepted")
    rejection_template = service.get_guest_decision_email_template(guest["id"], "rejected")

    assert acceptance_template["subject"] == "Accepted"
    assert rejection_template["subject"] == "Declined"


def test_smart_email_pipeline_tailors_from_approved_template_and_preserves_links(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amina Hart", "email": "amina@example.com", "profession": "Author"})
    captured = {}

    class Assistant:
        def tailor_email_draft(self, **kwargs):
            captured.update(kwargs)
            return {
                "subject": "A thoughtful next step",
                "body": "Hi Amina,\n\nYour work as an author fits this conversation.\nhttps://example.com/book\n\nTobi",
            }

    monkeypatch.setattr(service, "_get_ai_assistant", lambda: Assistant())
    result = service._smart_email_draft(
        email_type="accepted",
        record=guest,
        template={"subject": "Welcome", "body": "Hi Amina\nhttps://example.com/book"},
        operational_context={"booking_url": "https://example.com/book"},
        tailor=True,
        representative_copied=True,
    )

    assert result["tailored"] is True
    assert result["draft_source"] == "ai_tailored_from_approved_template"
    assert captured["representative_copied"] is True
    assert captured["base_subject"] == "Welcome"


def test_smart_email_pipeline_falls_back_when_tailoring_drops_required_link(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)

    class Assistant:
        def tailor_email_draft(self, **kwargs):
            return {"subject": "Changed", "body": "The required booking link was removed."}

    monkeypatch.setattr(service, "_get_ai_assistant", lambda: Assistant())
    result = service._smart_email_draft(
        email_type="booking_confirmation",
        record={"guest_name": "Amina"},
        template={"subject": "Booked", "body": "Join at https://example.com/studio"},
        tailor=True,
    )

    assert result["subject"] == "Booked"
    assert result["body"] == "Join at https://example.com/studio"
    assert result["tailored"] is False
    assert "safety validation" in result["tailoring_notice"]


def test_acceptance_template_uses_guest_booking_link(monkeypatch, temp_db):
    """Accepted-guest email previews should include the guest-specific booking link."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_smtp(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_acceptance_template(self, guest_name, custom_message="", booking_url=""):
            return {
                "subject": "Accepted",
                "body": f"{guest_name} -> {booking_url}",
            }

        def get_rejection_template(self, guest_name, custom_message=""):
            return {"subject": "Declined", "body": "No"}

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amina Hart", "email": "amina@example.com"})

    template = service.get_guest_decision_email_template(guest["id"], "accepted")

    assert "token=" in template["body"]
    saved_guest = service.database.get_guest_by_id(guest["id"])
    assert saved_guest["booking_token"]


def test_public_booking_context_and_slots_for_accepted_guest(monkeypatch, temp_db):
    """Accepted guests should receive a tokenized booking page with available slots."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)
    monkeypatch.setattr(GuestWebService, "_booking_days_ahead", staticmethod(lambda: 2))
    monkeypatch.setattr(GuestWebService, "_booking_min_notice_hours", staticmethod(lambda: 0))
    monkeypatch.setattr(GuestWebService, "_booking_slot_weekdays", staticmethod(lambda: tuple(range(7))))

    tz_name = service._booking_timezone_name()
    tz_obj = ZoneInfo(tz_name)
    next_slot = (datetime.now(tz_obj) + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
    monkeypatch.setattr(GuestWebService, "_booking_slot_times", staticmethod(lambda: (next_slot.strftime("%H:%M"),)))

    context = service.get_public_booking_context(token)
    availability = service.list_public_booking_slots(token, limit=5)

    assert context["guest_name"] == "Jordan Rivers"
    assert context["existing_booking"] is None
    assert availability["slots"]
    assert availability["slots"][0]["timezone"] == tz_name


def test_booking_timezone_normalizes_browser_indianapolis_alias():
    """Browser-reported IANA links should resolve on runtimes with canonical-only tzdata."""
    assert GuestWebService._resolve_booking_timezone_name("America/Indianapolis") == "America/Indiana/Indianapolis"


def test_booking_timezone_still_rejects_unknown_identifiers():
    """Alias compatibility must not weaken timezone validation."""
    with pytest.raises(WebInterfaceError, match="Timezone is invalid"):
        GuestWebService._resolve_booking_timezone_name("America/Definitely_Not_A_Timezone")


def test_public_booking_slots_include_month_window_metadata(monkeypatch, temp_db):
    """Booking availability should expose the configured month window for the guest-facing calendar."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])

    monkeypatch.setenv(BOOKING_MONTHS_AHEAD_ENV_VAR, "4")
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)
    monkeypatch.setattr(GuestWebService, "_booking_min_notice_hours", staticmethod(lambda: 0))
    monkeypatch.setattr(GuestWebService, "_booking_slot_weekdays", staticmethod(lambda: tuple(range(7))))

    tz_obj = ZoneInfo(service._booking_timezone_name())
    next_slot = (datetime.now(tz_obj) + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
    monkeypatch.setattr(GuestWebService, "_booking_slot_times", staticmethod(lambda: (next_slot.strftime("%H:%M"),)))

    availability = service.list_public_booking_slots(token, limit=5)

    assert availability["booking_window"]["months_ahead"] == 4
    assert availability["booking_window"]["days_ahead"] >= 120


def test_guest_booking_override_is_saved_and_serialized(temp_db):
    """Guest-specific booking overrides should persist as structured guest metadata."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})

    updated = service.update_guest(
        guest["id"],
        {
            "full_name": "Jordan Rivers",
            "booking_override": {
                "timezone": "America/Phoenix",
                "weekdays": "WE",
                "slot_times": "10:00,14:00",
                "days_ahead": "30",
                "min_notice_hours": "12",
            },
        },
    )

    assert updated["booking_override"]["timezone"] == "America/Phoenix"
    assert updated["booking_override"]["weekdays"] == ["WE"]
    assert updated["booking_override"]["slot_times"] == ["10:00", "14:00"]
    assert updated["booking_override"]["days_ahead"] == 30
    assert updated["booking_override"]["min_notice_hours"] == 12


def test_guest_booking_override_update_refreshes_guest_list_cache(temp_db):
    """The dashboard guest list should show booking override edits immediately after saving."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    service.list_guests(skip_expensive_enrichment=True)

    service.update_guest(
        guest["id"],
        {
            "full_name": "Jordan Rivers",
            "booking_override": {
                "timezone": "America/Phoenix",
                "weekdays": "WE",
                "slot_times": "10:00",
            },
        },
    )

    refreshed = service.list_guests(skip_expensive_enrichment=True)
    saved_guest = next(item for item in refreshed["guests"] if item["id"] == guest["id"])
    assert saved_guest["booking_override"]["timezone"] == "America/Phoenix"
    assert saved_guest["booking_override"]["weekdays"] == ["WE"]
    assert saved_guest["booking_override"]["slot_times"] == ["10:00"]


def test_public_booking_uses_guest_specific_booking_override(monkeypatch, temp_db):
    """A guest override should narrow booking availability without changing the global schedule."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    service.update_guest_status(guest["id"], "accepted")
    service.update_guest(
        guest["id"],
        {
            "full_name": "Jordan Rivers",
            "booking_override": {
                "timezone": "America/Phoenix",
                "weekdays": "WE",
                "slot_times": "10:00,14:00",
                "days_ahead": "21",
                "min_notice_hours": "2",
            },
        },
    )
    token = service._ensure_guest_booking_token(guest["id"])

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)

    context = service.get_public_booking_context(token)
    availability = service.list_public_booking_slots(token, limit=8)
    override_tz = ZoneInfo("America/Phoenix")

    assert context["booking_timezone"] == "America/Phoenix"
    assert context["booking_override_active"] is True
    assert availability["booking_timezone"] == "America/Phoenix"
    assert availability["booking_override_active"] is True
    assert availability["slots"]
    for slot in availability["slots"]:
        assert slot["timezone"] == "America/Phoenix"
        slot_local = datetime.fromisoformat(slot["start"].replace("Z", "+00:00")).astimezone(override_tz)
        assert slot_local.weekday() == 2
        assert slot_local.strftime("%H:%M") in {"10:00", "14:00"}


def test_public_booking_context_handles_naive_interview_datetimes(monkeypatch, temp_db):
    """Public booking reads should not crash when an existing interview uses a naive datetime string."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)
    service.create_interview(
        {
            "guest_id": guest["id"],
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Jordan Rivers and Tobi Ojekunle",
            "scheduled_for": "2099-06-11 20:00:00",
            "timezone": "Europe/Berlin",
            "status": "scheduled",
        }
    )

    context = service.get_public_booking_context(token)
    availability = service.list_public_booking_slots(token)

    assert context["existing_booking"]["title"] == "Jordan Rivers and Tobi Ojekunle"
    assert availability["existing_booking"]["title"] == "Jordan Rivers and Tobi Ojekunle"


def test_public_booking_context_invalid_token_has_recovery_message(temp_db):
    """Expired booking links should return a warm recovery message."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError) as exc:
        service.get_public_booking_context("not-a-real-token")

    assert "expired or is no longer active" in str(exc.value)
    assert "fresh personal link" in str(exc.value)


def test_booking_slot_buffer_only_blocks_nearby_conflicts(monkeypatch, temp_db):
    """Availability should only be blocked when an event overlaps the configured slot plus buffer."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)
    monkeypatch.setattr(GuestWebService, "_booking_days_ahead", staticmethod(lambda: 1))
    monkeypatch.setattr(GuestWebService, "_booking_min_notice_hours", staticmethod(lambda: 0))
    monkeypatch.setattr(GuestWebService, "_booking_slot_weekdays", staticmethod(lambda: tuple(range(7))))
    monkeypatch.setattr(GuestWebService, "_booking_slot_times", staticmethod(lambda: ("10:00", "17:00")))
    monkeypatch.setattr(GuestWebService, "_booking_buffer_minutes", staticmethod(lambda: 15))

    tz_name = service._booking_timezone_name()
    tz_obj = ZoneInfo(tz_name)
    candidate_day = (datetime.now(tz_obj) + timedelta(days=1)).date()
    blocked_start = datetime(candidate_day.year, candidate_day.month, candidate_day.day, 9, 50, tzinfo=tz_obj)
    safe_start = datetime(candidate_day.year, candidate_day.month, candidate_day.day, 13, 0, tzinfo=tz_obj)

    service.create_interview(
        {
            "guest_name": "Already Busy",
            "guest_email": "busy@example.com",
            "title": "Busy slot",
            "scheduled_for": blocked_start.astimezone(timezone.utc).isoformat(),
            "timezone": tz_name,
        }
    )
    service.create_interview(
        {
            "guest_name": "Later Meeting",
            "guest_email": "later@example.com",
            "title": "Unrelated event",
            "scheduled_for": safe_start.astimezone(timezone.utc).isoformat(),
            "timezone": tz_name,
        }
    )

    availability = service.list_public_booking_slots(token)
    slot_times = {
        slot_start.strftime("%H:%M")
        for item in availability["slots"]
        for slot_start in [datetime.fromisoformat(item["start"].replace("Z", "+00:00")).astimezone(tz_obj)]
        if slot_start.date() == candidate_day
    }

    assert "10:00" not in slot_times
    assert "17:00" in slot_times
    assert availability["conflict_buffer_minutes"] == 15
    conflict_times = {
        datetime.fromisoformat(item["start"].replace("Z", "+00:00")).astimezone(tz_obj).strftime("%H:%M")
        for item in availability["conflicts"]
        if datetime.fromisoformat(item["start"].replace("Z", "+00:00")).astimezone(tz_obj).date() == candidate_day
    }
    assert "10:00" in conflict_times


def test_public_booking_blocks_all_day_calendar_holds(monkeypatch, temp_db):
    """An all-day away or out-of-office event must make every slot on that date unavailable."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])
    booking_timezone = ZoneInfo(service._booking_timezone_name())
    away_date = (datetime.now(booking_timezone) + timedelta(days=1)).date()

    class StubCalendarClient:
        def list_busy_events(self, **kwargs):
            return [{
                "summary": "Away",
                "start": {"date": away_date.isoformat()},
                "end": {"date": (away_date + timedelta(days=1)).isoformat()},
            }]

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: StubCalendarClient())
    monkeypatch.setattr(GuestWebService, "_booking_days_ahead", staticmethod(lambda: 2))
    monkeypatch.setattr(GuestWebService, "_booking_min_notice_hours", staticmethod(lambda: 0))
    monkeypatch.setattr(GuestWebService, "_booking_slot_weekdays", staticmethod(lambda: tuple(range(7))))
    monkeypatch.setattr(GuestWebService, "_booking_slot_times", staticmethod(lambda: ("10:00", "17:00")))

    availability = service.list_public_booking_slots(token)
    offered_dates = {
        datetime.fromisoformat(item["start"]).astimezone(booking_timezone).date()
        for item in availability["slots"]
    }
    conflict_dates = {
        datetime.fromisoformat(item["start"]).astimezone(booking_timezone).date()
        for item in availability["conflicts"]
    }

    assert away_date not in offered_dates
    assert away_date in conflict_dates


def test_booking_conflict_buffer_is_saved_and_audited(temp_db):
    service = GuestWebService(temp_db.db_path)

    saved = service.save_booking_availability(
        {
            "timezone": "Europe/Berlin",
            "weekdays": ["TU", "WE"],
            "slot_times": ["17:00"],
            "days_ahead": 45,
            "min_notice_hours": 24,
            "conflict_buffer_minutes": 45,
            "blackouts": [],
        },
        actor="scheduler",
    )

    assert saved["conflict_buffer_minutes"] == 45
    events = temp_db.list_audit_events("booking_availability", "1")
    assert events[-1]["actor"] == "scheduler"
    assert events[-1]["event_type"] == "availability_updated"


def test_public_booking_creates_interview_calendar_event_and_confirmation(monkeypatch, temp_db):
    """Booking a public slot should create the interview, attach the calendar event, and send confirmation."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])

    scheduled_for = (datetime.now(timezone.utc) + timedelta(days=2)).replace(minute=0, second=0, microsecond=0).isoformat()

    monkeypatch.setattr(
        GuestWebService,
        "list_public_booking_slots",
        lambda self, booking_token, limit=12: {
            "guest_name": "Jordan Rivers",
            "booking_timezone": "Europe/Berlin",
            "existing_booking": None,
            "slots": [{"start": scheduled_for, "end": scheduled_for, "timezone": "Europe/Berlin"}],
        },
    )

    class StubCalendarClient:
        def create_event_from_interview(self, interview):
            assert interview["guest_name"] == "Jordan Rivers"
            return {"id": "google-event-1", "updated": "2026-04-07T12:00:00Z"}

    sent = {}

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: StubCalendarClient())
    monkeypatch.setattr(
        GuestWebService,
        "_send_booking_confirmation_email",
        lambda self, guest_payload, interview: sent.update({"guest": guest_payload["full_name"], "interview_id": interview["id"]}),
    )

    interview = service.create_public_booking(
        token,
        {
            "scheduled_for": scheduled_for,
            "timezone": "Europe/Berlin",
            "note": "Looking forward to it",
        },
    )

    saved = service.database.get_interview_by_id(interview["id"])
    assert saved is not None
    assert saved["guest_name"] == "Jordan Rivers"
    assert saved["timezone"] == "Europe/Berlin"
    assert saved["guest_timezone"] == "Europe/Berlin"
    assert saved["calendar_event_id"] == "google-event-1"
    assert saved["confirmation_status"] == "confirmed"
    assert "Booked through the Mirror Talk guest booking flow." in (saved["notes"] or "")
    assert "Guest browser timezone: Europe/Berlin" in (saved["notes"] or "")
    assert sent == {"guest": "Jordan Rivers", "interview_id": interview["id"]}


def test_public_booking_calendar_failure_removes_unconfirmed_local_booking(monkeypatch, temp_db):
    """A rejected calendar write must not leave a locally confirmed phantom booking."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Calendar Failure", "email": "failure@example.com"})
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])
    scheduled_for = (datetime.now(timezone.utc) + timedelta(days=2)).replace(minute=0, second=0, microsecond=0).isoformat()
    monkeypatch.setattr(
        GuestWebService,
        "list_public_booking_slots",
        lambda self, booking_token, limit=None: {"slots": [{"start": scheduled_for, "end": scheduled_for}]},
    )

    class FailingCalendarClient:
        def create_event_from_interview(self, interview):
            raise GoogleCalendarSyncError("Calendar rejected the event")

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: FailingCalendarClient())

    with pytest.raises(WebInterfaceError, match="Calendar rejected"):
        service.create_public_booking(token, {"scheduled_for": scheduled_for, "timezone": "Europe/Berlin"})

    assert temp_db.list_interviews() == []
    deleted = temp_db.list_audit_events("interview", "1")
    assert deleted[0]["event_type"] == "deleted"
    assert deleted[0]["source"] == "public_booking"


def test_public_booking_atomically_rejects_an_already_claimed_slot(monkeypatch, temp_db):
    """The database write boundary must reject two guests claiming the same instant."""
    service = GuestWebService(temp_db.db_path)
    scheduled_for = (datetime.now(timezone.utc) + timedelta(days=3)).replace(minute=0, second=0, microsecond=0).isoformat()
    monkeypatch.setattr(
        GuestWebService,
        "list_public_booking_slots",
        lambda self, booking_token, limit=None: {"slots": [{"start": scheduled_for, "end": scheduled_for}]},
    )
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)
    monkeypatch.setattr(
        GuestWebService,
        "_send_booking_confirmation_email",
        lambda self, guest, interview: {"status": "queued", "message": "Queued."},
    )

    tokens = []
    for name, email in (("First Guest", "first@example.com"), ("Second Guest", "second@example.com")):
        guest = service.create_guest({"full_name": name, "email": email})
        service.update_guest_status(guest["id"], "accepted")
        tokens.append(service._ensure_guest_booking_token(guest["id"]))

    service.create_public_booking(tokens[0], {"scheduled_for": scheduled_for, "timezone": "Europe/Berlin"})
    with pytest.raises(WebInterfaceError, match="just booked"):
        service.create_public_booking(tokens[1], {"scheduled_for": scheduled_for, "timezone": "Europe/Berlin"})

    assert len(temp_db.list_interviews()) == 1


def test_concurrent_public_bookings_create_only_one_interview(monkeypatch, temp_db):
    """Simultaneous requests sharing an availability snapshot must produce one winner."""
    scheduled_for = (datetime.now(timezone.utc) + timedelta(days=4)).replace(minute=0, second=0, microsecond=0).isoformat()
    services = [GuestWebService(temp_db.db_path), GuestWebService(temp_db.db_path)]
    tokens = []
    for service, (name, email) in zip(services, (("First Guest", "first@example.com"), ("Second Guest", "second@example.com"))):
        guest = service.create_guest({"full_name": name, "email": email})
        service.update_guest_status(guest["id"], "accepted")
        tokens.append(service._ensure_guest_booking_token(guest["id"]))

    arrivals = Barrier(2)

    def shared_snapshot(self, booking_token, limit=None):
        arrivals.wait(timeout=5)
        return {"slots": [{"start": scheduled_for, "end": scheduled_for}]}

    monkeypatch.setattr(GuestWebService, "list_public_booking_slots", shared_snapshot)
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)
    monkeypatch.setattr(
        GuestWebService,
        "_send_booking_confirmation_email",
        lambda self, guest, interview: {"status": "queued", "message": "Queued."},
    )

    def book(index):
        try:
            services[index].create_public_booking(
                tokens[index], {"scheduled_for": scheduled_for, "timezone": "Europe/Berlin"}
            )
            return "created"
        except WebInterfaceError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(book, range(2)))

    assert outcomes.count("created") == 1
    assert sum("just booked" in outcome for outcome in outcomes) == 1
    assert len(temp_db.list_interviews()) == 1


def test_public_booking_repairs_existing_interview_without_calendar_event(monkeypatch, temp_db):
    """Booking confirmation should repair a matching future interview that is missing its calendar link."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
        }
    )
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])

    scheduled_for = (datetime.now(timezone.utc) + timedelta(days=3)).replace(minute=0, second=0, microsecond=0).isoformat()
    existing = service.create_interview(
        {
            "guest_id": guest["id"],
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Jordan Rivers and Tobi Ojekunle",
            "scheduled_for": scheduled_for,
            "timezone": "Europe/Berlin",
            "status": "scheduled",
            "confirmation_status": "pending",
        }
    )

    class StubCalendarClient:
        def create_event_from_interview(self, interview):
            assert interview["id"] == existing["id"]
            return {"id": "google-event-repaired", "updated": "2026-04-26T12:00:00Z"}

    sent = {}

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: StubCalendarClient())
    monkeypatch.setattr(
        GuestWebService,
        "_send_booking_confirmation_email",
        lambda self, guest_payload, interview: sent.update({"guest": guest_payload["full_name"], "interview_id": interview["id"]}),
    )

    interview = service.create_public_booking(
        token,
        {
            "scheduled_for": scheduled_for,
            "timezone": "America/Toronto",
            "note": "Please keep this booking active",
        },
    )

    saved = service.database.get_interview_by_id(existing["id"])
    assert interview["id"] == existing["id"]
    assert saved["calendar_event_id"] == "google-event-repaired"
    assert saved["confirmation_status"] == "confirmed"
    assert saved["timezone"] == "Europe/Berlin"
    assert saved["guest_timezone"] == "America/Toronto"
    assert "Calendar invite repaired through the Mirror Talk guest booking flow." in (saved["notes"] or "")
    assert "Guest browser timezone: America/Toronto" in (saved["notes"] or "")
    assert sent == {"guest": "Jordan Rivers", "interview_id": existing["id"]}


def test_unavailable_booking_confirmation_is_visible_in_delivery_health(temp_db):
    """A booking without a recipient must not disappear from operator review."""
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": "2026-08-20 18:00:00",
            "timezone": "Europe/Berlin",
        }
    )

    delivery = service._send_booking_confirmation_email({}, interview)

    assert delivery["status"] == "unavailable"
    operations = service.list_operations()
    assert operations["outbox"]["health"]["preflight_failed"] == 1
    failure = operations["outbox"]["failures"][-1]
    assert failure["interview_id"] == interview["id"]
    assert failure["failure_source"] == "preflight"
    assert "missing guest email address" in failure["last_error"]


def test_agency_representative_is_snapshotted_in_booking_confirmation_outbox(monkeypatch, temp_db):
    """A referral representative must remain in CC for immediate delivery and later retries."""
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setattr(service, "_send_guest_self_application_request_email", lambda *args, **kwargs: None)
    referred = service.create_intake_submission(
        {
            "application_role": "on_behalf",
            "agency_name": "Bright Talent Agency",
            "agency_email": "agent@brighttalent.example",
            "represented_guest_name": "Amar Dhall",
            "represented_guest_email": "amar@example.com",
        }
    )
    interview = service.create_interview(
        {
            "guest_id": referred["id"],
            "guest_name": "Amar Dhall",
            "guest_email": "amar@example.com",
            "scheduled_for": "2026-12-10T17:00:00+00:00",
            "timezone": "Europe/Berlin",
            "status": "scheduled",
        }
    )

    delivery = service._send_booking_confirmation_email(referred, interview, queue_only=True)

    assert delivery["status"] == "queued"
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT sent_to, cc_json FROM email_outbox WHERE interview_id = ? AND email_type = 'booking_confirmation'",
            (interview["id"],),
        ).fetchone()
    assert row[0] == "amar@example.com"
    assert json.loads(row[1]) == ["agent@brighttalent.example"]


def test_representative_cc_policy_covers_every_guest_facing_email(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setattr(service, "_send_guest_self_application_request_email", lambda *args, **kwargs: None)
    guest = service.create_intake_submission(
        {
            "application_role": "on_behalf",
            "agency_name": "Bright Talent Agency",
            "agency_email": "agent@brighttalent.example",
            "represented_guest_name": "Amar Dhall",
            "represented_guest_email": "amar@example.com",
        }
    )
    service.database.upsert_guest_communication_contact(
        guest["id"], email="agent@brighttalent.example", name="Bright Talent Agency"
    )
    service.database.upsert_guest_communication_contact(
        guest["id"], email="manager@brighttalent.example", name="Account Manager"
    )
    interview = service.create_interview(
        {
            "guest_id": guest["id"], "guest_name": "Amar Dhall", "guest_email": "amar@example.com",
            "scheduled_for": "2026-12-10T17:00:00+00:00", "timezone": "Europe/Berlin",
        }
    )
    episode = service.create_episode(
        {
            "interview_id": interview["id"], "guest_name": "Amar Dhall",
            "guest_email": "amar@example.com", "episode_title": "A thoughtful conversation",
        }
    )

    expected = ["agent@brighttalent.example", "manager@brighttalent.example"]
    for email_type in (
        "accepted", "application_request", "booking_link", "booking_confirmation",
        "reminder", "reschedule", "cancellation",
        "appreciation", "released_episode", "release_heads_up",
        "intake_confirmation", "rejected",
    ):
        assert service._representative_cc_for_record(interview, email_type=email_type) == expected
        assert service._representative_cc_for_record(episode, email_type=email_type) == expected

    assert service._representative_cc_recipients(guest, email_type="intake_confirmation") == expected
    assert service._representative_cc_recipients(guest, email_type="rejected") == expected


def test_intake_confirmation_snapshots_all_representatives_in_cc(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setattr(service, "_send_guest_self_application_request_email", lambda *args, **kwargs: None)
    guest = service.create_intake_submission(
        {
            "application_role": "on_behalf",
            "agency_name": "Bright Talent Agency",
            "agency_email": "agent@brighttalent.example",
            "represented_guest_name": "Amar Dhall",
            "represented_guest_email": "amar@example.com",
        }
    )
    service.database.upsert_guest_communication_contact(
        guest["id"], email="agent@brighttalent.example", name="Bright Talent Agency"
    )
    service.database.upsert_guest_communication_contact(
        guest["id"], email="manager@brighttalent.example", name="Account Manager"
    )

    class StubEmailManager:
        resend_api_key = "re_test"
        last_error = ""

        def is_configured(self):
            return True

        def get_intake_confirmation_template(self, guest_name):
            return {"subject": "Application received", "body": f"Thank you, {guest_name}."}

        def send_email(self, to_email, subject, body, **kwargs):
            return True

    monkeypatch.setattr(service, "_build_email_manager", lambda: StubEmailManager())
    service._send_intake_confirmation_email(guest)

    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT cc_json FROM email_outbox WHERE email_type = 'intake_confirmation' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert json.loads(row[0]) == ["agent@brighttalent.example", "manager@brighttalent.example"]


def test_representative_contact_survives_guest_personal_intake(monkeypatch, temp_db):
    """Replacing the referral payload with the guest's intake must not erase the agent relationship."""
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setattr(service, "_send_guest_self_application_request_email", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_send_intake_confirmation_email", lambda *args, **kwargs: None)
    referred = service.create_intake_submission(
        {
            "application_role": "on_behalf",
            "agency_name": "Bright Talent Agency",
            "agency_email": "agent@brighttalent.example",
            "represented_guest_name": "Amar Dhall",
            "represented_guest_email": "amar@example.com",
        }
    )

    # Public referrals do not attach representatives. An operator may attach an
    # explicit representative contact afterwards.
    service.database.upsert_guest_communication_contact(
        referred["id"], email="agent@brighttalent.example", name="Bright Talent Agency"
    )

    completed = service.create_intake_submission(
        {
            **SELF_INTAKE_DEFAULTS,
            "full_name": "Amar Dhall",
            "email": "amar@example.com",
            "background": "I help leaders build resilient, thoughtful organizations through research and coaching.",
            "profession": "Author, researcher, and leadership coach working with purpose-driven teams.",
            "passionate_topics": "Resilience, leadership, purpose, and sustainable personal growth.",
            "message": "Small intentional practices can create lasting change in people and organizations.",
        }
    )

    assert completed["id"] == referred["id"]
    assert completed["original_file_name"] == AGENCY_REFERRAL_SOURCE_NAME
    assert service._representative_cc_recipients(completed, email_type="booking_confirmation") == [
        "agent@brighttalent.example"
    ]
    contacts = temp_db.list_guest_communication_contacts(referred["id"])
    assert [(contact["name"], contact["email"]) for contact in contacts] == [
        ("Bright Talent Agency", "agent@brighttalent.example")
    ]


def test_public_booking_queues_confirmation_email_after_retry_failure(monkeypatch, temp_db):
    """Public bookings should still succeed if the confirmation email has to be queued after retries."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])

    scheduled_for = (datetime.now(timezone.utc) + timedelta(days=2)).replace(minute=0, second=0, microsecond=0).isoformat()

    monkeypatch.setattr(
        GuestWebService,
        "list_public_booking_slots",
        lambda self, booking_token, limit=12: {
            "guest_name": "Jordan Rivers",
            "booking_timezone": "Europe/Berlin",
            "existing_booking": None,
            "slots": [{"start": scheduled_for, "end": scheduled_for, "timezone": "Europe/Berlin"}],
        },
    )

    class StubCalendarClient:
        def create_event_from_interview(self, interview):
            return {"id": "google-event-1", "updated": "2026-04-07T12:00:00Z"}

    class StubEmailManager:
        def __init__(self):
            self.calls = 0
            self.last_error = "SMTP rejected the message"
            self.resend_api_key = "re_test"
            self.build_calendar_invite = EmailManager.build_calendar_invite

        def configure_resend(self, **kwargs):
            return None

        def is_configured(self):
            return True

        def get_booking_confirmation_template(self, guest_name, scheduled_for, timezone_label, join_url):
            return {"subject": "Your Soulful Conversation is booked", "body": "Here is your confirmation."}

        def send_booking_confirmation_email(self, guest_name, to_email, scheduled_for, timezone_label, join_url, idempotency_key=""):
            self.calls += 1
            return False

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: StubCalendarClient())

    interview = service.create_public_booking(
        token,
        {
            "scheduled_for": scheduled_for,
            "timezone": "Europe/Berlin",
            "note": "Looking forward to it",
        },
    )

    saved = service.database.get_interview_by_id(interview["id"])
    assert saved is not None
    assert saved["confirmation_status"] == "confirmed"
    assert interview["booking_confirmation"] == {
        "status": "queued",
        "message": "Your booking is confirmed. We are preparing your confirmation email and calendar invite now.",
    }

    with sqlite3.connect(temp_db.db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM email_outbox ORDER BY id DESC LIMIT 1").fetchone()
        assert row is not None
        assert row["email_type"] == "booking_confirmation"
        assert row["status"] == "retrying"
        assert row["sent_to"] == "jordan@example.com"

    log_entries = temp_db.get_reminder_log(interview["id"])
    assert any(entry["reminder_type"] == "booking_confirmation" and entry["status"] == "queued" for entry in log_entries)


def test_public_booking_retries_confirmation_email_successfully(monkeypatch, temp_db):
    """Public bookings should use retries before falling back to the queue."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest(
        {
            "full_name": "Jordan Rivers",
            "email": "jordan@example.com",
            "website": "https://jordan.example.com",
        }
    )
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])

    scheduled_for = (datetime.now(timezone.utc) + timedelta(days=2)).replace(minute=0, second=0, microsecond=0).isoformat()

    monkeypatch.setattr(
        GuestWebService,
        "list_public_booking_slots",
        lambda self, booking_token, limit=12: {
            "guest_name": "Jordan Rivers",
            "booking_timezone": "Europe/Berlin",
            "existing_booking": None,
            "slots": [{"start": scheduled_for, "end": scheduled_for, "timezone": "Europe/Berlin"}],
        },
    )

    class StubCalendarClient:
        def create_event_from_interview(self, interview):
            return {"id": "google-event-1", "updated": "2026-04-07T12:00:00Z"}

    class StubEmailManager:
        def __init__(self):
            self.calls = 0
            self.last_error = ""
            self.resend_api_key = "re_test"
            self.build_calendar_invite = EmailManager.build_calendar_invite

        def configure_resend(self, **kwargs):
            return None

        def is_configured(self):
            return True

        def get_booking_confirmation_template(self, guest_name, scheduled_for, timezone_label, join_url):
            return {"subject": "Your Soulful Conversation is booked", "body": "Here is your confirmation."}

        def send_booking_confirmation_email(self, guest_name, to_email, scheduled_for, timezone_label, join_url, idempotency_key=""):
            self.calls += 1
            return self.calls >= 2

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: StubCalendarClient())

    interview = service.create_public_booking(
        token,
        {
            "scheduled_for": scheduled_for,
            "timezone": "Europe/Berlin",
            "note": "Looking forward to it",
        },
    )

    saved = service.database.get_interview_by_id(interview["id"])
    assert saved is not None
    assert saved["confirmation_status"] == "confirmed"
    assert interview["booking_confirmation"] == {
        "status": "queued",
        "message": "Your booking is confirmed. We are preparing your confirmation email and calendar invite now.",
    }

    with sqlite3.connect(temp_db.db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT COUNT(*) FROM email_outbox").fetchone()
        assert row[0] == 1

    log_entries = temp_db.get_reminder_log(interview["id"])
    assert any(entry["reminder_type"] == "booking_confirmation" and entry["status"] == "queued" for entry in log_entries)


def test_pending_booking_confirmation_outbox_can_be_drained(monkeypatch, temp_db):
    """Queued booking confirmations should be deliverable later through the outbox processor."""
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": "2026-04-20 18:00:00",
            "timezone": "Europe/Berlin",
        }
    )

    temp_db.enqueue_email_outbox(
        interview_id=interview["id"],
        email_type="booking_confirmation",
        sent_to="jordan@example.com",
        subject="Your Soulful Conversation is booked",
        body="Here is your confirmation.",
        attachments_json=json.dumps(
            [
                {
                    "filename": "mirror-talk-booking.ics",
                    "content_b64": "QkVHSU46VkNBTEVOREFS",
                }
            ]
        ),
        next_attempt_at="2000-01-01 00:00:00",
    )

    captured = {}

    class StubEmailManager:
        def __init__(self):
            self.last_error = ""
            self.resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            return None

        def is_configured(self):
            return True

        def send_email(self, to_email, subject, body, attachments=None, idempotency_key=""):
            captured["to_email"] = to_email
            captured["subject"] = subject
            captured["attachments"] = attachments or []
            captured["idempotency_key"] = idempotency_key
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)

    result = service.process_pending_email_outbox(limit=5)

    assert result["sent"] == 1
    assert captured["to_email"] == "jordan@example.com"
    assert captured["attachments"][0]["filename"] == "mirror-talk-booking.ics"
    assert temp_db.get_email_outbox_count() == 0

    log_entries = temp_db.get_reminder_log(interview["id"])
    assert any(entry["reminder_type"] == "booking_confirmation" and entry["status"] == "sent" for entry in log_entries)


def test_outbox_worker_recovers_public_booking_that_never_entered_delivery_pipeline(monkeypatch, temp_db):
    """A crash after saving a public booking must not permanently lose its confirmation."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    interview = service.create_interview(
        {
            "guest_id": guest["id"],
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
            "timezone": "Europe/Berlin",
            "confirmation_status": "confirmed",
            "notes": "Booked through the Mirror Talk guest booking flow.",
        }
    )
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute("UPDATE schema_migrations SET applied_at = datetime('now', '-1 day') WHERE version = 34")
        conn.execute("UPDATE interviews SET created_at = datetime('now', '-10 minutes') WHERE id = ?", (interview["id"],))
        conn.commit()

    class StubEmailManager:
        last_error = ""
        resend_api_key = "re_test"
        build_calendar_invite = staticmethod(EmailManager.build_calendar_invite)

        def is_configured(self):
            return True

        def get_booking_confirmation_template(self, guest_name, scheduled_for, timezone_label, join_url):
            return {"subject": "Your Soulful Conversation is booked", "body": "Confirmation"}

        def send_booking_confirmation_email(self, *args, **kwargs):
            return True

        def send_email(self, *args, **kwargs):
            return True

    manager = StubEmailManager()
    monkeypatch.setattr(service, "_build_email_manager", lambda: manager)

    result = service.process_pending_email_outbox(limit=5)

    assert result["recovered_queued"] == 1
    assert result["checked"] == 1
    assert result["sent"] == 1
    log_entries = temp_db.get_reminder_log(interview["id"])
    assert [entry["status"] for entry in log_entries if entry["reminder_type"] == "booking_confirmation"] == ["sent", "queued"]


def test_public_booking_missing_calendar_event_is_alerted_and_can_be_repaired(monkeypatch, temp_db):
    """Operators should see and explicitly repair a partial calendar booking."""
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
            "timezone": "Europe/Berlin",
            "confirmation_status": "confirmed",
            "notes": "Booked through the Mirror Talk guest booking flow.",
        }
    )

    alerts = service.list_operations()["booking_alerts"]
    assert [item["id"] for item in alerts["calendar_missing"]] == [interview["id"]]

    class StubCalendarClient:
        def create_event_from_interview(self, candidate):
            assert candidate["id"] == interview["id"]
            return {"id": "google-recovered-1", "updated": "2026-09-27T12:00:00Z"}

    monkeypatch.setattr(service, "_build_google_calendar_client", lambda: StubCalendarClient())
    repaired = service.create_interview_google_calendar_event(interview["id"])

    assert repaired["calendar_event_id"] == "google-recovered-1"
    assert service.list_operations()["booking_alerts"]["calendar_missing"] == []


def test_public_reschedule_updates_existing_interview(monkeypatch, temp_db):
    """A reschedule link should update the same interview record and refresh its calendar linkage."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Jordan Rivers", "email": "jordan@example.com"})
    original_start = (datetime.now(timezone.utc) + timedelta(days=5)).replace(minute=0, second=0, microsecond=0).isoformat()
    new_start = (datetime.now(timezone.utc) + timedelta(days=7)).replace(minute=0, second=0, microsecond=0).isoformat()
    interview = service.create_interview(
        {
            "guest_id": guest["id"],
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": original_start,
            "timezone": "Europe/Berlin",
            "join_url": "https://riverside.fm/example",
            "calendar_event_id": "google-event-1",
            "status": "scheduled",
            "confirmation_status": "reschedule_requested",
        }
    )
    token = service._ensure_interview_reschedule_token(interview["id"])

    monkeypatch.setattr(
        GuestWebService,
        "list_public_booking_slots",
        lambda self, booking_token, limit=None: {
            "guest_name": "Jordan Rivers",
            "booking_timezone": "Europe/Berlin",
            "existing_booking": service._serialize_public_booking_interview(interview),
            "reschedule_mode": True,
            "slots": [{"start": new_start, "end": new_start, "timezone": "Europe/Berlin"}],
        },
    )

    class StubCalendarClient:
        def update_event_from_interview(self, payload):
            assert payload["id"] == interview["id"]
            assert payload["scheduled_for"] == new_start
            return {"id": "google-event-1", "updated": "2026-04-26T15:00:00Z"}

    sent = {}
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: StubCalendarClient())
    monkeypatch.setattr(
        GuestWebService,
        "_send_booking_confirmation_email",
        lambda self, guest_payload, updated_interview: (
            sent.update({"guest": guest_payload["full_name"], "interview_id": updated_interview["id"]})
            or {"status": "sent", "message": "Your confirmation email and calendar invite have been accepted for delivery."}
        ),
    )

    result = service.create_public_booking(
        token,
        {
            "scheduled_for": new_start,
            "timezone": "America/Toronto",
            "note": "Wednesday works better",
        },
    )

    saved = service.database.get_interview_by_id(interview["id"])
    assert result["id"] == interview["id"]
    assert saved["scheduled_for"] == new_start
    assert saved["timezone"] == "Europe/Berlin"
    assert saved["guest_timezone"] == "America/Toronto"
    assert saved["confirmation_status"] == "confirmed"
    assert saved["reschedule_token"] is None
    assert "Rescheduled through the Mirror Talk guest booking flow." in (saved["notes"] or "")
    assert "Guest browser timezone: America/Toronto" in (saved["notes"] or "")
    assert sent == {"guest": "Jordan Rivers", "interview_id": interview["id"]}
    assert result["booking_confirmation"]["status"] == "sent"


def test_public_reschedule_link_exposes_and_accepts_specific_proposal(monkeypatch, temp_db):
    """The secure guest link should show an offered time and allow direct confirmation."""
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)
    guest = service.create_guest({"full_name": "Richard Riccardi", "email": "richard@example.com"})
    original_start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(second=0, microsecond=0).isoformat()
    proposed_start = (datetime.now(timezone.utc) + timedelta(days=5)).replace(minute=17, second=0, microsecond=0)
    proposed_iso = proposed_start.isoformat().replace("+00:00", "Z")
    interview = service.create_interview({
        "guest_id": guest["id"], "guest_name": "Richard Riccardi", "guest_email": "richard@example.com",
        "scheduled_for": original_start, "timezone": "Europe/Berlin", "status": "scheduled",
        "confirmation_status": "reschedule_requested",
    })
    token = service._ensure_interview_reschedule_token(interview["id"])
    proposal = temp_db.create_interview_reschedule_proposal(
        interview_id=interview["id"], mode="specific", timezone_name="Europe/Berlin",
        options=[proposed_iso], subject="Proposed time", body="Please confirm", created_by="operator",
    )

    context = service.get_public_booking_context(token)
    availability = service.list_public_booking_slots(token)

    assert context["reschedule_proposal"] == {
        "id": proposal["id"], "mode": "specific", "timezone": "Europe/Berlin", "options": [proposed_iso]
    }
    offered = availability["reschedule_proposal"]["options"][0]
    assert offered == {"start": proposed_iso, "available": True}
    assert any(item.get("proposed") and item["start"] == proposed_start.isoformat() for item in availability["slots"])

    class StubCalendarClient:
        def list_busy_events(self, **kwargs):
            return []

        def create_event_from_interview(self, payload):
            return {"id": "new-calendar-event", "updated": datetime.now(timezone.utc).isoformat()}

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: StubCalendarClient())
    monkeypatch.setattr(
        GuestWebService, "_send_booking_confirmation_email",
        lambda self, guest_payload, updated: {"status": "sent", "message": "Confirmation sent."},
    )
    result = service.create_public_booking(token, {"scheduled_for": proposed_start.isoformat(), "timezone": "Europe/Berlin"})

    assert result["scheduled_for"] == proposed_start.isoformat()
    assert temp_db.list_interview_reschedule_proposals(interview["id"])[0]["status"] == "accepted"


def test_public_reschedule_calendar_failure_keeps_original_booking_and_token(monkeypatch, temp_db):
    """A failed external calendar write must not partially confirm the reschedule locally."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Calendar Failure", "email": "failure@example.com"})
    original_start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(second=0, microsecond=0).isoformat()
    proposed_start = (datetime.now(timezone.utc) + timedelta(days=5)).replace(second=0, microsecond=0).isoformat()
    interview = service.create_interview({
        "guest_id": guest["id"], "guest_name": "Calendar Failure", "guest_email": "failure@example.com",
        "scheduled_for": original_start, "timezone": "Europe/Berlin", "status": "scheduled",
        "confirmation_status": "reschedule_requested",
    })
    token = service._ensure_interview_reschedule_token(interview["id"])
    proposal = temp_db.create_interview_reschedule_proposal(
        interview_id=interview["id"], mode="specific", timezone_name="Europe/Berlin",
        options=[proposed_start], subject="Proposed time", body="Please confirm", created_by="operator",
    )
    monkeypatch.setattr(
        GuestWebService,
        "list_public_booking_slots",
        lambda self, booking_token, limit=None: {"slots": [{"start": proposed_start, "end": proposed_start}]},
    )

    class FailingCalendarClient:
        def create_event_from_interview(self, payload):
            raise GoogleCalendarSyncError("Calendar rejected the event")

    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: FailingCalendarClient())

    with pytest.raises(WebInterfaceError, match="Calendar rejected"):
        service.create_public_booking(token, {"scheduled_for": proposed_start, "timezone": "Europe/Berlin"})

    saved = temp_db.get_interview_by_id(interview["id"])
    assert saved["scheduled_for"] == original_start
    assert saved["reschedule_token"] == token
    assert saved["confirmation_status"] == "reschedule_requested"
    assert temp_db.list_interview_reschedule_proposals(interview["id"])[0]["id"] == proposal["id"]
    assert temp_db.list_interview_reschedule_proposals(interview["id"])[0]["status"] == "sent"


def test_booking_confirmation_email_includes_calendar_invite(monkeypatch):
    """Booking confirmations should include an ICS invite attachment."""
    manager = EmailManager()
    captured = {}

    def fake_send_email(to_email, subject, body, attachments=None, idempotency_key=""):
        captured["to_email"] = to_email
        captured["subject"] = subject
        captured["body"] = body
        captured["attachments"] = attachments or []
        return True

    monkeypatch.setattr(manager, "send_email", fake_send_email)

    scheduled_for = datetime(2026, 4, 9, 17, 0, tzinfo=timezone.utc)
    sent = manager.send_booking_confirmation_email(
        "Jordan Rivers",
        "jordan@example.com",
        scheduled_for,
        "Europe/Berlin",
        "https://riverside.fm/studio/example",
    )

    assert sent is True
    assert captured["to_email"] == "jordan@example.com"
    assert len(captured["attachments"]) == 1
    attachment = captured["attachments"][0]
    assert attachment["filename"] == "mirror-talk-booking.ics"
    attachment_text = bytes(attachment["content"]).decode("utf-8")
    assert "BEGIN:VCALENDAR" in attachment_text
    assert "METHOD:REQUEST" in attachment_text
    assert "SUMMARY:Soulful Conversation with Jordan Rivers" in attachment_text
    assert "https://riverside.fm/studio/example" in attachment_text


def test_booking_confirmation_email_formats_time_in_booking_timezone():
    """Booking emails should display the interview date and time in the guest-facing booking timezone."""
    manager = EmailManager()

    template = manager.get_booking_confirmation_template(
        "Jordan Rivers",
        datetime(2026, 4, 9, 23, 30, tzinfo=timezone.utc),
        "Europe/Berlin",
        "https://riverside.fm/studio/example",
    )

    assert "Your Soulful Conversation is booked for Friday 10 April" == template["subject"]
    assert "- Date: Friday 10 April, 2026" in template["body"]
    assert "- Time: 01:30" in template["body"]
    assert "- Time zone: Europe/Berlin (your local time)" in template["body"]


def test_google_calendar_event_creation_requests_attendee_updates(monkeypatch):
    """New booking events should ask Google Calendar to send attendee invites."""
    captured = {}

    class StubResponse:
        ok = True
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"id": "event-123", "updated": "2026-04-07T20:00:00Z"}

    def fake_post(url, headers=None, params=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["params"] = params
        captured["json"] = json
        captured["timeout"] = timeout
        return StubResponse()

    monkeypatch.setattr("guest_database_manager.google_calendar_sync.requests.post", fake_post)
    monkeypatch.setattr(
        GoogleCalendarSyncClient,
        "_get_access_token",
        lambda self: "test-access-token",
    )

    client = GoogleCalendarSyncClient(
        client_id="client-id",
        client_secret="client-secret",
        refresh_token="refresh-token",
        calendar_id="mirror-talk@example.com",
    )
    result = client.create_event_from_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": "2026-04-09T17:00:00+00:00",
            "timezone": "Europe/Berlin",
            "join_url": "https://riverside.fm/studio/example",
        }
    )

    assert result["id"] == "event-123"
    assert captured["params"] == {"sendUpdates": "all"}
    assert captured["json"]["attendees"] == [{"email": "jordan@example.com", "displayName": "Jordan Rivers"}]


def test_web_service_can_send_custom_email_body(monkeypatch, temp_db):
    """Dashboard should be able to send an edited email subject/body from the composer."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_smtp(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_email(self, to_email, subject, body, idempotency_key=""):
            assert to_email == "amina@example.com"
            assert subject == "Custom Subject"
            assert body == "Custom Body"
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_SMTP_SERVER_ENV_VAR, "smtp.example.com")
    monkeypatch.setenv(EMAIL_SMTP_PORT_ENV_VAR, "587")
    monkeypatch.setenv(EMAIL_USERNAME_ENV_VAR, "mirror@example.com")
    monkeypatch.setenv(EMAIL_PASSWORD_ENV_VAR, "top-secret")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "mirror@example.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amina Hart", "email": "amina@example.com"})

    updated_guest = service.send_guest_decision_email_message(
        guest["id"],
        "accepted",
        subject="Custom Subject",
        body="Custom Body",
    )

    assert updated_guest["email_status"] == "accepted"


def test_web_service_can_send_custom_email_with_cc_recipients(monkeypatch, temp_db):
    """The dashboard composer keeps the guest in To and representatives in CC."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False

        def configure_smtp(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def send_email(self, to_email, subject, body, idempotency_key="", cc_emails=None):
            assert to_email == "amina@example.com"
            assert cc_emails == ["producer@example.com", "agent@example.org"]
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_SMTP_SERVER_ENV_VAR, "smtp.example.com")
    monkeypatch.setenv(EMAIL_SMTP_PORT_ENV_VAR, "587")
    monkeypatch.setenv(EMAIL_USERNAME_ENV_VAR, "mirror@example.com")
    monkeypatch.setenv(EMAIL_PASSWORD_ENV_VAR, "top-secret")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "mirror@example.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amina Hart", "email": "amina@example.com"})

    updated_guest = service.send_guest_decision_email_message(
        guest["id"],
        "accepted",
        subject="Custom Subject",
        body="Custom Body",
        additional_recipients=[" producer@example.com ", "AMINA@example.com", "agent@example.org"],
    )

    assert updated_guest["email_status"] == "accepted"


def test_web_service_rejects_invalid_additional_email_recipient(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amina Hart", "email": "amina@example.com"})

    with pytest.raises(WebInterfaceError, match="Invalid additional recipient"):
        service.send_guest_decision_email_message(
            guest["id"],
            "accepted",
            subject="Custom Subject",
            body="Custom Body",
            additional_recipients=["not-an-email"],
        )


def test_web_service_rejects_email_send_without_server_config(temp_db):
    """Hosted dashboard should not pretend email works when SMTP env vars are missing."""
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Amina Hart", "email": "amina@example.com"})

    with pytest.raises(WebInterfaceError):
        service.send_guest_decision_email(guest["id"], "accepted", "")


def test_web_service_can_create_interview_and_episode_records(temp_db):
    """Operations records should be created through the service layer without touching guest intake flows."""
    service = GuestWebService(temp_db.db_path)

    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Mirror Talk conversation",
            "scheduled_for": "2026-04-08 17:00:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "event_ops_1",
        }
    )
    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Healing Through Hard Seasons",
            "topic": "Healing",
            "category": "Personal Growth",
            "release_status": "scheduled",
            "production_status": "recorded",
        }
    )

    operations = service.list_operations()
    planning = service.list_planning()

    assert interview["calendar_event_id"] == "event_ops_1"
    assert episode["episode_title"] == "Healing Through Hard Seasons"
    assert len(operations["interviews"]) == 1
    assert len(planning["episodes"]) == 1


def test_operations_expose_known_episode_categories_for_guided_input(temp_db):
    """Episode entry should expose common categories from existing episode records."""
    service = GuestWebService(temp_db.db_path)

    service.create_episode(
        {
            "guest_name": "Guest One",
            "guest_email": "one@example.com",
            "episode_title": "Personal Growth Story",
            "topic": "Personal Growth Story",
            "category": "Personal Development",
        }
    )
    service.create_episode(
        {
            "guest_name": "Guest Two",
            "guest_email": "two@example.com",
            "episode_title": "Finance Story",
            "topic": "Finance Story",
            "category": "Finance",
        }
    )
    service.create_episode(
        {
            "guest_name": "Guest Three",
            "guest_email": "three@example.com",
            "episode_title": "Another Personal Growth Story",
            "topic": "Another Personal Growth Story",
            "category": "Personal Development",
        }
    )

    planning = service.list_planning()

    assert planning["available_categories"][:2] == ["Personal Development", "Finance"]


def test_operations_include_weekly_outreach_spotlight(temp_db):
    """Operations should surface the current release-cycle spotlight and daily focus."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Healing Through Hard Seasons",
            "topic": "Healing",
            "category": "Personal Development",
            "release_date": "2026-04-07T17:00",
            "release_status": "scheduled",
            "outreach_plan": {"tuesday_flagship_audio": True},
        }
    )

    operations = service.list_operations()

    assert operations["weekly_system"]["metrics"]
    assert operations["weekly_outreach"]["spotlight_episode"]["episode_title"] == "Healing Through Hard Seasons"
    assert operations["weekly_outreach"]["spotlight_summary"]["completed_count"] == 1
    assert operations["weekly_outreach"]["social_focus"][0]["day"] == "Tuesday"


def test_planning_stats_separate_release_overview_from_interview_ops(temp_db):
    """Planning payload should expose episode-specific overview stats on its own page."""
    service = GuestWebService(temp_db.db_path)

    service.create_episode(
        {
            "guest_name": "Released Guest",
            "guest_email": "released@example.com",
            "episode_title": "Released Episode",
            "topic": "Released Episode",
            "category": "Personal Development",
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
        }
    )
    service.create_episode(
        {
            "guest_name": "Scheduled Guest",
            "guest_email": "scheduled@example.com",
            "episode_title": "Scheduled Episode",
            "topic": "Scheduled Episode",
            "category": "Finance",
            "release_status": "scheduled",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Needs Assets Guest",
            "guest_email": "assets@example.com",
            "episode_title": "Needs Assets Episode",
            "topic": "Needs Assets Episode",
            "category": "Health",
            "release_status": "unplanned",
            "production_status": "recorded",
            "promotion_status": "needs_assets",
        }
    )

    planning = service.list_planning()

    assert planning["stats"]["episodes_total"] == 3
    assert planning["stats"]["episodes_released"] == 1
    assert planning["stats"]["episodes_scheduled"] == 1
    assert planning["stats"]["episodes_unreleased"] == 2
    assert planning["stats"]["episodes_promo_ready"] == 1
    assert planning["stats"]["episodes_need_assets"] == 1


def test_episode_recommendations_prefer_variety_and_ready_queue(temp_db):
    """Release recommendations should surface strong ready candidates for the next flagship slot."""
    service = GuestWebService(temp_db.db_path)

    service.create_episode(
        {
            "guest_name": "Released One",
            "guest_email": "one@example.com",
            "episode_title": "Personal Growth Story",
            "topic": "Personal Growth Story",
            "category": "Personal Development",
            "interview_date": "2026-01-01",
            "release_date": "2026-03-24",
            "release_status": "released",
            "production_status": "released",
        }
    )
    service.create_episode(
        {
            "guest_name": "Released Two",
            "guest_email": "two@example.com",
            "episode_title": "Confidence Reset",
            "topic": "Confidence Reset",
            "category": "Personal Development",
            "interview_date": "2026-01-07",
            "release_date": "2026-03-17",
            "release_status": "released",
            "production_status": "released",
        }
    )
    service.create_episode(
        {
            "guest_name": "Finance Guest",
            "guest_email": "finance@example.com",
            "episode_title": "Building Calm Under Pressure",
            "topic": "Building Calm Under Pressure",
            "category": "Finance",
            "interview_date": "2025-12-01",
            "production_status": "ready",
            "release_status": "unplanned",
        }
    )
    service.create_episode(
        {
            "guest_name": "Another Personal Development Guest",
            "guest_email": "pd@example.com",
            "episode_title": "Finding Balance",
            "topic": "Finding Balance",
            "category": "Personal Development",
            "interview_date": "2025-12-15",
            "production_status": "ready",
            "release_status": "unplanned",
        }
    )

    planning = service.list_planning()

    assert planning["recommendations"][0]["guest_name"] == "Finance Guest"
    assert planning["recommendations"][0]["recommended_release_date"].endswith("05:00:00")


def test_episode_recommendations_factor_seasonality_promo_readiness_and_guest_diversity(temp_db, monkeypatch):
    """The smarter planner should consider seasonal fit, promo readiness, and recent guest/category fatigue."""
    class PlanningDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 4, 4, 12, 0, 0)
            return value.replace(tzinfo=tz) if tz else value

    monkeypatch.setattr(web_interface, "datetime", PlanningDateTime)
    service = GuestWebService(temp_db.db_path)

    for offset in range(4):
        service.create_episode(
            {
                "guest_name": f"Recent Personal Development {offset}",
                "guest_email": f"recent{offset}@example.com",
                "episode_title": f"Personal Development Story {offset}",
                "topic": f"Personal Development Story {offset}",
                "category": "Personal Development",
                "interview_date": "2025-12-01",
                "release_date": f"2026-03-{24 - offset:02d}",
                "release_status": "released",
                "production_status": "released",
                "promotion_status": "released",
            }
        )

    service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "Anxiety and Renewal",
            "topic": "Healing anxiety and renewal in spring",
            "category": "Mental Health",
            "interview_date": "2025-11-15",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Recent Personal Development 1",
            "guest_email": "repeat@example.com",
            "episode_title": "Career Momentum Reset",
            "topic": "Career Momentum Reset",
            "category": "Personal Development",
            "interview_date": "2025-10-10",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Asset Missing Guest",
            "guest_email": "assets@example.com",
            "episode_title": "Spring Reset",
            "topic": "Spring Reset",
            "category": "Mental Health",
            "interview_date": "2025-11-01",
            "production_status": "ready",
            "promotion_status": "needs_assets",
        }
    )
    service.create_episode(
        {
            "guest_name": "Faith Leader",
            "guest_email": "faith@example.com",
            "episode_title": "Faith and Purpose in Leadership",
            "topic": "Faith, leadership, and purpose at work",
            "category": "Faith",
            "interview_date": "2025-11-20",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()
    top_recommendation = planning["recommendations"][0]
    jordan_recommendation = next(
        item for item in planning["recommendations"] if item["guest_name"] == "Jordan Rivers"
    )
    seasonal_recommendation = next(
        item for item in planning["recommendations"] if item["guest_name"] == "Faith Leader"
    )

    assert top_recommendation["guest_name"] in {"Jordan Rivers", "Faith Leader"}
    assert jordan_recommendation["promotion_status"] == "ready"
    assert jordan_recommendation["recommendation_reason"]
    assert top_recommendation["recommendation_reason"]
    assert seasonal_recommendation["recommendation_reason"]
    if seasonal_recommendation["seasonal_fit"]:
        assert seasonal_recommendation["seasonal_fit"]["month"] in {"April", "May"}
        assert (
            f"seasonal focus for {seasonal_recommendation['seasonal_fit']['month']}"
            in seasonal_recommendation["seasonal_fit"]["reason"]
        )
        assert "faith" in seasonal_recommendation["seasonal_fit"]["matched_keywords"]


def test_episode_recommendations_include_multi_week_sequence_warnings(temp_db):
    """Recommendations should flag repetitive multi-week runs across the selected lineup."""
    service = GuestWebService(temp_db.db_path)

    service.create_episode(
        {
            "guest_name": "Finance Guest One",
            "guest_email": "finance1@example.com",
            "episode_title": "Building Calm Under Pressure",
            "topic": "Building Calm Under Pressure",
            "category": "Finance",
            "interview_date": "2025-12-01",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Finance Guest Two",
            "guest_email": "finance2@example.com",
            "episode_title": "Building Better Financial Calm",
            "topic": "Building Better Financial Calm",
            "category": "Finance",
            "interview_date": "2025-12-08",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Healing Guest",
            "guest_email": "healing@example.com",
            "episode_title": "Healing Through Honest Reflection",
            "topic": "Healing Through Honest Reflection",
            "category": "Mental Health",
            "interview_date": "2025-11-15",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()
    finance_recommendations = [item for item in planning["recommendations"] if item["category"] == "Finance"]

    assert finance_recommendations
    assert any(item["sequence_warnings"] for item in finance_recommendations)


def test_episode_recommendations_do_not_overweight_recording_age(temp_db, monkeypatch):
    """Older recordings can help, but fresher seasonal fits should still compete strongly."""
    class PlanningDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 3, 15, 12, 0, 0)
            return value.replace(tzinfo=tz) if tz else value

    monkeypatch.setattr(web_interface, "datetime", PlanningDateTime)
    service = GuestWebService(temp_db.db_path)

    service.create_episode(
        {
            "guest_name": "Older Queue Guest",
            "guest_email": "older@example.com",
            "episode_title": "Steady Leadership Lessons",
            "topic": "Leadership and discipline",
            "category": "Business",
            "interview_date": "2025-07-01",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    service.create_episode(
        {
            "guest_name": "Fresh Spring Guest",
            "guest_email": "fresh@example.com",
            "episode_title": "Renewal and Healing",
            "topic": "Healing, renewal, and hope in spring",
            "category": "Mental Health",
            "interview_date": "2026-02-20",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()
    fresh_recommendation = next(
        item for item in planning["recommendations"] if item["guest_name"] == "Fresh Spring Guest"
    )
    older_recommendation = next(
        item for item in planning["recommendations"] if item["guest_name"] == "Older Queue Guest"
    )

    assert fresh_recommendation["priority_score"] >= older_recommendation["priority_score"] - 6
    assert "recording is still fresh enough to feel current" in fresh_recommendation["recommendation_reason"]
    assert "has been waiting a long time" in older_recommendation["recommendation_reason"]


def test_episode_recommendations_do_not_present_promo_readiness_as_editorial_why_now(temp_db):
    """Promotion readiness can help operationally without reading like the core editorial reason."""
    service = GuestWebService(temp_db.db_path)
    service.create_episode(
        {
            "guest_name": "Promo Ready Guest",
            "guest_email": "promo@example.com",
            "episode_title": "Healing and Courage",
            "topic": "Healing, courage, and hope",
            "category": "Mental Health",
            "interview_date": "2026-02-10",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    recommendation = next(
        item for item in service.list_planning()["recommendations"] if item["guest_name"] == "Promo Ready Guest"
    )

    assert "promotion assets look ready" not in recommendation["recommendation_reason"].lower()
    assert "release logistics are already in place" not in recommendation["recommendation_reason"].lower()
    assert all("promotion assets" not in reason.lower() for reason in recommendation["why_now"])
    assert recommendation["promotion_readiness"]["score"] >= 70


def test_episode_recommendations_flag_archive_overlap_without_hard_blocking(temp_db):
    """Recommendations should warn when a queued episode is too close to a released archive topic."""
    service = GuestWebService(temp_db.db_path)

    service.create_episode(
        {
            "guest_name": "Released Finance Guest",
            "guest_email": "released-finance@example.com",
            "episode_title": "Building Calm Under Pressure",
            "topic": "Building Calm Under Pressure",
            "category": "Finance",
            "interview_date": "2025-10-01",
            "release_date": "2026-03-10",
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
        }
    )
    service.create_episode(
        {
            "guest_name": "Queued Finance Guest",
            "guest_email": "queued-finance@example.com",
            "episode_title": "Building Better Calm Under Pressure",
            "topic": "Building Better Calm Under Pressure",
            "category": "Finance",
            "interview_date": "2025-12-01",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()
    recommendation = planning["recommendations"][0]

    assert recommendation["archive_overlap"]["status"] in {"risky", "revisit"}
    assert recommendation["archive_overlap"]["message"]


def test_episode_recommendations_flag_recent_topic_clusters(temp_db):
    """Recommendations should warn when a theme is already warm across the last 10 releases."""
    service = GuestWebService(temp_db.db_path)

    for offset in range(3):
        service.create_episode(
            {
                "guest_name": f"Recent Healing Guest {offset}",
                "guest_email": f"recent-healing-{offset}@example.com",
                "episode_title": f"Healing Through Honest Reflection {offset}",
                "topic": f"Healing Through Honest Reflection {offset}",
                "category": "Mental Health",
                "interview_date": "2025-10-01",
                "release_date": f"2026-03-{10 + offset:02d}",
                "release_status": "released",
                "production_status": "released",
                "promotion_status": "released",
            }
        )

    service.create_episode(
        {
            "guest_name": "Queued Healing Guest",
            "guest_email": "queued-healing@example.com",
            "episode_title": "Healing Through Honest Awareness",
            "topic": "Healing Through Honest Awareness",
            "category": "Mental Health",
            "interview_date": "2025-12-01",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )

    planning = service.list_planning()
    recommendation = next(item for item in planning["recommendations"] if item["guest_name"] == "Queued Healing Guest")

    assert recommendation["topic_cluster_warning"]["status"] in {"warm", "active"}
    assert recommendation["topic_cluster_warning"]["message"]


def test_operations_are_sorted_by_nearest_upcoming_interview_first(temp_db):
    """Operations should prioritize the closest upcoming interview and keep history below."""
    service = GuestWebService(temp_db.db_path)

    service.create_interview(
        {
            "guest_name": "Past Guest",
            "guest_email": "past@example.com",
            "title": "Past recording",
            "scheduled_for": "2026-03-20 12:00:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "past-interview",
        }
    )
    service.create_interview(
        {
            "guest_name": "Soon Guest",
            "guest_email": "soon@example.com",
            "title": "Soon recording",
            "scheduled_for": "2026-03-31 09:00:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "soon-interview",
        }
    )
    service.create_interview(
        {
            "guest_name": "Later Guest",
            "guest_email": "later@example.com",
            "title": "Later recording",
            "scheduled_for": "2026-04-05 15:00:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "later-interview",
        }
    )

    ordered = service._sort_interviews_by_upcoming_priority(
        service.database.list_interviews(),
        reference=__import__("datetime").datetime(2026, 3, 30, 8, 0, 0),
    )

    assert [item["guest_name"] for item in ordered] == [
        "Soon Guest",
        "Later Guest",
        "Past Guest",
    ]


def test_due_weekly_reminders_follow_nearest_upcoming_order(temp_db):
    """Reminder review should show the nearest interview due this week first."""
    service = GuestWebService(temp_db.db_path)

    service.create_interview(
        {
            "guest_name": "Wednesday Guest",
            "guest_email": "wednesday@example.com",
            "title": "Midweek recording",
            "scheduled_for": "2026-03-31 14:00:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "wednesday-interview",
        }
    )
    service.create_interview(
        {
            "guest_name": "Friday Guest",
            "guest_email": "friday@example.com",
            "title": "Friday recording",
            "scheduled_for": "2026-04-03 10:00:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "friday-interview",
        }
    )

    due = service.get_due_weekly_reminders(reference=__import__("datetime").datetime(2026, 3, 30, 9, 0, 0))

    assert [item["guest_name"] for item in due] == [
        "Wednesday Guest",
        "Friday Guest",
    ]


def test_sort_interviews_handles_mixed_naive_and_aware_datetimes(temp_db):
    """Operations sorting should stay stable when calendar imports mix naive and aware datetimes."""
    service = GuestWebService(temp_db.db_path)
    service.create_interview(
        {
            "guest_name": "Aware Guest",
            "guest_email": "aware@example.com",
            "title": "Aware interview",
            "scheduled_for": "2099-04-16T18:00:00+00:00",
            "timezone": "Europe/Berlin",
        }
    )
    service.create_interview(
        {
            "guest_name": "Naive Guest",
            "guest_email": "naive@example.com",
            "title": "Naive interview",
            "scheduled_for": "2099-04-16 20:00:00",
            "timezone": "Europe/Berlin",
        }
    )

    ordered = service._sort_interviews_by_upcoming_priority(
        service.database.list_interviews(),
        reference=datetime(2099, 4, 15, 12, 0, 0),
    )

    assert [item["guest_name"] for item in ordered] == ["Aware Guest", "Naive Guest"]

    operations = service.list_operations()
    assert [item["guest_name"] for item in operations["interviews"][:2]] == [
        "Aware Guest",
        "Naive Guest",
    ]
    assert len(operations["booking_alerts"]["slot_conflicts"]) == 1


def test_web_service_requires_interview_and_episode_basics(temp_db):
    """Operations records should validate their essential fields."""
    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError):
        service.create_interview({"guest_name": "", "scheduled_for": ""})


def test_interview_update_surfaces_calendar_event_conflict_as_user_error(monkeypatch, temp_db):
    """Interview saves should return a readable error instead of bubbling into a 502."""
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "scheduled_for": "2026-04-20 18:00:00",
            "calendar_event_id": "google_event_1",
        }
    )

    def raise_conflict(payload):
        raise sqlite3.IntegrityError("UNIQUE constraint failed: interviews.calendar_event_id")

    monkeypatch.setattr(service.database, "upsert_interview", raise_conflict)

    with pytest.raises(WebInterfaceError, match="already linked to another interview record"):
        service.update_interview(interview["id"], {"guest_email": "updated@example.com"})

    with pytest.raises(WebInterfaceError):
        service.create_episode({"guest_name": "Jordan Rivers", "episode_title": ""})


def test_web_service_can_preview_and_send_weekly_interview_reminders(monkeypatch, temp_db):
    """Weekly interview reminders should use the hosted email path and update reminder tracking."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_interview_reminder_template(self, guest_name, scheduled_for, timezone_label, join_url):
            assert guest_name == "Jordan Rivers"
            assert timezone_label == "America/Toronto"
            return {"subject": "Reminder Subject", "body": f"Join here: {join_url}"}

        def send_email(self, to_email, subject, body, idempotency_key="", cc_emails=None):
            assert to_email == "jordan@example.com"
            assert subject == "Reminder Subject"
            assert "riverside.fm" in body
            assert cc_emails == ["producer@example.com"]
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Mirror Talk conversation",
            "scheduled_for": "2026-03-30 17:00:00",
            "timezone": "CET",
            "guest_timezone": "America/Toronto",
            "join_url": "https://riverside.fm/example",
            "calendar_event_id": "calendar-event-1",
        }
    )

    preview = service.preview_interview_reminder(interview["id"])
    assert preview["subject"] == "Reminder Subject"

    sent_interview = service.send_interview_reminder(
        interview["id"], additional_recipients=["producer@example.com"]
    )
    assert sent_interview["reminder_status"] == "sent"
    with temp_db._connect() as conn:
        queued_cc = conn.execute(
            "SELECT cc_json FROM email_outbox WHERE interview_id = ? AND email_type = 'weekly_confirmation'",
            (interview["id"],),
        ).fetchone()[0]
    assert json.loads(queued_cc) == ["producer@example.com"]

    weekly_result = service.send_due_weekly_reminders(reference=__import__("datetime").datetime(2026, 3, 30), dry_run=True)
    assert weekly_result["count"] == 0


def test_web_service_can_preview_and_send_post_interview_appreciation(monkeypatch, temp_db):
    """Post-interview appreciation emails should use the hosted email path without mutating reminder status."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_post_interview_appreciation_template(self, guest_name):
            assert guest_name == "Jordan Rivers"
            return {"subject": "Thank You", "body": "We appreciate you."}

        def send_email(self, to_email, subject, body, idempotency_key=""):
            assert to_email == "jordan@example.com"
            assert subject == "Thank You"
            assert "appreciate" in body.lower()
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Mirror Talk conversation",
            "scheduled_for": "2026-03-30 17:00:00",
            "timezone": "CET",
            "join_url": "https://riverside.fm/example",
            "calendar_event_id": "calendar-event-1",
        }
    )

    preview = service.preview_interview_appreciation(interview["id"])
    assert preview["subject"] == "Thank You"

    sent_interview = service.send_interview_appreciation(interview["id"])
    assert sent_interview["reminder_status"] == "not_scheduled"


def test_web_service_can_preview_and_send_interview_cancellation(monkeypatch, temp_db):
    """Cancellation emails should send through the hosted path and mark the interview cancelled."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_interview_cancellation_template(self, guest_name, scheduled_for, timezone_label):
            assert guest_name == "Jordan Rivers"
            assert timezone_label == "CET"
            return {"subject": "Schedule Update", "body": "We need to cancel this booking."}

        def send_email(self, to_email, subject, body, idempotency_key=""):
            assert to_email == "jordan@example.com"
            assert subject == "Schedule Update"
            assert "cancel" in body.lower()
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": "2026-03-30 17:00:00",
            "timezone": "CET",
            "join_url": "https://riverside.fm/example",
            "calendar_event_id": "calendar-event-1",
            "confirmation_status": "confirmed",
        }
    )

    preview = service.preview_interview_cancellation(interview["id"])
    assert preview["subject"] == "Schedule Update"

    sent_interview = service.send_interview_cancellation(interview["id"])
    assert sent_interview["status"] == "cancelled"
    assert sent_interview["confirmation_status"] == "confirmed"
    assert sent_interview["reminder_status"] == "not_scheduled"

    log_entries = temp_db.get_reminder_log(interview["id"])
    assert any(entry["reminder_type"] == "interview_cancellation" for entry in log_entries)


def test_web_service_can_preview_and_send_booking_confirmation(monkeypatch, temp_db):
    """Manual booking confirmations should send the booking email and log the action without mutating reminder status."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_booking_confirmation_template(self, guest_name, scheduled_for, timezone_label, join_url):
            assert guest_name == "Jordan Rivers"
            assert timezone_label == "America/Toronto"
            assert join_url == "https://riverside.fm/example"
            return {"subject": "Your Soulful Conversation is booked", "body": "Here is your confirmation."}

        def send_booking_confirmation_email(self, guest_name, to_email, scheduled_for, timezone_label, join_url, idempotency_key=""):
            assert guest_name == "Jordan Rivers"
            assert to_email == "jordan@example.com"
            assert timezone_label == "America/Toronto"
            assert join_url == "https://riverside.fm/example"
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Soulful Conversation with Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": "2026-06-11 18:00:00",
            "timezone": "Europe/Berlin",
            "guest_timezone": "America/Toronto",
            "join_url": "https://riverside.fm/example",
            "calendar_event_id": "calendar-event-1",
            "confirmation_status": "pending",
        }
    )

    preview = service.preview_interview_booking_confirmation(interview["id"])
    assert preview["subject"] == "Your Soulful Conversation is booked"
    assert preview["body"] == "Here is your confirmation."

    sent_interview = service.send_interview_booking_confirmation(
        interview["id"], additional_recipients=["producer@example.com"]
    )
    assert sent_interview["guest_email"] == "jordan@example.com"
    assert sent_interview["reminder_status"] == "not_scheduled"
    with temp_db._connect() as conn:
        queued_cc = conn.execute(
            "SELECT cc_json FROM email_outbox WHERE interview_id = ? AND email_type = 'booking_confirmation'",
            (interview["id"],),
        ).fetchone()[0]
    assert json.loads(queued_cc) == ["producer@example.com"]

    log_entries = temp_db.get_reminder_log(interview["id"])
    assert any(entry["reminder_type"] == "booking_confirmation" for entry in log_entries)


def test_web_service_can_preview_and_send_reschedule_link(monkeypatch, temp_db):
    """Reschedule emails should send through the hosted path and mark the interview as awaiting a new slot."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_reschedule_link_template(self, guest_name, scheduled_for, timezone_label, reschedule_url):
            assert guest_name == "Jordan Rivers"
            assert timezone_label == "Europe/Berlin"
            assert "token=" in reschedule_url
            return {"subject": "Choose a new time", "body": "Here is your reschedule link."}

        def send_reschedule_link_email(self, guest_name, to_email, scheduled_for, timezone_label, reschedule_url, idempotency_key=""):
            assert guest_name == "Jordan Rivers"
            assert to_email == "jordan@example.com"
            assert timezone_label == "Europe/Berlin"
            assert "token=" in reschedule_url
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Soulful Conversation with Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Soulful Conversation with Jordan Rivers",
            "scheduled_for": "2026-06-11 18:00:00",
            "timezone": "Europe/Berlin",
            "join_url": "https://riverside.fm/example",
            "calendar_event_id": "calendar-event-1",
            "confirmation_status": "confirmed",
        }
    )

    preview = service.preview_interview_reschedule_link(interview["id"])
    assert preview["subject"] == "Choose a new time"
    assert "token=" in preview["reschedule_url"]

    sent_interview = service.send_interview_reschedule_link(interview["id"])
    assert sent_interview["confirmation_status"] == "reschedule_requested"

    saved = temp_db.get_interview_by_id(interview["id"])
    assert saved["reschedule_token"]
    log_entries = temp_db.get_reminder_log(interview["id"])
    assert any(entry["reminder_type"] == "reschedule_link" for entry in log_entries)


def test_reschedule_email_template_clarifies_old_slot_is_not_still_booked():
    """Reschedule copy should make it clear the referenced date is the old slot, not the new confirmed booking."""
    manager = EmailManager()

    template = manager.get_reschedule_link_template(
        "Dhruva Gulur",
        datetime(2026, 5, 20, 19, 0, tzinfo=timezone.utc),
        "America/Denver",
        "https://guest-processing-production.up.railway.app/book?token=test-token",
    )

    assert "previous Soulful Conversation slot" in template["body"]
    assert "You are not currently booked for a new interview time yet." in template["body"]


def test_reschedule_email_template_includes_specific_and_alternative_times():
    manager = EmailManager()
    proposed = [
        datetime(2026, 9, 8, 13, 0, tzinfo=timezone.utc),
        datetime(2026, 9, 10, 9, 30, tzinfo=timezone.utc),
    ]

    specific = manager.get_reschedule_link_template(
        "Jordan", datetime(2026, 9, 1, 13, 0, tzinfo=timezone.utc), "Europe/Berlin",
        "https://example.test/book?token=abc", proposed_times=proposed[:1], proposal_mode="specific",
    )
    alternatives = manager.get_reschedule_link_template(
        "Jordan", datetime(2026, 9, 1, 13, 0, tzinfo=timezone.utc), "Europe/Berlin",
        "https://example.test/book?token=abc", proposed_times=proposed, proposal_mode="alternatives",
    )

    assert "Tuesday 08 September, 2026 at 15:00 Europe/Berlin" in specific["body"]
    assert "Thursday 10 September, 2026 at 11:30 Europe/Berlin" in alternatives["body"]
    assert "subject to availability until you confirm" in alternatives["body"]


def test_reschedule_alternatives_are_validated_persisted_and_do_not_change_booking(monkeypatch, temp_db):
    class StubEmailManager:
        last_error = ""
        resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            pass

        def is_configured(self):
            return True

        def get_reschedule_link_template(self, **kwargs):
            assert kwargs["proposal_mode"] == "alternatives"
            assert len(kwargs["proposed_times"]) == 2
            return {"subject": "Two alternatives", "body": "Option one and option two"}

        def send_email(self, to_email, subject, body, idempotency_key=""):
            assert to_email == "options@example.com"
            assert idempotency_key.startswith("reschedule_link:")
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")
    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview({
        "guest_name": "Options Guest", "guest_email": "options@example.com",
        "scheduled_for": "2099-09-01 13:00:00", "timezone": "Europe/Berlin",
        "confirmation_status": "confirmed",
    })

    with pytest.raises(WebInterfaceError, match="at least two"):
        service.preview_interview_reschedule_link(
            interview["id"], "alternatives", ["2099-09-08T15:00"], "Europe/Berlin"
        )

    sent = service.send_interview_reschedule_link(
        interview["id"], proposal_mode="alternatives",
        proposed_times=["2099-09-08T15:00", "2099-09-10T11:30"],
        proposal_timezone="Europe/Berlin", actor="test-operator",
    )

    assert sent["confirmation_status"] == "reschedule_requested"
    assert sent["scheduled_for"] == interview["scheduled_for"]
    proposals = temp_db.list_interview_reschedule_proposals(interview["id"])
    assert proposals[0]["mode"] == "alternatives"
    assert proposals[0]["timezone"] == "Europe/Berlin"
    assert proposals[0]["options"] == ["2099-09-08T13:00:00Z", "2099-09-10T09:30:00Z"]
    assert proposals[0]["created_by"] == "test-operator"


def test_web_service_can_preview_and_send_episode_appreciation(monkeypatch, temp_db):
    """Episode records should support the post-recording appreciation workflow."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_post_interview_appreciation_template(self, guest_name):
            assert guest_name == "Natalie Bouchard"
            return {"subject": "Thank You", "body": "We appreciate you."}

        def send_email(self, to_email, subject, body, idempotency_key="", cc_emails=None):
            assert to_email == "natalie@example.com"
            assert cc_emails == ["producer@example.com"]
            assert subject == "Thank You"
            assert "appreciate" in body.lower()
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Soulful Conversation with Natalie Bouchard",
            "guest_email": "natalie@example.com",
            "episode_title": "A Meaningful Conversation",
            "topic": "Purpose",
            "production_status": "recorded",
        }
    )

    preview = service.preview_episode_appreciation(episode["id"])
    assert preview["subject"] == "Thank You"
    assert preview["body"] == "We appreciate you."

    sent_episode = service.send_episode_appreciation(
        episode["id"], additional_recipients=["producer@example.com"]
    )
    assert sent_episode["guest_email"] == "natalie@example.com"


def test_web_service_can_preview_and_send_released_episode_email(monkeypatch, temp_db):
    """Released episodes should support a polished live-episode follow-up with links."""

    class StubEmailManager:
        def __init__(self):
            self.configured = False
            self.last_error = ""
            self.resend_api_key = "re_test"

        def configure_resend(self, **kwargs):
            self.configured = True

        def is_configured(self):
            return self.configured

        def get_released_episode_template(self, guest_name, show_notes_url, files_url):
            assert guest_name == "Jordan Rivers"
            assert show_notes_url == "https://mirrortalkpodcast.com/episode/jordan-rivers"
            assert files_url == "https://downloads.mirrortalkpodcast.com/jordan-rivers"
            return {"subject": "Your Mirror Talk episode is now live", "body": "Show notes and files are ready."}

        def send_email(self, to_email, subject, body, idempotency_key="", cc_emails=None):
            assert to_email == "jordan@example.com"
            assert cc_emails == ["agent@example.org"]
            assert subject == "Your Mirror Talk episode is now live"
            assert "files" in body.lower()
            return True

    monkeypatch.setattr("guest_database_manager.web_interface.EmailManager", StubEmailManager)
    monkeypatch.setenv(EMAIL_RESEND_API_KEY_ENV_VAR, "re_test_123")
    monkeypatch.setenv(EMAIL_FROM_ENV_VAR, "onboarding@updates.mirrortalkpodcast.com")
    monkeypatch.setenv(EMAIL_FROM_NAME_ENV_VAR, "Mirror Talk Podcast")

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "A Meaningful Conversation",
            "topic": "Purpose",
            "release_status": "released",
            "show_notes_url": "https://mirrortalkpodcast.com/episode/jordan-rivers",
            "release_files_url": "https://downloads.mirrortalkpodcast.com/jordan-rivers",
        }
    )

    assert episode["show_notes_url"] == "https://mirrortalkpodcast.com/episode/jordan-rivers"
    assert episode["release_files_url"] == "https://downloads.mirrortalkpodcast.com/jordan-rivers"

    preview = service.preview_episode_release_email(episode["id"])
    assert preview["subject"] == "Your Mirror Talk episode is now live"

    sent_episode = service.send_episode_release_email(
        episode["id"], additional_recipients=["agent@example.org"]
    )
    assert sent_episode["guest_email"] == "jordan@example.com"


def test_release_heads_up_requires_approval_and_is_queued_idempotently(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "episode_title": "A Meaningful Conversation",
            "topic": "Purpose",
            "release_status": "scheduled",
            "release_date": "2099-12-04",
            "show_notes_url": "https://mirrortalkpodcast.com/episodes/meaningful-conversation",
            "release_files_url": "https://files.example.com/meaningful-conversation",
        }
    )

    preview = service.preview_episode_release_heads_up(episode["id"])
    assert preview["send_at"] == "2099-11-20T08:00:00+00:00"
    assert preview["ideal_send_at"] == preview["send_at"]
    assert preview["timing_status"] == "scheduled"
    assert "Friday, 04 December 2099" in preview["subject"]
    assert "Show notes: https://mirrortalkpodcast.com/episodes/meaningful-conversation" in preview["body"]
    assert "The website show-notes page will become accessible about one hour after the episode is released." in preview["body"]
    assert "Share-ready files: https://files.example.com/meaningful-conversation" in preview["body"]
    assert "Please treat any unpublished material as private until the release date." in preview["body"]
    assert temp_db.get_email_outbox_count() == 0
    before = next(item for item in service.list_planning()["episodes"] if item["id"] == episode["id"])
    assert before["release_heads_up"] == {
        "status": "not_scheduled", "send_at": None, "sent_at": None, "requires_review": True,
    }

    scheduled = service.schedule_episode_release_heads_up(
        episode["id"], subject="Edited release notice", actor="producer"
    )
    repeated = service.schedule_episode_release_heads_up(
        episode["id"], subject="Edited release notice", actor="producer"
    )

    assert scheduled["outbox_id"] == repeated["outbox_id"]
    assert temp_db.get_email_outbox_count() == 1
    after = next(item for item in service.list_planning()["episodes"] if item["id"] == episode["id"])
    assert after["release_heads_up"]["status"] == "pending"
    assert after["release_heads_up"]["send_at"] == "2099-11-20 08:00:00"
    assert after["release_heads_up"]["requires_review"] is False
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT email_type, subject, next_attempt_at, correlation_id FROM email_outbox WHERE id = ?",
            (scheduled["outbox_id"],),
        ).fetchone()
    assert tuple(row) == (
        "episode_release_heads_up", "Edited release notice", "2099-11-20 08:00:00", f"episode:{episode['id']}"
    )
    audit = temp_db.list_audit_events("episode", episode["id"])
    assert audit[0]["event_type"] == "release_heads_up_approved"


def test_late_release_heads_up_attempts_immediate_delivery(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setattr(service, "_send_guest_self_application_request_email", lambda *args, **kwargs: None)
    guest = service.create_intake_submission(
        {
            "application_role": "on_behalf",
            "agency_name": "Bright Talent Agency",
            "agency_email": "agent@brighttalent.example",
            "represented_guest_name": "Tomorrow Guest",
            "represented_guest_email": "tomorrow@example.com",
        }
    )
    interview = service.create_interview(
        {
            "guest_id": guest["id"],
            "guest_name": "Tomorrow Guest",
            "guest_email": "tomorrow@example.com",
            "scheduled_for": "2026-11-01T17:00:00+00:00",
            "timezone": "Europe/Berlin",
        }
    )
    release_date = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    episode = service.create_episode(
        {
            "interview_id": interview["id"],
            "guest_name": "Tomorrow Guest",
            "guest_email": "tomorrow@example.com",
            "episode_title": "Tomorrow Episode",
            "topic": "Purpose",
            "release_status": "scheduled",
            "release_date": release_date,
        }
    )

    before = datetime.now(timezone.utc).replace(microsecond=0)
    preview = service.preview_episode_release_heads_up(episode["id"])
    after = datetime.now(timezone.utc).replace(microsecond=0)

    assert preview["timing_status"] == "immediate"
    assert datetime.fromisoformat(preview["ideal_send_at"]) < before
    assert before <= datetime.fromisoformat(preview["send_at"]) <= after
    assert "We’ll send the live episode link and share-ready files when it is published." in preview["body"]
    assert "[Add" not in preview["body"]

    manager = service._build_email_manager()
    manager.resend_api_key = "configured"
    manager.last_provider_message_id = "provider-heads-up-1"
    sent = []
    monkeypatch.setattr(manager, "is_configured", lambda: True)
    monkeypatch.setattr(
        manager,
        "send_email",
        lambda to_email, subject, body, **kwargs: sent.append(
            (to_email, subject, body, kwargs)
        ) or True,
    )
    monkeypatch.setattr(service, "_build_email_manager", lambda: manager)

    result = service.schedule_episode_release_heads_up(
        episode["id"], actor="producer", additional_recipients=["producer@example.com"]
    )
    assert result["timing_status"] == "immediate"
    assert result["status"] == "sent"
    assert result["delivery_attempt"]["sent"] == 1
    assert len(sent) == 1
    assert sent[0][0] == "tomorrow@example.com"
    assert sent[0][3]["idempotency_key"].startswith("episode_release_heads_up:")
    assert sent[0][3]["cc_emails"] == ["agent@brighttalent.example", "producer@example.com"]
    with temp_db._connect() as conn:
        delivery = conn.execute(
            "SELECT status, provider_message_id, cc_json FROM email_outbox WHERE id = ?", (result["outbox_id"],)
        ).fetchone()
    assert tuple(delivery[:2]) == ("sent", "provider-heads-up-1")
    assert json.loads(delivery[2]) == ["agent@brighttalent.example", "producer@example.com"]


def test_release_heads_up_is_cancelled_if_release_date_changes(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {"guest_name": "Jordan", "guest_email": "jordan@example.com", "episode_title": "Purpose",
         "release_status": "scheduled", "release_date": "2099-12-04"}
    )
    scheduled = service.schedule_episode_release_heads_up(episode["id"])
    with temp_db._connect() as conn:
        conn.execute("UPDATE email_outbox SET next_attempt_at = '2000-01-01 00:00:00' WHERE id = ?", (scheduled["outbox_id"],))
        conn.execute("UPDATE episodes SET release_date = '2099-12-11' WHERE id = ?", (episode["id"],))
        conn.commit()

    class ConfiguredEmailManager:
        resend_api_key = "configured"
        last_error = ""
        def is_configured(self): return True
        def send_email(self, *args, **kwargs): raise AssertionError("stale email must not be sent")

    monkeypatch.setattr(service, "_build_email_manager", lambda: ConfiguredEmailManager())
    result = service.process_pending_email_outbox(worker_id="stale-check")

    assert result["cancelled"] == 1
    with temp_db._connect() as conn:
        row = conn.execute("SELECT status, last_error FROM email_outbox WHERE id = ?", (scheduled["outbox_id"],)).fetchone()
    assert tuple(row) == ("cancelled", "Release date changed after approval.")


def test_terminal_release_heads_up_can_be_reapproved_without_creating_a_duplicate(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {"guest_name": "Jordan", "guest_email": "jordan@example.com", "episode_title": "Purpose",
         "release_status": "scheduled", "release_date": "2099-12-04"}
    )
    first = service.schedule_episode_release_heads_up(episode["id"])
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE email_outbox SET status = 'dead_letter', attempts = 5, last_error = 'provider failed' WHERE id = ?",
            (first["outbox_id"],),
        )
        conn.commit()

    approved = service.schedule_episode_release_heads_up(
        episode["id"], subject="Reviewed subject", body="Reviewed body", actor="producer"
    )

    assert approved["outbox_id"] == first["outbox_id"]
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT status, attempts, subject, body, last_error FROM email_outbox WHERE id = ?",
            (first["outbox_id"],),
        ).fetchone()
    assert tuple(row) == ("retrying", 0, "Reviewed subject", "Reviewed body", None)
    assert temp_db.get_email_outbox_count() == 1
    assert temp_db.list_audit_events("communication", first["outbox_id"])[0]["event_type"] == "terminal_email_reapproved"


def test_rescheduling_episode_immediately_invalidates_approved_heads_up(temp_db):
    service = GuestWebService(temp_db.db_path)
    original_release = (datetime.now() + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M")
    changed_release = (datetime.now() + timedelta(days=12)).strftime("%Y-%m-%dT%H:%M")
    episode = service.create_episode(
        {"guest_name": "Jordan", "guest_email": "jordan@example.com", "episode_title": "Purpose",
         "topic": "Purpose", "category": "Personal growth", "production_status": "ready",
         "promotion_status": "ready", "release_status": "scheduled", "release_date": original_release}
    )
    approved = service.schedule_episode_release_heads_up(episode["id"])

    updated = service.update_episode(
        episode["id"], {"release_date": changed_release, "release_status": "scheduled"}
    )

    assert updated["release_date"] == changed_release
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT status, last_error FROM email_outbox WHERE id = ?", (approved["outbox_id"],)
        ).fetchone()
    assert tuple(row) == ("cancelled", "Episode schedule or recipient changed after approval.")
    queue = service._build_action_queue(limit=100)
    assert any(item["key"] == f"episode:{episode['id']}:release-heads-up" for item in queue["items"])


def test_episode_change_waits_while_release_heads_up_is_sending(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {"guest_name": "Jordan", "guest_email": "jordan@example.com", "episode_title": "Purpose",
         "release_status": "scheduled", "release_date": "2099-12-04"}
    )
    approved = service.schedule_episode_release_heads_up(episode["id"])
    with temp_db._connect() as conn:
        conn.execute("UPDATE email_outbox SET status = 'sending' WHERE id = ?", (approved["outbox_id"],))
        conn.commit()

    with pytest.raises(WebInterfaceError, match="delivery is in progress"):
        service.update_episode(episode["id"], {"release_date": "2099-12-11"})

    assert temp_db.get_episode_by_id(episode["id"])["release_date"] == "2099-12-04"


def test_rss_release_confirmation_invalidates_approved_heads_up(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {"guest_name": "Jordan", "guest_email": "jordan@example.com", "episode_title": "Purpose",
         "release_status": "scheduled", "release_date": "2099-12-04"}
    )
    approved = service.schedule_episode_release_heads_up(episode["id"])

    released = temp_db.confirm_episode_release_from_rss(
        episode["id"], published_title="Purpose", published_at="2099-12-03T08:00:00Z",
        published_description="Public description", public_episode_url="https://example.com/purpose",
        audio_enclosure_url="https://example.com/purpose.mp3", duration_seconds=1800,
        artwork_url="https://example.com/purpose.jpg", season_number=1, episode_number=10,
        feed_position=1, actor="producer", correlation_id="rss-release-test",
    )

    assert released["release_status"] == "released"
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT status, last_error FROM email_outbox WHERE id = ?", (approved["outbox_id"],)
        ).fetchone()
    assert tuple(row) == ("cancelled", "Episode was confirmed released after notice approval.")


def test_repeated_rss_metadata_sync_audit_stores_only_changed_fields(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {"guest_name": "Jordan", "guest_email": "jordan@example.com", "episode_title": "Purpose",
         "release_status": "scheduled", "release_date": "2099-12-04"}
    )
    episode_id = episode["id"] if isinstance(episode, dict) else int(episode)
    common = dict(
        episode_id=episode_id, published_title="Purpose", published_at="2099-12-03T08:00:00Z",
        published_description="First description", public_episode_url="https://example.com/purpose",
        audio_enclosure_url="https://example.com/purpose.mp3", duration_seconds=1800,
        artwork_url="https://example.com/purpose.jpg", season_number=1, episode_number=10,
        feed_position=1, actor="producer", correlation_id="rss-release-audit-test",
    )
    temp_db.confirm_episode_release_from_rss(**common)
    updated = dict(common)
    updated.update(published_description="Updated description", feed_position=2)
    temp_db.confirm_episode_release_from_rss(**updated)

    events = [
        event for event in temp_db.list_audit_events("episode", episode_id)
        if event["event_type"] == "rss_metadata_synced"
    ]
    assert len(events) == 1
    before = json.loads(events[0]["before_json"])
    after = json.loads(events[0]["after_json"])
    assert "guest_email" not in before
    assert "notes" not in before
    assert before["published_description"] == "First description"
    assert after["published_description"] == "Updated description"
    assert before["rss_feed_position"] == 1
    assert after["rss_feed_position"] == 2


def test_web_service_can_sync_google_calendar_interviews(monkeypatch, temp_db):
    """Google Calendar events should sync into interview records through the service layer."""

    class StubCalendarClient:
        def list_upcoming_events(self, **kwargs):
            return [
                {
                    "id": "google_event_1",
                    "summary": "MIRROR TALK Podcast Conversation with Jordan Rivers",
                    "updated": "2026-03-30T10:00:00Z",
                    "status": "confirmed",
                    "start": {
                        "dateTime": "2026-03-31T17:00:00+01:00",
                        "timeZone": "Europe/Berlin",
                    },
                    "attendees": [
                        {
                            "displayName": "Jordan Rivers",
                            "email": "jordan@example.com",
                            "responseStatus": "accepted",
                        }
                    ],
                    "description": "Join here https://riverside.fm/studio/soulful-conversations?t=db1988c6212f0c5f39db",
                }
            ]

        def normalize_event(self, event):
            return {
                "guest_name": "Jordan Rivers",
                "guest_email": "jordan@example.com",
                "calendar_event_id": event["id"],
                "calendar_source": "google_calendar",
                "event_updated_at": event["updated"],
                "last_synced_at": "2026-03-30T11:00:00Z",
                "title": event["summary"],
                "scheduled_for": event["start"]["dateTime"],
                "timezone": "Europe/Berlin",
                "join_url": "https://riverside.fm/studio/soulful-conversations?t=db1988c6212f0c5f39db",
                "status": "scheduled",
                "confirmation_status": "confirmed",
                "reminder_status": "not_scheduled",
                "notes": "Imported from Google Calendar",
            }

    monkeypatch.setenv(GOOGLE_CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(GOOGLE_CLIENT_SECRET_ENV_VAR, "client-secret")
    monkeypatch.setenv(GOOGLE_REFRESH_TOKEN_ENV_VAR, "refresh-token")
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "calendar@example.com")
    monkeypatch.delenv(GOOGLE_SERVICE_ACCOUNT_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(GOOGLE_SERVICE_ACCOUNT_BASE64_ENV_VAR, raising=False)
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setattr(service, "_build_google_calendar_client", lambda: StubCalendarClient())

    result = service.sync_google_calendar_interviews()
    applied = service.apply_calendar_reconciliation_proposals([result["proposals"][0]["id"]])

    assert result["count"] == 1
    assert result["proposals"][0]["action"] == "create"
    assert applied["interviews"][0]["guest_name"] == "Jordan Rivers"
    assert service.list_operations()["interviews"][0]["calendar_source"] == "google_calendar"


def test_build_google_calendar_client_ignores_oauth_without_service_account(monkeypatch, temp_db):
    """Calendar client construction should no longer use refresh-token OAuth credentials."""
    monkeypatch.setenv(GOOGLE_CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(GOOGLE_CLIENT_SECRET_ENV_VAR, "client-secret")
    monkeypatch.setenv(GOOGLE_REFRESH_TOKEN_ENV_VAR, "refresh-token")
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "calendar@example.com")
    monkeypatch.delenv(GOOGLE_SERVICE_ACCOUNT_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(GOOGLE_SERVICE_ACCOUNT_BASE64_ENV_VAR, raising=False)

    service = GuestWebService(temp_db.db_path)

    assert service._build_google_calendar_client() is None


def test_build_google_calendar_client_raises_clear_service_account_error(monkeypatch, temp_db):
    """Broken service-account setup should fail clearly instead of silently falling back to OAuth."""
    monkeypatch.setenv(GOOGLE_SERVICE_ACCOUNT_FILE_ENV_VAR, "/tmp/missing-service-account.json")
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "calendar@example.com")
    monkeypatch.setenv(GOOGLE_CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(GOOGLE_CLIENT_SECRET_ENV_VAR, "client-secret")
    monkeypatch.setenv(GOOGLE_REFRESH_TOKEN_ENV_VAR, "refresh-token")

    service = GuestWebService(temp_db.db_path)

    with pytest.raises(WebInterfaceError, match="service account configuration is invalid"):
        service._build_google_calendar_client()


def test_build_google_calendar_client_supports_base64_service_account(monkeypatch, temp_db):
    """Railway-style base64 service-account secrets should be accepted without a file path."""
    credentials = {
        "client_email": "mirror-talk-service@example.iam.gserviceaccount.com",
        "private_key": "-----BEGIN PRIVATE KEY-----\\nfake\\n-----END PRIVATE KEY-----\\n",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    monkeypatch.setenv(
        GOOGLE_SERVICE_ACCOUNT_BASE64_ENV_VAR,
        b64encode(json.dumps(credentials).encode("utf-8")).decode("ascii"),
    )
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "calendar@example.com")

    service = GuestWebService(temp_db.db_path)
    client = service._build_google_calendar_client()

    assert client is not None
    assert client.calendar_id == "calendar@example.com"
    assert client.credentials["client_email"] == credentials["client_email"]


def test_service_account_without_delegation_creates_host_event_without_attendee(monkeypatch):
    """Consumer/non-delegated service accounts must not send Google an attendee list."""
    client = GoogleServiceAccountCalendarClient.from_base64(
        b64encode(json.dumps({
            "client_email": "calendar-bot@example.iam.gserviceaccount.com",
            "private_key": "-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----\n",
            "token_uri": "https://oauth2.googleapis.com/token",
        }).encode("utf-8")).decode("ascii"),
        calendar_id="calendar@example.com",
    )
    monkeypatch.setattr(client, "_get_access_token", lambda: "access-token")
    captured = {}

    class StubResponse:
        ok = True
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"id": "event-1"}

    def fake_post(*args, **kwargs):
        captured.update(kwargs)
        return StubResponse()

    monkeypatch.setattr("guest_database_manager.google_calendar_sync.requests.post", fake_post)
    client.create_event_from_interview({
        "guest_name": "Guest", "guest_email": "guest@example.com",
        "scheduled_for": "2026-09-07T18:00:00+00:00", "timezone": "Europe/Berlin",
    })

    assert "attendees" not in captured["json"]


def test_service_account_delegation_impersonates_user_and_keeps_attendee(monkeypatch, temp_db):
    """Workspace delegation should use the configured organizer and allow invitations."""
    credentials = {
        "client_email": "calendar-bot@example.iam.gserviceaccount.com",
        "private_key": "-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----\n",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    monkeypatch.setenv(GOOGLE_SERVICE_ACCOUNT_BASE64_ENV_VAR, b64encode(json.dumps(credentials).encode()).decode())
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "host@example.com")
    monkeypatch.setenv(GOOGLE_DELEGATED_USER_ENV_VAR, "host@example.com")
    service = GuestWebService(temp_db.db_path)
    client = service._build_google_calendar_client()
    captured_jwt = {}
    captured_interview = {}
    monkeypatch.setattr(
        "guest_database_manager.google_service_account_calendar.jwt.encode",
        lambda payload, key, algorithm: captured_jwt.update(payload) or "signed",
    )

    client._create_signed_jwt()
    monkeypatch.setattr(
        GoogleCalendarSyncClient,
        "create_event_from_interview",
        lambda self, interview: captured_interview.update(interview) or {"id": "event-1"},
    )
    client.create_event_from_interview({
        "guest_name": "Guest", "guest_email": "guest@example.com",
        "scheduled_for": "2026-09-07T18:00:00+00:00", "timezone": "Europe/Berlin",
    })

    assert client.delegated_user == "host@example.com"
    assert captured_jwt["sub"] == "host@example.com"
    assert captured_interview["guest_email"] == "guest@example.com"


def test_service_account_calendar_client_supports_busy_event_listing(monkeypatch):
    """Service-account calendar client should implement the booking availability interface."""
    client = GoogleServiceAccountCalendarClient.from_base64(
        b64encode(
            json.dumps(
                {
                    "client_email": "mirror-talk-service@example.iam.gserviceaccount.com",
                    "private_key": "-----BEGIN PRIVATE KEY-----\\nfake\\n-----END PRIVATE KEY-----\\n",
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            ).encode("utf-8")
        ).decode("ascii"),
        calendar_id="calendar@example.com",
    )

    monkeypatch.setattr(client, "_get_access_token", lambda: "test-access-token")

    class StubResponse:
        ok = True
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {
                "items": [
                    {"start": {"dateTime": "2026-05-10T17:00:00+00:00"}, "end": {"dateTime": "2026-05-10T18:00:00+00:00"}},
                    {"start": {"date": "2026-05-11"}},
                ]
            }

    monkeypatch.setattr(
        "guest_database_manager.google_service_account_calendar.requests.get",
        lambda *args, **kwargs: StubResponse(),
    )

    events = client.list_busy_events(days_ahead=30)

    assert len(events) == 2
    assert events[0]["start"]["dateTime"] == "2026-05-10T17:00:00+00:00"
    assert events[1]["start"]["date"] == "2026-05-11"
    assert hasattr(client, "create_event_from_interview")
    assert hasattr(client, "normalize_event")


def test_service_account_calendar_busy_listing_reads_every_page(monkeypatch):
    """Availability must not miss conflicts beyond Google's first results page."""
    client = GoogleServiceAccountCalendarClient.from_base64(
        b64encode(json.dumps({
            "client_email": "mirror-talk-service@example.iam.gserviceaccount.com",
            "private_key": "-----BEGIN PRIVATE KEY-----\\nfake\\n-----END PRIVATE KEY-----\\n",
            "token_uri": "https://oauth2.googleapis.com/token",
        }).encode("utf-8")).decode("ascii"),
        calendar_id="calendar@example.com",
    )
    monkeypatch.setattr(client, "_get_access_token", lambda: "test-access-token")
    requested_page_tokens = []

    class StubResponse:
        ok = True
        status_code = 200
        text = ""

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    def fake_get(*args, **kwargs):
        page_token = kwargs["params"].get("pageToken")
        requested_page_tokens.append(page_token)
        if page_token is None:
            return StubResponse({
                "items": [{"start": {"dateTime": "2026-05-10T17:00:00Z"}, "end": {"dateTime": "2026-05-10T18:00:00Z"}}],
                "nextPageToken": "page-2",
            })
        return StubResponse({
            "items": [{"start": {"date": "2026-05-11"}, "end": {"date": "2026-05-12"}}],
        })

    monkeypatch.setattr("guest_database_manager.google_service_account_calendar.requests.get", fake_get)

    events = client.list_busy_events(days_ahead=30)

    assert requested_page_tokens == [None, "page-2"]
    assert len(events) == 2
    assert events[1]["start"]["date"] == "2026-05-11"


def test_web_service_syncs_google_calendar_with_long_horizon_by_default(monkeypatch, temp_db):
    """Calendar sync should look far enough ahead by default for booking-safety checks."""

    class StubCalendarClient:
        def __init__(self):
            self.days_ahead_seen = None

        def list_upcoming_events(self, **kwargs):
            self.days_ahead_seen = kwargs.get("days_ahead")
            return []

        def normalize_event(self, event):
            return event

    monkeypatch.setenv(GOOGLE_CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(GOOGLE_CLIENT_SECRET_ENV_VAR, "client-secret")
    monkeypatch.setenv(GOOGLE_REFRESH_TOKEN_ENV_VAR, "refresh-token")
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "calendar@example.com")
    service = GuestWebService(temp_db.db_path)
    stub_client = StubCalendarClient()
    monkeypatch.setattr(service, "_build_google_calendar_client", lambda: stub_client)

    service.sync_google_calendar_interviews()

    assert stub_client.days_ahead_seen == 365


def test_web_service_can_push_interview_updates_to_google_calendar(monkeypatch, temp_db):
    """Operators should be able to explicitly push an interview back to its linked Google event."""

    class StubCalendarClient:
        def update_event_from_interview(self, interview):
            assert interview["calendar_event_id"] == "google_event_1"
            assert interview["title"] == "Updated Mirror Talk conversation"
            assert interview["scheduled_for"] == "2026-03-31 18:30:00"
            return {
                "updated": "2026-03-30T12:00:00Z",
            }

    monkeypatch.setenv(GOOGLE_CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(GOOGLE_CLIENT_SECRET_ENV_VAR, "client-secret")
    monkeypatch.setenv(GOOGLE_REFRESH_TOKEN_ENV_VAR, "refresh-token")
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "calendar@example.com")

    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Updated Mirror Talk conversation",
            "scheduled_for": "2026-03-31 18:30:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "google_event_1",
        }
    )
    monkeypatch.setattr(service, "_build_google_calendar_client", lambda: StubCalendarClient())

    pushed = service.push_interview_to_google_calendar(interview["id"])

    assert pushed["calendar_event_id"] == "google_event_1"
    assert pushed["event_updated_at"] == "2026-03-30T12:00:00Z"
    assert pushed["calendar_source"] == "google_calendar"


def test_operations_flag_duplicate_future_guest_bookings(temp_db):
    """Operations should warn when the same guest is holding multiple future dates."""
    service = GuestWebService(temp_db.db_path)
    service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Mirror Talk with Jordan Rivers",
            "scheduled_for": "2099-03-31 17:00:00",
            "calendar_event_id": "google_event_1",
        }
    )
    service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Mirror Talk with Jordan Rivers follow-up",
            "scheduled_for": "2099-04-03 17:00:00",
            "calendar_event_id": "google_event_2",
        }
    )

    operations = service.list_operations()

    assert len(operations["booking_alerts"]["double_bookings"]) == 1
    assert operations["booking_alerts"]["double_bookings"][0]["guest_name"] == "Jordan Rivers"
    assert operations["booking_alerts"]["double_bookings"][0]["count"] == 2


def test_operations_flag_overlapping_interviews_for_different_guests(temp_db):
    """Operations must surface schedule collisions even when guest identities differ."""
    service = GuestWebService(temp_db.db_path)
    service.create_interview({
        "guest_name": "First Guest", "guest_email": "first@example.com",
        "scheduled_for": "2099-03-31 17:00:00", "status": "scheduled",
    })
    service.create_interview({
        "guest_name": "Second Guest", "guest_email": "second@example.com",
        "scheduled_for": "2099-03-31 17:30:00", "status": "scheduled",
    })

    operations = service.list_operations()
    conflicts = operations["booking_alerts"]["slot_conflicts"]

    assert len(conflicts) == 1
    assert {item["guest_name"] for item in conflicts[0]["interviews"]} == {"First Guest", "Second Guest"}


def test_operations_flag_calendar_cleanup_candidates(temp_db):
    """Declined or cancelled linked interviews should appear in calendar cleanup alerts."""
    service = GuestWebService(temp_db.db_path)
    service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Mirror Talk with Jordan Rivers",
            "scheduled_for": "2099-03-31 17:00:00",
            "calendar_event_id": "google_event_1",
            "confirmation_status": "declined",
        }
    )

    operations = service.list_operations()

    assert len(operations["booking_alerts"]["calendar_cleanup"]) == 1
    assert "calendar slot still exists" in operations["booking_alerts"]["calendar_cleanup"][0]["reason"].lower()


def test_operations_do_not_flag_shared_agency_email_as_duplicate_booking(temp_db):
    """Different guests sharing an agency inbox should not look like the same booked guest."""
    service = GuestWebService(temp_db.db_path)
    service.create_interview(
        {
            "guest_name": "Zylo Marshall",
            "guest_email": "bunolo@thoughtleadersamerica.com",
            "title": "Zylo Marshall and Tobi Ojekunle",
            "scheduled_for": "2099-04-16 20:00:00",
        }
    )
    service.create_interview(
        {
            "guest_name": "Dr. Peter Kevorkian",
            "guest_email": "bunolo@thoughtleadersamerica.com",
            "title": "Dr. Peter Kevorkian and Tobi Ojekunle",
            "scheduled_for": "2099-05-07 20:00:00",
        }
    )

    operations = service.list_operations()

    assert operations["booking_alerts"]["double_bookings"] == []


def test_web_service_can_remove_interview_from_google_calendar(monkeypatch, temp_db):
    """Operators should be able to remove stale cancelled bookings from Google Calendar."""

    class StubCalendarClient:
        def delete_event(self, event_id):
            assert event_id == "google_event_1"

    monkeypatch.setenv(GOOGLE_CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(GOOGLE_CLIENT_SECRET_ENV_VAR, "client-secret")
    monkeypatch.setenv(GOOGLE_REFRESH_TOKEN_ENV_VAR, "refresh-token")
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "calendar@example.com")

    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Updated Mirror Talk conversation",
            "scheduled_for": "2099-03-31 18:30:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "google_event_1",
            "confirmation_status": "pending",
        }
    )
    monkeypatch.setattr(service, "_build_google_calendar_client", lambda: StubCalendarClient())

    removed = service.remove_interview_from_google_calendar(interview["id"])

    assert removed["status"] == "cancelled"
    assert removed["confirmation_status"] == "declined"
    assert "Removed from Google Calendar." in removed["notes"]
    assert removed["calendar_event_id"] is None


def test_web_service_treats_already_deleted_google_calendar_event_as_cleaned_up(monkeypatch, temp_db):
    """A stale Google Calendar event id should be treated as already removed, not as a fatal error."""

    class StubCalendarClient:
        def delete_event(self, event_id):
            assert event_id == "google_event_1"
            return {"deleted": False, "already_deleted": True}

    monkeypatch.setenv(GOOGLE_CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(GOOGLE_CLIENT_SECRET_ENV_VAR, "client-secret")
    monkeypatch.setenv(GOOGLE_REFRESH_TOKEN_ENV_VAR, "refresh-token")
    monkeypatch.setenv(GOOGLE_CALENDAR_ID_ENV_VAR, "calendar@example.com")

    service = GuestWebService(temp_db.db_path)
    interview = service.create_interview(
        {
            "guest_name": "Jordan Rivers",
            "guest_email": "jordan@example.com",
            "title": "Updated Mirror Talk conversation",
            "scheduled_for": "2099-03-31 18:30:00",
            "timezone": "Europe/Berlin",
            "calendar_event_id": "google_event_1",
            "calendar_source": "google_calendar",
            "confirmation_status": "pending",
        }
    )
    monkeypatch.setattr(service, "_build_google_calendar_client", lambda: StubCalendarClient())

    removed = service.remove_interview_from_google_calendar(interview["id"])

    assert removed["status"] == "cancelled"
    assert removed["calendar_event_id"] is None
    assert removed["calendar_source"] == ""
    assert "already gone" in removed["notes"].lower()


def test_google_calendar_sync_recognizes_soulful_podcast_event_markers():
    """Calendar sync should recognize Mirror Talk interview invites from the event body, not only the title."""
    from guest_database_manager.google_calendar_sync import GoogleCalendarSyncClient

    event = {
        "summary": "Soulful Podcast Conversation",
        "location": "https://riverside.fm/studio/soulful-conversations?t=db1988c6212f0c5f39db",
        "description": (
            "Thank you so much for accepting the invitation to be a guest on our beloved podcast. "
            "Please support us by following us on Spotify and Apple Podcasts. "
            "For more information, visit https://mirrortalkpodcast.com/join-our-family/"
        ),
    }

    assert GoogleCalendarSyncClient._looks_like_podcast_event(event, query="Mirror Talk") is True


def test_google_calendar_sync_extracts_guest_name_from_host_and_guest_title():
    """Calendar titles like 'Guest and Tobi Ojekunle' should resolve to the guest only."""
    from guest_database_manager.google_calendar_sync import GoogleCalendarSyncClient

    event = {
        "summary": "Tim Rexius and Tobi Ojekunle",
        "organizer": {"displayName": "Tobi Ojekunle", "email": "podcast.mirrortalk@gmail.com"},
        "attendees": [
            {"displayName": "Tobi Ojekunle", "email": "podcast.mirrortalk@gmail.com", "self": True},
            {"email": "tim@example.com", "responseStatus": "accepted"},
        ],
        "start": {"dateTime": "2026-04-02T20:00:00+02:00", "timeZone": "Europe/Berlin"},
        "description": "Location: https://riverside.fm/studio/soulful-conversations?t=db1988c6212f0c5f39db",
    }

    client = GoogleCalendarSyncClient(
        client_id="client-id",
        client_secret="client-secret",
        refresh_token="refresh-token",
        calendar_id="podcast.mirrortalk@gmail.com",
    )

    normalized = client.normalize_event(event)

    assert normalized["guest_name"] == "Tim Rexius"
    assert normalized["guest_email"] == "tim@example.com"


def test_operations_list_reports_calendar_sync_enabled(monkeypatch, temp_db):
    """Operations payload should surface whether service-account calendar sync is configured."""
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: object())

    service = GuestWebService(temp_db.db_path)
    payload = service.list_operations()

    assert payload["calendar_sync_enabled"] is True


def test_validate_intake_payload_rejects_correlated_spam_signals():
    """Repeated spam terms plus promotional language should identify the answer to revise."""
    with pytest.raises(WebInterfaceError, match=r"review the answer for: background"):
        validate_intake_payload(
            {
                "background": "I offer premium SEO backlink services for your website.",
                "profession": "SEO seller with many services available right now.",
                "passionate_topics": "Marketing marketing marketing marketing marketing marketing marketing marketing",
                "message": "Buy now buy now buy now buy now buy now buy now buy now buy now",
                "experience": "Lots of guest posts across many websites with backlinks included always.",
                "additional_info": "Visit http://spam.example and http://spam2.example today.",
            }
        )


@pytest.mark.parametrize(
    ("profession", "background"),
    [
        (
            "Small-business finance adviser",
            "I help founders understand responsible business loan decisions, cash flow, and the personal pressure of entrepreneurship.",
        ),
        (
            "SEO strategist",
            "I have spent a decade making search information clearer and want to discuss the ethics and limitations of SEO work.",
        ),
        (
            "Recovery advocate",
            "My work grew from recovering from casino gambling and helping families discuss shame, betting, and financial repair.",
        ),
        (
            "Financial technology researcher",
            "I study crypto markets and want to discuss how ordinary people can evaluate risk without hype or easy promises.",
        ),
    ],
)
def test_validate_intake_payload_allows_legitimate_sensitive_topics(profession, background):
    """Sensitive topic words are review signals, not automatic rejection reasons."""
    validate_intake_payload({"profession": profession, "background": background})


def test_validate_intake_payload_ignores_inactive_conditional_helper_fields():
    """Stale browser-only details must not influence canonical-answer spam checks."""
    validate_intake_payload(
        {
            "background": "I am a writer exploring resilience, faith, identity, and how people rebuild after difficult changes.",
            "faith_detail": {
                "stale": "Premium SEO backlink services available. Buy now at https://one.example https://two.example"
            },
        }
    )


def test_validate_intake_payload_allows_legitimate_profile_links():
    """Real guest submissions should be able to include a website, socials, and past appearance links."""
    validate_intake_payload(
        {
            "website": "https://example.com",
            "social_handles": "https://instagram.com/example https://linkedin.com/in/example https://youtube.com/@example",
            "background": "I am a speaker and writer focused on healing, resilience, and the long work of emotional honesty.",
            "profession": "I work as a trauma-informed coach and public speaker.",
            "passionate_topics": "I care about healing, faith, leadership, reflection, emotional courage, and meaningful conversations.",
            "message": "I want listeners to leave with more hope, more honesty, and more compassion for their own journey.",
            "experience": "https://podcast-one.example https://podcast-two.example",
            "additional_info": "I would love to contribute a grounded and encouraging conversation to Mirror Talk.",
        }
    )


def test_validate_intake_payload_allows_profile_links_plus_podcast_link_in_additional_info():
    """A genuine applicant should be able to share socials and one podcast link in the final answer."""
    validate_intake_payload(
        {
            "website": "https://example.com",
            "social_handles": "\n".join(
                [
                    "Instagram: https://instagram.com/example",
                    "LinkedIn: https://linkedin.com/in/example",
                    "YouTube: https://youtube.com/@example",
                    "X/Twitter: https://x.com/example",
                    "Facebook: https://facebook.com/example",
                    "TikTok: https://tiktok.com/@example",
                ]
            ),
            "background": "I am a speaker and writer focused on healing, resilience, and the long work of emotional honesty.",
            "profession": "Author",
            "passionate_topics": "Healing",
            "message": "Hope",
            "experience": "https://podcast-one.example https://podcast-two.example",
            "additional_info": "You can also hear my podcast here: https://podcast.example/show",
        }
    )


def test_validate_intake_payload_allows_many_relevant_links():
    """Link-heavy creator submissions should still go through when the content is genuine."""
    validate_intake_payload(
        {
            "background": "Read more at https://a.example https://b.example https://c.example https://d.example https://e.example while I continue sharing honest work around healing, faith, and leadership.",
            "profession": "Speaker",
            "passionate_topics": "Faith",
            "message": "Hope",
            "experience": "I have spoken on https://f.example and hosted conversations at https://g.example.",
        }
    )


def test_validate_intake_payload_allows_no_prior_speaking_experience():
    """Applicants may answer no to the optional prior-speaking question."""
    validate_intake_payload(
        {
            "background": "I am a writer and community volunteer shaped by grief, recovery, and a desire to help people feel less alone.",
            "profession": "Writer",
            "passionate_topics": "Healing",
            "message": "Hope",
            "experience": "No",
        }
    )


def test_validate_intake_payload_rejects_low_effort_answers():
    """Very short long-form answers should be rejected."""
    with pytest.raises(WebInterfaceError):
        validate_intake_payload(
            {
                "background": "Short answer only",
                "profession": "Another short answer",
                "passionate_topics": "Too short here",
                "message": "Still too short",
                "experience": "Barely enough",
                "additional_info": "Not detailed",
            }
        )
def test_operator_schedule_action_enforces_readiness_and_allows_reasoned_override(temp_db):
    service = GuestWebService(temp_db.db_path)
    payload = {
        "guest_name": "Readiness Guest",
        "episode_title": "Readiness Episode",
        "release_date": "2099-08-10T17:00",
        "release_status": "scheduled",
        "production_status": "editing",
        "promotion_status": "needs_assets",
        "enforce_readiness": True,
    }

    with pytest.raises(WebInterfaceError, match="production ready"):
        service.create_episode(payload)

    payload["schedule_override_reason"] = "Sponsor date requires scheduling before final production and artwork"
    episode = service.create_episode(payload)
    assert episode["release_status"] == "scheduled"
    assert "Sponsor date" in service.database.list_audit_events("episode", episode["id"])[0]["reason"]


def test_fast_guest_payload_reports_real_recommendation_stats(temp_db):
    """The fast dashboard path must not present measured-looking zeros for AI fit."""
    service = GuestWebService(temp_db.db_path)
    service.create_guest(
        {
            "full_name": "Amina Hart",
            "email": "amina@example.com",
            "background": "I help people heal and rebuild meaning after difficult seasons through honest storytelling.",
            "profession": "Coach and speaker focused on healing, resilience, and emotional honesty.",
            "passionate_topics": "Healing, faith, identity, purpose, and resilient growth.",
            "message_takeaway": "Listeners can leave feeling hopeful and more courageous about their next step.",
        }
    )
    service.create_guest(
        {
            "full_name": "Promo Person",
            "background": "SEO backlink opportunity.",
            "profession": "Growth hacker",
            "passionate_topics": "Lead generation and sales funnel wins.",
        }
    )

    fast = service.list_guests(skip_expensive_enrichment=True)
    full = service.list_guests()

    assert fast["recommendation_stats"] == full["recommendation_stats"]
    stats = fast["recommendation_stats"]
    assert stats["strong_fits"] + stats["review_queue"] + stats["high_risk"] == 2
    assert stats["average_score"] > 0


def test_episode_list_summary_drops_payload_only_fields():
    """Compact planning payloads keep list fields and discard detail-only bloat."""
    episode = {
        "id": 1,
        "episode_title": "Episode",
        "published_description": "x" * 2000,
        "guest_profile_context": {"profession": "Coach"},
        "audio_enclosure_url": "https://example.com/audio.mp3",
        "public_episode_url": "https://example.com/episode",
        "rss_artwork_url": "https://example.com/art.jpg",
        "outreach_summary": {"next_step": "Confirm guest follow-up", "steps": ["a", "b"]},
        "recommendation_history": [{"id": index} for index in range(9)],
        "transcript_text": "Long transcript",
    }

    summarized = GuestWebService._summarize_episode_for_list(None, episode)

    for field_name in (
        "published_description",
        "guest_profile_context",
        "audio_enclosure_url",
        "public_episode_url",
        "rss_artwork_url",
    ):
        assert field_name not in summarized
    assert summarized["outreach_summary"] == {"next_step": "Confirm guest follow-up"}
    assert len(summarized["recommendation_history"]) == 5
    assert summarized["transcript_omitted"] is True
    assert episode["published_description"] == "x" * 2000


def test_planning_and_operations_skip_unused_podcast_insights(temp_db, monkeypatch):
    """Page payloads must not pay for podcast advisory data they never render."""
    service = GuestWebService(temp_db.db_path)

    def fail_if_called():
        raise AssertionError("podcast insights dashboard should not run for planning/operations")

    monkeypatch.setattr(service.podcast_insights, "dashboard", fail_if_called)

    planning = service.list_planning(compact=True, force_refresh=True)
    operations = service.list_operations()

    assert "podcast_advisory" not in planning
    assert "podcast_advisory" not in operations


def test_indexed_guest_links_match_conservative_scan(temp_db):
    """The dashboard link index must reproduce the exact safe matching rules."""
    service = GuestWebService(temp_db.db_path)
    guests = [
        {"id": "1", "full_name": "Amina Hart", "email": "amina@example.com", "website": "https://amina.example.com"},
        {"id": "2", "full_name": "John Graham", "email": "john@example.com", "website": "https://john.example.com"},
        {"id": "3", "full_name": "Dr. Jordan Rivers", "email": "", "website": ""},
    ]
    episodes = [
        {"id": 10, "guest_id": "1", "guest_name": "Someone Else", "guest_email": "", "website": ""},
        {"id": 11, "guest_id": None, "guest_name": "Amina Hart", "guest_email": "AMINA@example.com", "website": ""},
        {"id": 12, "guest_id": None, "guest_name": "", "guest_email": "", "website": "https://www.amina.example.com/"},
        {"id": 13, "guest_id": None, "guest_name": "John Graham Harper", "guest_email": "", "website": ""},
        {"id": 14, "guest_id": None, "guest_name": "Jordan Rivers", "guest_email": "", "website": ""},
    ]
    interviews = [
        {"id": 20, "guest_id": "2", "guest_name": "Wrong Name", "guest_email": ""},
        {"id": 21, "guest_id": None, "guest_name": "", "guest_email": "john@example.com"},
        {"id": 22, "guest_id": None, "guest_name": "Jordan Rivers", "guest_email": ""},
    ]

    indexes = service._build_guest_link_indexes(interviews, episodes)

    for guest in guests:
        keys = service._guest_link_keys(guest)
        for collection, index_name, matcher in (
            (episodes, "episodes", service._episode_belongs_to_guest),
            (interviews, "interviews", service._interview_belongs_to_guest),
        ):
            fast = service._linked_guest_records(indexes[index_name], keys)
            scanned = [record for record in collection if matcher(record, guest)]
            assert {id(record) for record in fast} == {id(record) for record in scanned}


def test_action_queue_separates_active_backlog_duplicates_and_data_quality(temp_db):
    """The default queue should focus active work and hide legacy/duplicate noise behind filters."""
    service = GuestWebService(temp_db.db_path)
    active = service.create_episode(
        {
            "guest_name": "Active Guest",
            "guest_email": "active@example.com",
            "episode_title": "Active Ready Episode",
            "interview_date": "2026-11-01",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    backlog = service.create_episode(
        {
            "guest_name": "Legacy Guest",
            "guest_email": "legacy@example.com",
            "episode_title": "Legacy Unscheduled Episode",
            "interview_date": "2020-01-01",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    duplicate_one = service.create_episode(
        {
            "guest_name": "Duplicate Guest",
            "guest_email": "duplicate@example.com",
            "episode_title": "Duplicate Episode",
            "interview_date": "2026-10-01",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    with temp_db._connect() as conn:
        duplicate_two_id = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, interview_date,
                release_status, production_status, promotion_status, source_type)
               VALUES ('Duplicate Guest', 'duplicate@example.com', 'Duplicate Episode',
                       '2026-10-01', 'unplanned', 'recorded', 'needs_assets', 'release_queue')"""
        ).lastrowid
        conn.commit()
    data_quality = service.create_episode(
        {
            "guest_name": "Status Guest",
            "guest_email": "status@example.com",
            "episode_title": "Status Mismatch Episode",
            "interview_date": "2026-09-01",
            "production_status": "ready",
            "promotion_status": "released",
        }
    )

    queue = service._build_action_queue(limit=100)
    by_episode = {}
    for item in queue["items"]:
        if item["domain"] != "episode":
            continue
        episode_id = int(item["key"].split(":")[1])
        by_episode.setdefault(episode_id, []).append(item)

    assert by_episode[active["id"]][0]["bucket"] == "active"
    assert by_episode[backlog["id"]][0]["bucket"] == "backlog"
    assert by_episode[data_quality["id"]][0]["bucket"] == "data_quality"
    duplicate_items = by_episode[duplicate_one["id"]] + by_episode[duplicate_two_id]
    assert {item["bucket"] for item in duplicate_items} == {"duplicate"}
    assert queue["counts"]["backlog"] >= 1
    assert queue["counts"]["duplicate"] >= 1
    assert queue["counts"]["data_quality"] >= 1


def test_action_queue_surfaces_duplicate_guest_identities_for_review(temp_db):
    service = GuestWebService(temp_db.db_path)
    first_id = temp_db.insert_guest({"full_name": "Queue Duplicate Guest", "email": "queue-duplicate@example.com"})
    second_id = temp_db.insert_guest({"full_name": "queue duplicate guest", "email": "Queue-Duplicate@example.com"})

    queue = service._build_action_queue(limit=100)
    duplicate_items = [
        item for item in queue["items"]
        if item.get("domain") == "guest"
        and item.get("bucket") == "duplicate"
        and item.get("next_action") == "Review duplicate guest identity"
    ]

    assert first_id != second_id
    assert len(duplicate_items) == 1
    item = duplicate_items[0]
    assert item["href"] == "/dashboard?duplicate_review=1"
    assert item["action_label"] == "Review duplicates"
    assert "active guest records share this" in item["reason"]
    assert queue["counts"]["duplicate"] >= 1


def test_action_queue_does_not_call_shared_agency_inbox_a_duplicate_guest(temp_db):
    service = GuestWebService(temp_db.db_path)
    temp_db.insert_guest({"full_name": "Agency Client One", "email": "bookings@agency.example"})
    temp_db.insert_guest({"full_name": "Agency Client Two", "email": "bookings@agency.example"})

    queue = service._build_action_queue(limit=100)

    assert not any(
        item.get("domain") == "guest" and item.get("bucket") == "duplicate"
        for item in queue["items"]
    )
    # The review modal still exposes the shared inbox group for manual review.
    assert any(group["match_type"] == "exact_email" for group in temp_db.list_identity_merge_candidates())


def test_booking_closed_period_blocks_regular_and_operator_offered_slots(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Break Guest", "email": "break@example.com"})
    service.update_guest_status(guest["id"], "accepted")
    token = service._ensure_guest_booking_token(guest["id"])
    tz_name = service._booking_timezone_name()
    tz_obj = ZoneInfo(tz_name)
    today = datetime.now(tz_obj).date()
    service.save_booking_availability({
        "timezone": tz_name,
        "weekdays": ["MO", "TU", "WE", "TH", "FR", "SA", "SU"],
        "slot_times": ["10:00", "14:00"],
        "days_ahead": 45,
        "min_notice_hours": 2,
        "conflict_buffer_minutes": 30,
        "blackouts": [],
        "closed_periods": [{
            "start_date": (today - timedelta(days=1)).isoformat(),
            "end_date": (today + timedelta(days=45)).isoformat(),
            "reason": "Podcast break",
        }],
    }, actor="operator")
    monkeypatch.setattr(GuestWebService, "_build_google_calendar_client", lambda self: None)

    closing_context = service.get_public_booking_context(token)
    assert closing_context["booking_closed"]["reason"] == "Podcast break"
    assert service.list_public_booking_slots(token)["slots"] == []

    proposed_day = today + timedelta(days=3)
    proposed_start = datetime(proposed_day.year, proposed_day.month, proposed_day.day, 11, 0, tzinfo=tz_obj)
    interview = service.create_interview({
        "guest_id": guest["id"], "guest_name": "Break Guest", "guest_email": "break@example.com",
        "scheduled_for": datetime(proposed_day.year, proposed_day.month, proposed_day.day, 9, 0, tzinfo=tz_obj).isoformat(),
        "timezone": tz_name, "status": "scheduled", "confirmation_status": "reschedule_requested",
    })
    reschedule_token = service._ensure_interview_reschedule_token(interview["id"])
    temp_db.create_interview_reschedule_proposal(
        interview_id=interview["id"], mode="specific", timezone_name=tz_name,
        options=[proposed_start.isoformat()], subject="Proposed time", body="Please confirm", created_by="operator",
    )

    availability = service.list_public_booking_slots(reschedule_token)

    assert availability["reschedule_proposal"]["options"] == [{"start": proposed_start.isoformat(), "available": False}]
    assert not any(item.get("proposed") for item in availability["slots"])
    with pytest.raises(WebInterfaceError, match="no longer available"):
        service.create_public_booking(reschedule_token, {"scheduled_for": proposed_start.isoformat(), "timezone": tz_name})


def test_booking_conflict_guard_rejects_overlap_within_buffer(temp_db):
    service = GuestWebService(temp_db.db_path)
    first = service.create_guest({"full_name": "First Guest", "email": "first@example.com"})
    second = service.create_guest({"full_name": "Second Guest", "email": "second@example.com"})
    start = datetime.now(timezone.utc) + timedelta(days=3)
    start = start.replace(minute=0, second=0, microsecond=0)
    base = {
        "timezone": "UTC", "status": "scheduled", "confirmation_status": "confirmed",
        "enforce_conflict_check": True, "conflict_duration_minutes": 60, "conflict_buffer_minutes": 30,
    }
    service.create_interview({
        **base, "guest_id": first["id"], "guest_name": "First Guest", "guest_email": "first@example.com",
        "scheduled_for": start.isoformat(),
    })
    with pytest.raises(WebInterfaceError, match="slot was just booked"):
        service.create_interview({
            **base, "guest_id": second["id"], "guest_name": "Second Guest", "guest_email": "second@example.com",
            "scheduled_for": (start + timedelta(minutes=80)).isoformat(),
        })
    far_enough = service.create_interview({
        **base, "guest_id": second["id"], "guest_name": "Second Guest", "guest_email": "second@example.com",
        "scheduled_for": (start + timedelta(minutes=95)).isoformat(),
    })
    assert far_enough["id"]


def test_booking_availability_rejects_impossible_dates_and_overlapping_closures(temp_db):
    service = GuestWebService(temp_db.db_path)
    base = {
        "timezone": service._booking_timezone_name(),
        "weekdays": ["MO"], "slot_times": ["10:00"], "days_ahead": 30, "min_notice_hours": 2,
    }
    with pytest.raises(WebInterfaceError, match="real calendar dates"):
        service.save_booking_availability({**base, "blackouts": ["2026-13-45"]}, actor="operator")
    with pytest.raises(WebInterfaceError, match="cannot overlap"):
        service.save_booking_availability({
            **base,
            "closed_periods": [
                {"start_date": "2027-01-01", "end_date": "2027-01-10"},
                {"start_date": "2027-01-10", "end_date": "2027-01-12"},
            ],
        }, actor="operator")
