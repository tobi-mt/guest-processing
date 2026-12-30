from __future__ import annotations

import json

import pytest

from guest_database_manager.growth_intelligence import GrowthIntelligence
from guest_database_manager.growth_loops import GrowthLoops
from guest_database_manager.partner_intelligence import PartnerIntelligence, _classify_tier, _source_domain


def _partner_evidence(url: str, fact: str) -> dict:
    return {
        "source_url": url,
        "fact_text": fact,
        "provider": "manual",
        "confidence": "high",
        "verification_status": "verified",
        "published_at": "2026-11-01",
    }


def test_partner_independence_uses_registrable_domain_not_subdomains():
    evidence = [
        _partner_evidence("https://www.example.org/a", "A thoughtful healing and purpose story for families."),
        _partner_evidence("https://news.example.org/b", "Another resilience and faith conversation for listeners."),
    ]
    score = PartnerIntelligence._score(
        evidence, "author_publisher", "https://example.org", "author@example.org", contact_name="Alex Author"
    )
    assert _source_domain("https://www.example.org/a") == "example.org"
    assert _source_domain("https://news.example.org/b") == "example.org"
    assert score["evidence_quality"] == 4


def test_public_figure_type_does_not_auto_grant_flagship_tier():
    prospect = {
        "partner_type": "public_figure",
        "organisation_name": "Local Community Speaker",
        "research_summary": "global celebrity award-winning public figure",
        "evidence": [_partner_evidence("https://example.org/a", "Speaks locally about community resilience and hope.")],
    }
    assert _classify_tier(prospect) != "flagship"


def test_partner_tracking_secret_fails_closed_in_production(monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_ENV", "production")
    for name in (
        "MIRROR_TALK_PARTNER_TRACKING_SECRET",
        "MIRROR_TALK_SOCIAL_TOKEN_KEY",
        "MIRROR_TALK_DASHBOARD_SESSION_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="PARTNER_TRACKING_SECRET"):
        PartnerIntelligence._tracking_secret()


def test_reach_loop_uses_current_revision_once_and_is_idempotent(temp_db):
    intelligence = GrowthIntelligence(temp_db.db_path)
    observation = {
        "episode_id": None,
        "provider": "podcast_host",
        "metric_name": "downloads",
        "metric_value": 100.0,
        "period_start": "2026-12-01",
        "period_end": "2026-12-07",
        "source_reference": "host-1.csv",
    }
    intelligence.record_observations([observation], actor="collector", correlation_id="batch-1")
    intelligence.record_observations(
        [{**observation, "metric_value": 140.0}], actor="collector", correlation_id="batch-2"
    )
    loops = GrowthLoops(temp_db.db_path)
    first = loops._run_reach({"min_samples": 10, "domain": "reach"})
    second = loops._run_reach({"min_samples": 10, "domain": "reach"})
    with temp_db._connect() as conn:
        rows = conn.execute(
            "SELECT value, meta_json FROM growth_signals WHERE domain='reach' AND metric='podcast_host:downloads'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == 140.0
    assert json.loads(rows[0][1])["period_end"] == "2026-12-07"
    assert first["signals_recorded"] >= 1
    assert second["signals_recorded"] == 0


def test_partner_evidence_verification_workflow_updates_status_and_audit(temp_db):
    partner = PartnerIntelligence(temp_db)
    prospect = partner.create_prospect({
        "organisation_name": "Verification Example",
        "website": "https://verify.example",
        "partner_type": "author_publisher",
        "research_summary": "A verified review candidate.",
    }, actor="tester")
    updated = partner.add_evidence(prospect["id"], {
        "source_url": "https://verify.example/about",
        "fact_text": "The organisation publishes community resilience and healing resources for families.",
        "provider": "public_web",
        "confidence": "high",
    }, actor="tester")
    evidence = updated["evidence"][0]
    assert evidence["verification_status"] == "review_required"

    verified = partner.review_evidence(
        prospect["id"], evidence["id"], decision="verified", actor="reviewer", note="Checked the page.",
    )
    saved = next(item for item in verified["evidence"] if item["id"] == evidence["id"])
    assert saved["verification_status"] == "verified"
    assert saved["verified_at"]

    rejected = partner.review_evidence(
        prospect["id"], evidence["id"], decision="rejected", actor="reviewer", note="Source not independent.",
    )
    saved = next(item for item in rejected["evidence"] if item["id"] == evidence["id"])
    assert saved["verification_status"] == "rejected"
