"""Safe discovery pipelines, evidence verification/freshness, and review-quality capture."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from guest_database_manager.database import GuestDatabase
from guest_database_manager.partner_discovery import (
    PartnerDiscoveryError,
    classify_discovery_item,
    extract_candidate_name,
    fetch_discovery_feed,
    parse_discovery_feed,
)
from guest_database_manager.partner_intelligence import PartnerIntelligence, PartnerIntelligenceError


@pytest.fixture
def intelligence(tmp_path: Path) -> PartnerIntelligence:
    return PartnerIntelligence(GuestDatabase(tmp_path / "growth-quality.db"))


def _rss(items: list[tuple[str, str, str, str]]) -> bytes:
    parts = ["<rss version=\"2.0\"><channel><title>Test feed</title>"]
    for title, link, published, publisher in items:
        parts.append(
            "<item>"
            f"<title>{title}</title><link>{link}</link>"
            f"<pubDate>{published}</pubDate>"
            f"<description>{title}</description>"
            f"<source>{publisher}</source>"
            "</item>"
        )
    parts.append("</channel></rss>")
    return "".join(parts).encode("utf-8")


def _recent_pubdate(days_ago: int = 2) -> str:
    stamp = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return stamp.strftime("%a, %d %b %Y %H:%M:%S +0000")


def test_discovery_feed_parser_and_exact_filters():
    xml = _rss([
        ("Bestselling author Jane Hope announces new memoir on resilience and faith", "https://news.example/jane-hope", _recent_pubdate(2), "People"),
        ("Local casino opens new venue", "https://news.example/casino", _recent_pubdate(1), "People"),
        ("Bestselling author Old News releases stale memoir on hope", "https://news.example/old", _recent_pubdate(200), "People"),
    ])
    items = parse_discovery_feed(xml)
    assert len(items) == 3
    fresh, reason = classify_discovery_item(items[0], partner_type_hint="public_figure", max_age_days=90)
    assert reason == ""
    assert fresh["candidate_name"] == "Jane Hope"
    assert fresh["partner_type"] == "public_figure"
    assert "People published" in fresh["fact_text"]
    stale, stale_reason = classify_discovery_item(items[2], partner_type_hint="public_figure", max_age_days=90)
    assert stale is None and stale_reason == "stale_or_future"
    blocked, blocked_reason = classify_discovery_item(items[1], partner_type_hint="brand", max_age_days=90)
    assert blocked is None and blocked_reason == "blocked_category"
    assert extract_candidate_name("Terry Bradshaw to Release New Memoir - Business Wire") == "Terry Bradshaw"
    assert extract_candidate_name("How to build a better morning routine - Blog") == ""


def test_discovery_feed_fetch_rejects_unapproved_or_private_hosts(monkeypatch):
    with pytest.raises(PartnerDiscoveryError, match="not approved"):
        fetch_discovery_feed("https://untrusted.example/rss")
    with pytest.raises(PartnerDiscoveryError):
        fetch_discovery_feed("http://127.0.0.1/rss")
    monkeypatch.setenv("MIRROR_TALK_PARTNER_DISCOVERY_FEEDS", "https://feeds.example.com/rss")
    monkeypatch.setattr("guest_database_manager.partner_sources._safe_public_url", lambda url: (_ for _ in ()).throw(PartnerDiscoveryError("Private or local network sources are not allowed.")))
    with pytest.raises(PartnerDiscoveryError, match="Private or local"):
        fetch_discovery_feed("https://feeds.example.com/rss")


def test_discovery_cycle_imports_review_only_candidates_and_dedupes(intelligence: PartnerIntelligence):
    item = {
        "title": "Bestselling author Jane Hope announces new memoir on resilience and faith",
        "link": "https://news.example/jane-hope-memoir",
        "published_at": _recent_pubdate(2),
        "publisher": "People",
        "summary": "The new memoir explores faith, family, and resilience.",
    }
    seen_urls: list[str] = []

    def fake_fetch(url: str):
        seen_urls.append(url)
        return [item, dict(item), {
            "title": "Local casino opens a venue",
            "link": "https://news.example/casino",
            "published_at": _recent_pubdate(1),
            "publisher": "People",
            "summary": "Not a fit.",
        }]

    first = intelligence.run_discovery_cycle(actor="tester", max_queries=1, max_imports=2, fetcher=fake_fetch)
    assert first["queries_run"] == 1
    assert first["queries_added"] >= 1
    assert first["imported"] == 1
    assert first["skipped"] >= 2
    assert seen_urls and seen_urls[0].startswith("https://news.google.com/rss/search?q=")
    prospect = next(p for p in intelligence.list_prospects() if p["organisation_name"] == "Jane Hope")
    assert prospect["partner_type"] == "public_figure"
    assert prospect["evidence"][0]["provider"] == "discovery_feed"
    assert prospect["evidence"][0]["verification_status"] == "verified"
    assert prospect["evidence"][0]["expires_at"]
    assert prospect["recommendation"]["recommended"] is False
    assert prospect["readiness"]["independent_source_domains"] == 1

    second = intelligence.run_discovery_cycle(actor="tester", max_queries=5, max_imports=5, fetcher=fake_fetch)
    assert second["imported"] == 0
    assert second["skipped_reasons"].get("duplicate", 0) >= 1
    status = intelligence.discovery_status()
    assert status["queries"]
    assert status["recent_runs"]
    assert status["item_counts"].get("imported", 0) == 1


def _prospect_with_sources(intelligence: PartnerIntelligence, name: str = "Hope Press") -> dict:
    prospect = intelligence.create_prospect({
        "organisation_name": name,
        "website": "https://hope.example",
        "contact_name": "Ava Stone",
        "contact_email": "ava.stone@hope.example",
        "partner_type": "author_publisher",
        "research_summary": "A values-aligned publisher with a current resilience, purpose, and faith community programme.",
    }, actor="tester")
    intelligence.add_evidence(prospect["id"], {
        "source_url": "https://hope.example/news",
        "source_title": "Launch",
        "fact_text": "Hope Press announced a new resilience, purpose and faith community book launch.",
    }, actor="tester")
    intelligence.add_evidence(prospect["id"], {
        "source_url": "https://publisher.example/releases",
        "source_title": "Coverage",
        "fact_text": "Independent coverage confirms a current personal growth, wellbeing and faith community programme.",
    }, actor="tester")
    return intelligence.get_prospect(prospect["id"])


def test_automated_evidence_is_quarantined_when_unverified_or_stale(intelligence: PartnerIntelligence):
    prospect = _prospect_with_sources(intelligence)
    intelligence.add_evidence(prospect["id"], {
        "source_url": "https://crossref.org/item/1",
        "source_title": "Crossref signal",
        "provider": "crossref",
        "fact_text": "Crossref indexes a fuzzy resilience article from a similarly named publisher.",
    }, actor="tester")
    intelligence.add_evidence(prospect["id"], {
        "source_url": "https://hope.example/old",
        "source_title": "Expired automated page",
        "provider": "first_party",
        "verification_status": "verified",
        "expires_at": "2020-01-01T00:00:00Z",
        "fact_text": "Hope Press publishes resilience and purpose books for faith communities.",
    }, actor="tester")
    loaded = intelligence.get_prospect(prospect["id"])
    crossref = next(item for item in loaded["evidence"] if item["provider"] == "crossref")
    stale = next(item for item in loaded["evidence"] if item["source_url"] == "https://hope.example/old")
    assert crossref["quality"]["fit_ready"] is False
    assert "needs_human_verification" in crossref["quality"]["issues"]
    assert stale["quality"]["fit_ready"] is False
    assert "stale" in stale["quality"]["issues"]
    assert loaded["evidence_health"]["review_required"] >= 1
    assert loaded["evidence_health"]["stale"] >= 1
    assert loaded["readiness"]["independent_source_domains"] == 2

    stale_only = intelligence.create_prospect({
        "organisation_name": "Stale Signals",
        "website": "https://stale.example",
        "contact_name": "Ava Stone",
        "contact_email": "ava@stale.example",
        "partner_type": "author_publisher",
    }, actor="tester")
    intelligence.add_evidence(stale_only["id"], {
        "source_url": "https://stale.example/old",
        "source_title": "Old page",
        "provider": "first_party",
        "verification_status": "verified",
        "expires_at": "2020-01-01T00:00:00Z",
        "fact_text": "Stale Signals publishes resilience and purpose books for faith communities.",
    }, actor="tester")
    intelligence.add_evidence(stale_only["id"], {
        "source_url": "https://news.example/stale",
        "source_title": "Independent",
        "fact_text": "Independent coverage describes Stale Signals and its resilience and faith community work.",
    }, actor="tester")
    with pytest.raises(PartnerIntelligenceError, match="fresh verification"):
        intelligence.draft_pitch(stale_only["id"], actor="tester")


def test_quality_reviews_and_outcome_summaries_are_recorded(intelligence: PartnerIntelligence):
    prospect = _prospect_with_sources(intelligence)
    intelligence.add_contact_research(prospect["id"], {
        "contact_name": "Ava Stone",
        "source_url": "https://hope.example/team",
        "source_title": "Team",
        "fact_text": "Ava Stone leads partnerships at Hope Press.",
    }, actor="tester")
    drafted = intelligence.draft_pitch(prospect["id"], actor="tester")
    draft_id = drafted["drafts"][0]["id"]
    reviewed = intelligence.record_quality_review(draft_id, {
        "evidence_accuracy": 5,
        "personalization": 4,
        "clarity": 5,
        "compliance": 5,
        "notes": "Specific and well grounded.",
    }, actor="editor")
    assert len(reviewed["quality_reviews"]) == 1
    assert reviewed["quality_reviews"][0]["overall"] == 5
    assert reviewed["quality_reviews"][0]["notes"] == "Specific and well grounded."
    summary = intelligence.quality_summary()
    assert summary["total_reviews"] == 1
    assert summary["by_template_angle"][0]["overall"] == 5.0
    assert summary["by_template_angle"][0]["personalization"] == 4.0
    events = intelligence.database.list_audit_events("partner_pitch", draft_id)
    assert any(event["event_type"] == "quality_reviewed" for event in events)
    with pytest.raises(PartnerIntelligenceError, match="1 to 5"):
        intelligence.record_quality_review(draft_id, {
            "evidence_accuracy": 9, "personalization": 4, "clarity": 4, "compliance": 4,
        }, actor="editor")
    intelligence.record_outcome(prospect["id"], {"outcome": "replied", "pitch_draft_id": draft_id}, actor="editor")
    assert intelligence.outcome_summary()["counts"].get("replied") == 1
