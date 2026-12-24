"""English-first global partner discovery: regions, editions, scoring, and coverage."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from guest_database_manager.partner_discovery import (
    DISCOVERY_REGION_EDITIONS,
    classify_discovery_item,
    default_discovery_queries,
    flagship_calibre_queries,
    discovery_feed_url,
    extract_candidate_name,
    infer_discovery_region,
    regional_lookalike_queries,
)
from guest_database_manager.partner_intelligence import (
    PartnerIntelligence,
    PartnerIntelligenceError,
    normalize_region,
)
from guest_database_manager.database import GuestDatabase
from guest_database_manager.web_interface import GuestWebService

REGIONS = ("africa", "asia", "europe", "latin_america", "middle_east", "north_america", "oceania")


def _recent_pubdate(days_ago: int = 1) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%a, %d %b %Y %H:%M:%S +0000")


def test_default_discovery_queries_cover_all_regions_with_english_editions():
    queries = default_discovery_queries()
    by_region: dict[str, list[dict]] = {}
    for query in queries:
        by_region.setdefault(query["region"], []).append(query)
        assert query["query_text"].isascii(), "English-first discovery queries should stay ASCII English"
    assert set(REGIONS) <= set(by_region)
    for region in REGIONS:
        assert len(by_region[region]) >= 3
        config = DISCOVERY_REGION_EDITIONS[region]
        assert config["editions"]
        assert all(query["edition"] in {edition[0] for edition in config["editions"]} for query in by_region[region])
    # Global default keeps the established US English edition.
    assert discovery_feed_url("mental health author") == (
        "https://news.google.com/rss/search?q=mental+health+author+when%3A90d"
        "&hl=en-US&gl=US&ceid=US:en"
    )
    africa = next(query for query in by_region["africa"] if query["edition"] == "ZA:en")
    assert "&hl=en-ZA&gl=ZA&ceid=ZA:en" in discovery_feed_url(
        africa["query_text"], region="africa", edition=africa["edition"]
    )
    lookalikes = regional_lookalike_queries()
    assert {item["region"] for item in lookalikes} == set(REGIONS)
    assert all(item["query_text"].isascii() for item in lookalikes)


def test_discovery_rotates_across_regions_and_tags_imported_prospects(tmp_path: Path):
    intelligence = PartnerIntelligence(GuestDatabase(tmp_path / "regions.db"))
    seen_urls: list[str] = []
    counter = {"n": 0}
    suffixes = ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel", "India", "Juliet", "Kilo", "Lima")

    def fake_fetch(url: str):
        seen_urls.append(url)
        counter["n"] += 1
        n = counter["n"]
        return [{
            "title": f"Bestselling author Jane Hope {suffixes[n - 1]} announces new memoir on resilience and faith",
            "link": f"https://news.example/jane-hope-{n}",
            "published_at": _recent_pubdate(1),
            "summary": "The memoir explores faith, family, resilience, and hope.",
            "publisher": "Example News",
        }]

    imported_regions: set[str] = set()
    for max_queries in (3, 4, 4):
        summary = intelligence.run_discovery_cycle(
            actor="tester", max_queries=max_queries, max_imports=5, max_age_days=90, fetcher=fake_fetch,
        )
        assert summary["queries_run"] == max_queries
        assert summary["imported"] == max_queries
        imported_regions.update(item["region"] for item in summary["imports"])

    # By the third cycle every non-global region has been selected at least once.
    assert set(REGIONS) <= imported_regions
    assert "global" in imported_regions
    # Regional editions were actually requested from Google News.
    for ceid in ("US:en", "ZA:en", "IN:en", "GB:en", "AE:en", "CA:en", "AU:en"):
        assert any(f"ceid={ceid}" in url for url in seen_urls), ceid
    prospects = intelligence.list_prospects()
    tagged = {normalize_region(item.get("region")) for item in prospects}
    assert set(REGIONS) <= tagged
    assert all(item.get("region") for item in prospects)
    status = intelligence.discovery_status()
    assert any(query.get("region") == "africa" and query.get("edition") for query in status["queries"])


def test_region_field_validation_filtering_and_lookalike_regions(tmp_path: Path):
    service = GuestWebService(tmp_path / "region-filter.db")
    with pytest.raises(PartnerIntelligenceError, match="supported partner region"):
        service.create_partner_prospect({
            "organisation_name": "Mars Press", "partner_type": "author_publisher", "region": "mars",
        }, actor="tester")
    africa = service.create_partner_prospect({
        "organisation_name": "Nairobi Hope Press", "partner_type": "author_publisher", "region": "Africa",
    }, actor="tester")
    latam = service.create_partner_prospect({
        "organisation_name": "Editorial Esperanza", "partner_type": "author_publisher", "region": "latin america",
    }, actor="tester")
    service.create_partner_prospect({
        "organisation_name": "Unassigned Press", "partner_type": "author_publisher",
    }, actor="tester")
    assert africa["region"] == "africa" and latam["region"] == "latin_america"

    filtered = service.list_partner_prospects(region="africa")
    assert [item["organisation_name"] for item in filtered["prospects"]] == ["Nairobi Hope Press"]
    assert filtered["available_regions"] == [
        {"value": "africa", "label": "Africa", "count": 1},
        {"value": "latin_america", "label": "Latin America", "count": 1},
    ]
    assert filtered["filters"]["region"] == "africa"
    everyone = service.list_partner_prospects()
    assert everyone["total_prospects"] == 3
    assert service.list_partner_prospects(region="mars")["total_prospects"] == 3

    brief = service.partner_intelligence.lookalike_brief()
    regional = brief["regional_segments"]
    assert {item["region"] for item in regional} == set(REGIONS)
    assert all(item["search_queries"] for item in regional)
    assert next(item for item in regional if item["region"] == "africa")["label"] == "Africa"


def test_english_first_scoring_accepts_multilingual_evidence_and_regional_sources():
    evidence = [{
        "provider": "manual",
        "source_url": "https://esperanza.example/programa",
        "source_title": "Programa comunitario",
        "fact_text": (
            "Programa de salud mental comunitaria que promueve resiliencia, esperanza y propósito "
            "para familias y comunidades."
        ),
    }]
    score = PartnerIntelligence._score(
        evidence,
        "charity",
        "https://esperanza.example",
        "ana@esperanza.example",
        contact_name="Ana Ruiz",
        contact_research=[{"fact_text": "Ana Ruiz lidera el programa de salud mental."}],
        research_summary="Organización de bienestar y salud mental para familias.",
    )
    assert score["mission_alignment"] >= 20
    assert score["editorial_connection"] >= 12
    assert score["total"] >= 70

    item = {
        "title": "Leading mental health advocate Ada Okafor announces new book on resilience and faith",
        "link": "https://punchng.com/ada-okafor-book",
        "published_at": _recent_pubdate(2),
        "publisher": "Premium Times",
        "summary": "The book focuses on family, hope, and community healing.",
    }
    candidate, reason = classify_discovery_item(item, partner_type_hint="public_figure", max_age_days=90)
    assert reason == ""
    assert candidate["candidate_name"] == "Ada Okafor"
    assert extract_candidate_name("अमरा ओकाफोर") == "अमरा ओकाफोर"


def test_discovery_rejects_generic_news_headlines_and_fragments():
    publisher_cases = [
        ("Bill would add mental health services across Canada", "CBC"),
        ("Hockey Fest 2026 raises money for mental health programs", "City of Owen Sound"),
        ("Health ministers say Ottawa needs to fund mental health care", "CTV News"),
        ("Refugees forced to wait for mental health support", "CBC"),
        ("As B.C. expands mental health coverage, advocates welcome move", "CBC"),
    ]
    for title, publisher in publisher_cases:
        item = {
            "title": title,
            "link": "https://news.example/story",
            "published_at": _recent_pubdate(1),
            "publisher": publisher,
            "summary": "A general news report about mental health services.",
        }
        candidate, reason = classify_discovery_item(item, partner_type_hint="public_figure", max_age_days=90)
        assert candidate is None, (title, reason)
        assert reason in {"not_high_profile", "no_subject_name"}
    for fragment in ("Bill would add mental health", "Health ministers say Ottawa needs", "Hockey Fest 2026", "Refugees forced", "As B.C", "Recovery"):
        assert extract_candidate_name(fragment) == ""
    # A real regional profile announcement still passes with a proper name.
    regional = {
        "title": "Leading mental health advocate Ada Okafor announces new book on resilience and faith",
        "link": "https://punchng.com/ada-okafor-book",
        "published_at": _recent_pubdate(2),
        "publisher": "Premium Times",
        "summary": "The book focuses on family, hope, and community healing.",
    }
    candidate, reason = classify_discovery_item(regional, partner_type_hint="public_figure", max_age_days=90)
    assert reason == "" and candidate["candidate_name"] == "Ada Okafor"


def test_removal_is_limited_to_unreviewed_discovery_only_prospects(tmp_path: Path):
    intelligence = PartnerIntelligence(GuestDatabase(tmp_path / "removal.db"))
    item = {
        "title": "Bestselling author Jane Hope announces new memoir on resilience and faith",
        "link": "https://news.example/jane-hope-memoir",
        "published_at": _recent_pubdate(1),
        "publisher": "Premium Times",
        "summary": "The memoir explores faith, family, and resilience.",
    }
    summary = intelligence.run_discovery_cycle(
        actor="tester", max_queries=1, max_imports=1, fetcher=lambda url: [item],
    )
    assert summary["imported"] == 1
    imported_id = summary["imports"][0]["prospect_id"]
    removed = intelligence.remove_unreviewed_discovery_prospects(
        [imported_id, 999999], actor="tester", reason="false positive",
    )
    assert removed["removed_ids"] == [imported_id]
    assert {item["reason"] for item in removed["skipped"]} == {"not_found"}
    assert all(prospect["id"] != imported_id for prospect in intelligence.list_prospects())
    assert intelligence.discovery_status()["item_counts"].get("removed", 0) == 1
    assert any(
        event["event_type"] == "prospect_removed"
        for event in intelligence.database.list_audit_events("partner_prospect", imported_id)
    )

    manual = intelligence.create_prospect({
        "organisation_name": "Manual Press", "partner_type": "author_publisher",
        "research_summary": "A human-entered prospect that must never be removed by discovery cleanup.",
    }, actor="tester")
    intelligence.add_evidence(manual["id"], {
        "source_url": "https://manual.example/about", "source_title": "About",
        "fact_text": "Manual Press publishes resilience and faith books for communities.",
    }, actor="tester")
    refused = intelligence.remove_unreviewed_discovery_prospects([manual["id"]], actor="tester")
    assert refused["removed_ids"] == []
    assert refused["skipped"] == [{"id": manual["id"], "reason": "not_unreviewed_discovery_record"}]
    assert intelligence.get_prospect(manual["id"]) is not None


def test_discovery_rejects_possessive_common_noun_candidates():
    item = {
        "title": "Friend's injury inspires Pembroke athlete to be mental health advocate",
        "link": "https://news.example/pembroke-athlete",
        "published_at": _recent_pubdate(1),
        "publisher": "The Patriot Ledger",
        "summary": "The athlete now speaks about mental health and recovery.",
    }
    candidate, reason = classify_discovery_item(item, partner_type_hint="public_figure", max_age_days=90)
    assert candidate is None
    assert reason == "no_subject_name"


def test_region_inference_prefers_publisher_and_domain_evidence():
    assert infer_discovery_region("latin_america", "Billboard", "https://www.billboard.com/story") == "north_america"
    assert infer_discovery_region("europe", "CBC", "https://www.cbc.ca/news/story") == "north_america"
    assert infer_discovery_region("africa", "THISDAYLIVE", "https://www.thisdaylive.com/story") == "africa"
    assert infer_discovery_region("oceania", "Unknown Paper", "https://paper.co.uk/story") == "europe"
    assert infer_discovery_region("africa", "Unknown Paper", "https://paper.co.ke/story") == "africa"
    assert infer_discovery_region("asia", "Unknown Paper", "https://paper.com/story") == "asia"
    assert infer_discovery_region("global", "Unknown Paper", "https://paper.com/story") == "global"


def test_flagship_calibre_queries_form_a_standing_global_track():
    queries = flagship_calibre_queries(year=2026)
    assert queries
    assert all(item["source"] == "flagship_calibre_query" for item in queries)
    assert all(item["query_text"].isascii() for item in queries)
    assert {item["region"] for item in queries} == set(REGIONS) | {"global"}
    assert any("gospel" in item["query_text"].casefold() for item in queries)
    assert any("faith leader" in item["query_text"].casefold() for item in queries)
    for item in queries:
        if item["region"] == "global":
            assert item["edition"] == "US:en"
        else:
            config = DISCOVERY_REGION_EDITIONS[item["region"]]
            assert item["edition"] in {edition[0] for edition in config["editions"]}


def test_refresh_discovery_queries_registers_flagship_track_once(tmp_path: Path):
    intelligence = PartnerIntelligence(GuestDatabase(tmp_path / "flagship-track.db"))
    first = intelligence.refresh_discovery_queries(actor="tester")
    expected = len(flagship_calibre_queries())
    assert first["active_queries"] >= expected
    with intelligence.database._connect() as conn:
        flagship_rows = conn.execute(
            "SELECT COUNT(*) FROM partner_discovery_queries WHERE active = 1 AND source = 'flagship_calibre_query'"
        ).fetchone()[0]
        assert flagship_rows == expected
    second = intelligence.refresh_discovery_queries(actor="tester")
    assert second["inserted"] == 0
    with intelligence.database._connect() as conn:
        still = conn.execute(
            "SELECT COUNT(*) FROM partner_discovery_queries WHERE active = 1 AND source = 'flagship_calibre_query'"
        ).fetchone()[0]
        assert still == expected


def test_balanced_discovery_prefers_unrun_flagship_queries_within_each_region():
    rows = [
        {"id": 1, "region": "africa", "source": "regional_news_rss", "last_run_at": None},
        {"id": 2, "region": "africa", "source": "flagship_calibre_query", "last_run_at": None},
        {"id": 3, "region": "europe", "source": "regional_news_rss", "last_run_at": None},
        {"id": 4, "region": "europe", "source": "flagship_calibre_query", "last_run_at": "2026-12-01 00:00:00"},
        {"id": 5, "region": "global", "source": "news_rss", "last_run_at": None},
        {"id": 6, "region": "global", "source": "flagship_calibre_query", "last_run_at": None},
    ]
    picked = PartnerIntelligence._balanced_discovery_queries(rows, 3)
    picked_ids = {int(item["id"]) for item in picked}
    assert 2 in picked_ids and 6 in picked_ids
    assert 1 not in picked_ids and 5 not in picked_ids
    assert 4 not in picked_ids


def test_discovery_recognises_flagship_faith_and_gospel_profiles():
    item = {
        "title": "Award-winning gospel artist Ada Okafor shares faith and hope on new album",
        "link": "https://punchng.com/ada-okafor-faith-hope",
        "published_at": _recent_pubdate(1),
        "publisher": "Premium Times",
        "summary": "The gospel singer discusses faith, hope and community on her new album.",
    }
    candidate, reason = classify_discovery_item(item, partner_type_hint="public_figure", max_age_days=90)
    assert candidate is not None, reason
    assert "Ada Okafor" in candidate["candidate_name"]
    assert candidate["partner_type"] == "public_figure"
