from pathlib import Path

import pytest

from guest_database_manager.database import GuestDatabase
from guest_database_manager.partner_intelligence import PartnerIntelligence, PartnerIntelligenceError
from guest_database_manager.web_interface import GuestWebService
from guest_database_manager.partner_sources import ContactObservation, ProviderResult, SourceEvidence


@pytest.fixture
def intelligence(tmp_path: Path) -> PartnerIntelligence:
    return PartnerIntelligence(GuestDatabase(tmp_path / "partner-intelligence.db"))


def _prospect(service: PartnerIntelligence) -> dict:
    return service.create_prospect(
        {
            "organisation_name": "Hope Press",
            "website": "https://hope.example",
            "contact_name": "Ava",
            "contact_email": "ava@hope.example",
            "partner_type": "author_publisher",
        },
        actor="tester",
    )


def _add_two_sources(service: PartnerIntelligence, prospect_id: int) -> None:
    service.add_evidence(prospect_id, {"source_url": "https://hope.example/news", "source_title": "News", "fact_text": "Hope Press announced a new resilience and purpose book launch."}, actor="tester")
    service.add_evidence(prospect_id, {"source_url": "https://publisher.example/releases", "source_title": "Release", "fact_text": "The publisher confirmed a new programme supporting personal growth, wellbeing and faith community."}, actor="tester")


def test_pitch_requires_two_independent_sources(intelligence: PartnerIntelligence):
    prospect = _prospect(intelligence)
    intelligence.add_evidence(prospect["id"], {"source_url": "https://hope.example/news", "source_title": "News", "fact_text": "Hope Press announced a new resilience and purpose book launch."}, actor="tester")

    with pytest.raises(PartnerIntelligenceError, match="independent public sources"):
        intelligence.draft_pitch(prospect["id"], actor="tester")


def test_review_gate_blocks_handoff_until_approved(intelligence: PartnerIntelligence):
    prospect = _prospect(intelligence)
    _add_two_sources(intelligence, prospect["id"])
    with pytest.raises(PartnerIntelligenceError, match="named contact"):
        intelligence.draft_pitch(prospect["id"], actor="tester")
    intelligence.add_contact_research(prospect["id"], {"contact_name": "Ava", "source_url": "https://hope.example/team", "source_title": "Team", "fact_text": "Ava leads Hope Press's current resilience and personal growth publishing programme."}, actor="tester")
    drafted = intelligence.draft_pitch(prospect["id"], actor="tester")

    with pytest.raises(PartnerIntelligenceError, match="human-approved"):
        intelligence.record_outcome(prospect["id"], {"outcome": "handed_off"}, actor="tester")

    draft_id = drafted["drafts"][0]["id"]
    intelligence.review_draft(draft_id, "approved", actor="editor", reason="Facts checked")
    result = intelligence.record_outcome(prospect["id"], {"outcome": "handed_off", "pitch_draft_id": draft_id}, actor="editor")
    assert result["status"] == "approved"
    assert "Ava leads Hope Press" in drafted["drafts"][0]["body"]


def test_contact_can_be_added_after_imported_research(intelligence: PartnerIntelligence):
    prospect = intelligence.create_prospect({"organisation_name": "New Partner", "website": "https://new.example", "partner_type": "wellbeing"}, actor="tester")
    updated = intelligence.set_contact(prospect["id"], {"contact_name": "Jordan", "contact_email": "jordan@new.example"}, actor="tester")
    assert updated["contact_name"] == "Jordan"
    assert updated["contact_email"] == "jordan@new.example"


def test_opt_out_creates_suppression_and_audit_event(intelligence: PartnerIntelligence):
    prospect = _prospect(intelligence)
    result = intelligence.record_outcome(prospect["id"], {"outcome": "opted_out", "notes": "Requested no future contact"}, actor="editor")

    assert result["status"] == "suppressed"
    events = intelligence.database.list_audit_events("partner_prospect", prospect["id"])
    assert any(event["event_type"] == "outcome_opted_out" for event in events)

    with pytest.raises(PartnerIntelligenceError, match="suppressed"):
        _prospect(intelligence)


def test_curated_suggestion_imports_source_backed_research(tmp_path: Path):
    service = GuestWebService(tmp_path / "partner-suggestions.db")
    suggestions = service.list_partner_suggestions()["suggestions"]

    assert suggestions
    imported = service.import_partner_suggestion(0, actor="tester")
    assert len(imported["evidence"]) == len(suggestions[0]["evidence"])

    with pytest.raises(PartnerIntelligenceError, match="already been imported"):
        service.import_partner_suggestion(0, actor="tester")


def test_semantic_strategy_creates_three_tailored_editable_drafts(tmp_path: Path):
    class FakeAI:
        def generate_partner_strategy(self, context):
            assert len(context["evidence"]) == 2
            return {
                "score": 91, "confidence": "high", "rationale": "Strong verified launch alignment.",
                "risks": [], "angles": [],
                "emails": [
                    {"angle_title": f"Angle {index}", "subject": f"Subject {index}",
                     "body": f"Hello Ava,\n\nA source-backed tailored partnership email number {index}.\n\nWarmly,\nTobi"}
                    for index in range(1, 4)
                ],
            }

    service = PartnerIntelligence(GuestDatabase(tmp_path / "semantic.db"), ai_factory=lambda: FakeAI())
    prospect = _prospect(service)
    _add_two_sources(service, prospect["id"])
    service.add_contact_research(prospect["id"], {"contact_name": "Ava", "source_url": "https://hope.example/team", "source_title": "Team", "fact_text": "Ava leads the publisher's resilience and purpose programme."}, actor="tester")

    analyzed = service.analyze_fit(prospect["id"], actor="tester", episode_context=[{"title": "Resilience"}])
    drafted = service.draft_pitch(prospect["id"], actor="tester")

    assert analyzed["fit_score"] == 91
    assert analyzed["confidence"] == "high"
    assert len(drafted["drafts"]) == 3
    edited = service.update_draft(drafted["drafts"][0]["id"], {"subject": "Edited", "body": "Hello Ava,\n\nThis is the complete, carefully edited partnership email.\n\nTobi"}, actor="editor")
    assert edited["drafts"][0]["subject"] == "Edited"


def test_approved_partner_handoff_is_idempotently_queued(intelligence: PartnerIntelligence):
    prospect = _prospect(intelligence)
    _add_two_sources(intelligence, prospect["id"])
    intelligence.add_contact_research(prospect["id"], {"contact_name": "Ava", "source_url": "https://hope.example/team", "source_title": "Team", "fact_text": "Ava leads Hope Press's resilience publishing programme."}, actor="tester")
    drafted = intelligence.draft_pitch(prospect["id"], actor="tester")
    draft_id = drafted["drafts"][0]["id"]
    intelligence.review_draft(draft_id, "approved", actor="editor")

    first = intelligence.queue_approved_draft(draft_id, actor="editor")
    second = intelligence.queue_approved_draft(draft_id, actor="editor")

    assert first["drafts"][0]["outbox_id"] == second["drafts"][0]["outbox_id"]
    assert intelligence.database.get_email_outbox_count() == 1


def test_apollo_candidates_are_normalized_with_provenance(tmp_path: Path):
    class FakeApollo:
        def search_decision_makers(self, domain):
            assert domain == "hope.example"
            return [{"provider_record_id": "apollo-1", "contact_name": "Ava Stone",
                     "contact_email": "ava@hope.example", "role_title": "Head of Partnerships",
                     "confidence": "high", "verification_status": "verified",
                     "source_url": "https://linkedin.com/in/ava"}]

    service = PartnerIntelligence(GuestDatabase(tmp_path / "apollo.db"), apollo_factory=lambda: FakeApollo())
    prospect = _prospect(service)
    enriched = service.discover_contacts_with_apollo(prospect["id"], actor="tester")

    candidate = enriched["contact_candidates"][0]
    assert candidate["provider"] == "apollo"
    assert candidate["verification_status"] == "verified"
    selected = service.select_contact_candidate(prospect["id"], candidate["id"], actor="tester")
    assert selected["contact_name"] == "Ava Stone"


def test_apollo_export_import_creates_unselected_review_candidate(tmp_path: Path):
    service = PartnerIntelligence(GuestDatabase(tmp_path / "apollo-export.db"))
    csv_text = "\n".join([
        "First Name,Last Name,Title,Company Name,Email,Email Status,Website,Person Linkedin Url,Primary Email Catch-all Status,Industry,Apollo Contact Id,Primary Email Last Verified At",
        "Ava,Stone,Head of Partnerships,Hope Press,ava@hope.example,verified,https://hope.example,https://linkedin.com/in/ava,not catch-all,Publishing,apollo-1,2026-08-20",
    ])

    preview = service.preview_apollo_csv(csv_text)
    result = service.import_apollo_csv(csv_text, actor="tester")
    prospect = result["prospects"][0]

    assert preview["high_confidence"] == 1
    assert result["created_prospects"] == 1
    assert prospect["contact_name"] == ""
    assert prospect["contact_candidates"][0]["provider"] == "apollo_export"
    assert prospect["evidence"] == []


def test_pitch_studio_selection_retires_alternatives_and_attributes_outcome(intelligence: PartnerIntelligence):
    prospect = _prospect(intelligence)
    _add_two_sources(intelligence, prospect["id"])
    intelligence.add_contact_research(prospect["id"], {"contact_name": "Ava", "source_url": "https://hope.example/team", "source_title": "Team", "fact_text": "Ava leads Hope Press's resilience publishing programme."}, actor="tester")
    drafted = intelligence.draft_pitch(prospect["id"], actor="tester", preferences={"template_id": "co_marketing", "tone": "concise"})
    active_drafts = [item for item in drafted["drafts"] if item["status"] == "draft"]
    assert len(active_drafts) == 3
    assert all("Mirror Talk: Soulful Conversations" in item["body"] for item in active_drafts)

    chosen_id = drafted["drafts"][0]["id"]
    selected = intelligence.select_draft(chosen_id, actor="editor")
    chosen = next(item for item in selected["drafts"] if item["id"] == chosen_id)
    assert chosen["selected_at"]
    assert chosen["template_id"] == "co_marketing"
    assert chosen["tone"] == "concise"
    assert len([item for item in selected["drafts"] if item["status"] == "retired"]) == 2

    intelligence.review_draft(chosen_id, "approved", actor="editor")
    intelligence.queue_approved_draft(chosen_id, actor="editor")
    intelligence.record_outcome(prospect["id"], {"outcome": "replied", "pitch_draft_id": chosen_id}, actor="editor")
    performance = intelligence.pitch_performance()
    assert performance[0]["replies"] == 1
    assert performance[0]["sample_size"] == 1
    assert performance[0]["reply_rate_pct"] == 100.0
    assert performance[0]["meeting_rate_pct"] == 0.0


def test_multi_source_enrichment_isolated_and_source_grounded(tmp_path: Path):
    class FakeSources:
        def first_party(self, organisation, website):
            return ProviderResult("first_party", [SourceEvidence("first_party", "https://hope.example/about", "About", "Hope Press publishes evidence-led resilience and purpose resources.", confidence="high")], [ContactObservation("first_party", "https://hope.example/contact", contact_email="partners@hope.example", role_title="Partnerships", confidence="high")], ["0000-0002-1825-0097"])
        def media_feeds(self, organisation, website):
            return ProviderResult("media_feeds", [SourceEvidence("media_feeds", "https://hope.example/feed/item", "Launch", "Hope Press published a current programme launch announcement.", "timely_signal", "high")])
        def wikidata(self, organisation): return ProviderResult("wikidata", [SourceEvidence("wikidata", "https://wikidata.org/wiki/Q1", "Hope Press", "Wikidata describes Hope Press as an independent publisher.", "structured_identity")])
        def openalex(self, organisation): return ProviderResult("openalex")
        def crossref(self, organisation): return ProviderResult("crossref")
        def gdelt(self, organisation): return ProviderResult("gdelt")
        def orcid(self, ids, organisation=""): return ProviderResult("orcid", [SourceEvidence("orcid", "https://orcid.org/0000-0002-1825-0097", "ORCID", "ORCID identifies Ava Stone's public researcher profile.", "person_identity", "high")])

    service = PartnerIntelligence(GuestDatabase(tmp_path / "sources.db"), public_source_factory=FakeSources)
    prospect = service.create_prospect({"organisation_name":"Hope Press","website":"https://hope.example","partner_type":"author_publisher"}, actor="tester")
    enriched = service.enrich_from_free_sources(prospect["id"], actor="tester")

    assert {item["provider"] for item in enriched["evidence"]} >= {"first_party", "media_feeds", "wikidata", "orcid"}
    assert any(item["contact_email"] == "partners@hope.example" for item in enriched["contact_candidates"])
    latest = {item["provider"]: item for item in enriched["source_coverage"]}
    assert latest["first_party"]["status"] == "completed"
    assert latest["openalex"]["status"] == "completed"
    assert latest["openalex"]["error_code"] == "no_results"


def test_existing_asset_like_contact_candidates_are_hidden(intelligence: PartnerIntelligence):
    prospect = _prospect(intelligence)
    with intelligence.database._connect() as conn:
        conn.execute("""INSERT INTO partner_contact_candidates
            (prospect_id, contact_email, source_url, provider, confidence, verification_status, evidence_text)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (prospect["id"], "ecom-swiper@11.0.5.js", "https://hope.example", "first_party", "medium", "published", "Asset reference"))
        conn.commit()
    assert intelligence.get_prospect(prospect["id"])["contact_candidates"] == []


def test_pitch_includes_source_backed_reach_proof(tmp_path: Path):
    """Pitches should use verified reach proof instead of vague audience claims."""
    service = PartnerIntelligence(
        GuestDatabase(tmp_path / "reach-proof.db"),
        reach_proof_factory=lambda: {
            "lifetime_downloads_plays_views": 1_953_569,
            "listening_watch_hours": 12_233.1,
            "countries_reached": 89,
            "platforms_available": 35,
            "released_episodes": 458,
            "source_note": "Source-backed lifetime figures.",
        },
    )
    prospect = _prospect(service)
    _add_two_sources(service, prospect["id"])
    service.add_contact_research(
        prospect["id"],
        {
            "contact_name": "Ava",
            "source_url": "https://hope.example/ava",
            "source_title": "Ava profile",
            "fact_text": "Ava leads partnerships and community programmes at Hope Press.",
        },
        actor="tester",
    )

    drafted = service.draft_pitch(prospect["id"], actor="tester")
    body = drafted["drafts"][0]["body"]

    assert "1,953,569 lifetime downloads, plays and views" in body
    assert "12,233 listening and watch hours" in body
    assert "listeners in 89 countries" in body
    assert "35 confirmed listening and watching destinations" in body
    assert "458 released episodes" in body
    assert "source-backed summary" in body


def test_partner_prospect_suggests_relevant_decision_maker_roles(tmp_path: Path):
    """The recipient step should suggest realistic roles instead of starting blank."""
    service = PartnerIntelligence(GuestDatabase(tmp_path / "roles.db"))
    prospect = service.create_prospect(
        {
            "organisation_name": "Community Hope Network",
            "website": "https://communityhope.example",
            "partner_type": "faith_community",
        },
        actor="tester",
    )

    roles = service.get_prospect(prospect["id"])["suggested_roles"]

    assert "Programme Director" in roles
    assert "Partnerships Manager" in roles


def test_partner_engine_runs_bounded_research_and_prepares_review_items(tmp_path: Path, monkeypatch):
    """One engine cycle should enrich, score, research a recipient, and draft without sending."""
    service = GuestWebService(tmp_path / "partner-engine.db")
    monkeypatch.setattr(
        "guest_database_manager.web_interface.curated_signals",
        lambda: [],
    )
    prospect = service.partner_intelligence.create_prospect(
        {
            "organisation_name": "Hope Press",
            "website": "https://hope.example",
            "contact_name": "Ava",
            "contact_email": "ava@hope.example",
            "partner_type": "author_publisher",
            "research_summary": "A values-aligned publisher with a timely resilience programme.",
        },
        actor="tester",
    )
    service.partner_intelligence.add_evidence(
        prospect["id"],
        {
            "source_url": "https://hope.example/news",
            "source_title": "News",
            "fact_text": "Hope Press announced a new resilience and purpose book launch.",
        },
        actor="tester",
    )
    service.partner_intelligence.add_evidence(
        prospect["id"],
        {
            "source_url": "https://publisher.example/releases",
            "source_title": "Release",
            "fact_text": "The publisher confirmed a new programme supporting personal growth and community healing.",
        },
        actor="tester",
    )
    monkeypatch.setattr(
        service.partner_intelligence,
        "enrich_from_free_sources",
        lambda prospect_id, *, actor: service.partner_intelligence.get_prospect(prospect_id),
    )

    def fake_analyze(prospect_id: int, *, actor: str, episode_context=None, pitch_preferences=None):
        with service.partner_intelligence.database._connect() as conn:
            conn.execute(
                "UPDATE partner_prospects SET fit_score = 85, confidence = 'high' WHERE id = ?",
                (prospect_id,),
            )
            conn.commit()
        return service.partner_intelligence.get_prospect(prospect_id)

    monkeypatch.setattr(service.partner_intelligence, "analyze_fit", fake_analyze)

    def fake_contact_research(prospect_id: int, *, actor: str):
        return service.partner_intelligence.add_contact_research(
            prospect_id,
            {
                "contact_name": "Ava",
                "source_url": "https://hope.example/ava",
                "source_title": "Ava profile",
                "fact_text": "Ava leads partnerships and community programmes at Hope Press.",
            },
            actor=actor,
        )

    monkeypatch.setattr(
        service.partner_intelligence,
        "research_contact_from_public_web",
        fake_contact_research,
    )

    summary = service.run_partner_engine_cycle(actor="tester", max_prospects=1)
    refreshed = service.partner_intelligence.get_prospect(prospect["id"])

    assert summary["prospects_processed"] == 1
    assert summary["fit_analyzed"] >= 1
    assert summary["drafts_created"] >= 1
    assert refreshed["contact_research"]
    assert refreshed["drafts"]
    assert all(draft["status"] == "draft" for draft in refreshed["drafts"])
    assert refreshed["outbox_id"] is None if "outbox_id" in refreshed else True

    status = service.partner_engine_status()
    assert status["last_run"]["status"] in {"completed", "partial"}
    assert status["last_run"]["details"]["drafts_created"] >= 1
    assert status["running"] is False


def test_partner_engine_falls_back_to_public_web_for_recipient_candidates(tmp_path: Path, monkeypatch):
    """When Apollo is unavailable, public-web research should still surface recipient candidates."""
    service = GuestWebService(tmp_path / "partner-engine-public-web.db")
    monkeypatch.setattr("guest_database_manager.web_interface.curated_signals", lambda: [])
    prospect = service.partner_intelligence.create_prospect(
        {
            "organisation_name": "Restore Community",
            "website": "https://restore.example",
            "partner_type": "faith_community",
            "research_summary": "A timely community renewal programme.",
        },
        actor="tester",
    )
    service.partner_intelligence.add_evidence(
        prospect["id"],
        {
            "source_url": "https://restore.example/programme",
            "source_title": "Programme",
            "fact_text": "Restore Community launched a renewal and leadership programme for faith leaders.",
        },
        actor="tester",
    )
    monkeypatch.setattr(
        service.partner_intelligence,
        "enrich_from_free_sources",
        lambda prospect_id, *, actor: service.partner_intelligence.get_prospect(prospect_id),
    )

    def fake_public_web(prospect_id: int, *, actor: str):
        with service.partner_intelligence.database._connect() as conn:
            conn.execute(
                """INSERT INTO partner_contact_candidates
                   (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                    evidence_text, provider, verification_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    prospect_id,
                    "Jordan Lee",
                    "jordan@restore.example",
                    "Programme Director",
                    "medium",
                    "https://restore.example/team",
                    "Jordan Lee is listed as Programme Director.",
                    "public_web",
                    "published",
                ),
            )
            conn.commit()
        return service.partner_intelligence.get_prospect(prospect_id)

    monkeypatch.setattr(service.partner_intelligence, "enrich_from_public_web", fake_public_web)

    summary = service.run_partner_engine_cycle(actor="tester", max_prospects=1)
    refreshed = service.partner_intelligence.get_prospect(prospect["id"])

    assert summary["public_web_runs"] == 1
    assert summary["contact_candidates"] >= 1
    assert refreshed["contact_candidates"][0]["contact_name"] == "Jordan Lee"
    assert not refreshed["contact_name"]


def test_select_best_contact_candidate_chooses_highest_confidence(tmp_path: Path):
    service = PartnerIntelligence(GuestDatabase(tmp_path / "best-contact.db"))
    prospect = _prospect(service)
    with service.database._connect() as conn:
        conn.execute(
            """INSERT INTO partner_contact_candidates
               (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                evidence_text, provider, verification_status)
               VALUES (?, 'Medium Person', 'medium@hope.example', 'Marketing Manager', 'medium',
                       'https://hope.example/team', 'Listed as marketing manager.', 'public_web', 'published')""",
            (prospect["id"],),
        )
        conn.execute(
            """INSERT INTO partner_contact_candidates
               (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                evidence_text, provider, verification_status)
               VALUES (?, 'Ava High', 'ava@hope.example', 'Partnerships Director', 'high',
                       'https://hope.example/ava', 'Listed as partnerships director.', 'public_web', 'verified')""",
            (prospect["id"],),
        )
        conn.commit()

    selected = service.select_best_contact_candidate(prospect["id"], actor="tester")

    assert selected["contact_name"] == "Ava High"
    assert selected["contact_email"] == "ava@hope.example"


def test_lookalike_brief_uses_best_fit_partner_types_and_reach_proof(tmp_path: Path):
    service = PartnerIntelligence(
        GuestDatabase(tmp_path / "lookalikes.db"),
        reach_proof_factory=lambda: {"lifetime_downloads_plays_views": 1_955_777, "countries_reached": 89},
    )
    prospect = service.create_prospect(
        {
            "organisation_name": "Hope Press",
            "website": "https://hope.example",
            "partner_type": "author_publisher",
            "research_summary": "A values-aligned publisher.",
        },
        actor="tester",
    )
    with service.database._connect() as conn:
        conn.execute("UPDATE partner_prospects SET fit_score = 85 WHERE id = ?", (prospect["id"],))
        conn.commit()

    brief = service.lookalike_brief()

    assert brief["best_fit_partners"][0]["organisation_name"] == "Hope Press"
    assert brief["segments"][0]["partner_type"] == "author_publisher"
    assert brief["segments"][0]["search_queries"]
    assert brief["reach_proof"]["lifetime_downloads_plays_views"] == 1_955_777
    assert "not verified organisations" in brief["source_note"]


def test_partner_engine_auto_selects_only_single_high_confidence_candidate(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "partner-auto-select.db")
    monkeypatch.setattr("guest_database_manager.web_interface.curated_signals", lambda: [])
    monkeypatch.setenv("MIRROR_TALK_PARTNER_AUTO_SELECT_HIGH_CONFIDENCE", "true")
    prospect = service.partner_intelligence.create_prospect(
        {
            "organisation_name": "Restore Community",
            "website": "https://restore.example",
            "partner_type": "faith_community",
            "research_summary": "A timely community renewal programme.",
        },
        actor="tester",
    )
    service.partner_intelligence.add_evidence(
        prospect["id"],
        {
            "source_url": "https://restore.example/programme",
            "source_title": "Programme",
            "fact_text": "Restore Community launched a renewal and leadership programme for faith leaders.",
        },
        actor="tester",
    )
    with service.partner_intelligence.database._connect() as conn:
        conn.execute(
            """INSERT INTO partner_contact_candidates
               (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                evidence_text, provider, verification_status)
               VALUES (?, 'Jordan Lee', 'jordan@restore.example', 'Programme Director', 'high',
                       'https://restore.example/team', 'Listed as programme director.', 'public_web', 'verified')""",
            (prospect["id"],),
        )
        conn.commit()
    monkeypatch.setattr(
        service.partner_intelligence,
        "enrich_from_free_sources",
        lambda prospect_id, *, actor: service.partner_intelligence.get_prospect(prospect_id),
    )
    monkeypatch.setattr(
        service.partner_intelligence,
        "analyze_fit",
        lambda prospect_id, *, actor, episode_context=None, pitch_preferences=None: service.partner_intelligence.get_prospect(prospect_id),
    )
    monkeypatch.setattr(
        service.partner_intelligence,
        "research_contact_from_public_web",
        lambda prospect_id, *, actor: service.partner_intelligence.get_prospect(prospect_id),
    )

    summary = service.run_partner_engine_cycle(actor="tester", max_prospects=1)
    refreshed = service.partner_intelligence.get_prospect(prospect["id"])

    assert summary["auto_selected"] == 1
    assert refreshed["contact_name"] == "Jordan Lee"
    assert service.partner_engine_status()["auto_select_high_confidence"] is True


def test_recommended_partners_require_recipient_and_show_reasons(intelligence: PartnerIntelligence):
    flagship = intelligence.create_prospect(
        {
            "organisation_name": "Celebrity Voice",
            "website": "https://voice.example",
            "partner_type": "public_figure",
            "research_summary": "A bestselling author and award-winning speaker with a new resilience book.",
        },
        actor="tester",
    )
    for source_url, fact in (
        ("https://voice.example/news", "Celebrity Voice announced a new bestselling book and speaking tour about resilience, purpose and healing."),
        ("https://publisher.example/voice", "Independent coverage confirms the author's new book and faith community programme."),
    ):
        intelligence.add_evidence(flagship["id"], {"source_url": source_url, "source_title": "Coverage", "fact_text": fact}, actor="tester")

    no_recipient = intelligence.get_prospect(flagship["id"])
    assert no_recipient["tier"] == "flagship"
    assert no_recipient["fit_score"] >= 70
    assert no_recipient["recommendation"]["recommended"] is False
    assert "Needs a verified recipient" in no_recipient["recommendation"]["reasons"]
    assert intelligence.recommended_prospects() == []

    named = intelligence.create_prospect(
        {
            "organisation_name": "Hope Press",
            "website": "https://hope.example",
            "contact_name": "Ava Stone",
            "contact_email": "ava.stone@hope.example",
            "partner_type": "author_publisher",
            "research_summary": "A values-aligned publisher with a current resilience programme.",
        },
        actor="tester",
    )
    _add_two_sources(intelligence, named["id"])
    loaded = intelligence.get_prospect(named["id"])
    assert loaded["recommendation"]["recommended"] is True
    assert loaded["recommendation"]["recipient_kind"] == "named_person"
    assert "Named recipient with verified email" in loaded["recommendation"]["reasons"]
    assert [item["id"] for item in intelligence.recommended_prospects()] == [named["id"]]


def test_role_inbox_fallback_requires_strong_fit_and_allows_drafting(intelligence: PartnerIntelligence):
    weak = intelligence.create_prospect(
        {
            "organisation_name": "Small Team",
            "website": "https://small.example",
            "partner_type": "author_publisher",
        },
        actor="tester",
    )
    intelligence.add_evidence(
        weak["id"],
        {"source_url": "https://small.example/about", "source_title": "About", "fact_text": "Small Team publishes community stories."},
        actor="tester",
    )
    assert intelligence.get_prospect(weak["id"])["fit_score"] < 75
    with pytest.raises(PartnerIntelligenceError, match="team inbox is only a fallback"):
        intelligence.set_contact(
            weak["id"],
            {"contact_name": "Partnerships team", "contact_email": "partnerships@small.example"},
            actor="tester",
        )

    strong = intelligence.create_prospect(
        {
            "organisation_name": "Hope Press",
            "website": "https://hope.example",
            "partner_type": "author_publisher",
        },
        actor="tester",
    )
    _add_two_sources(intelligence, strong["id"])
    assert intelligence.get_prospect(strong["id"])["fit_score"] >= 75
    selected = intelligence.set_contact(
        strong["id"],
        {"contact_name": "Partnerships team", "contact_email": "partnerships@hope.example"},
        actor="tester",
    )
    assert selected["recipient_kind"] == "role_inbox"
    assert selected["readiness"]["role_inbox_fallback"] is True
    assert selected["recommendation"]["recommended"] is True
    drafted = intelligence.draft_pitch(strong["id"], actor="tester")
    assert drafted["drafts"][0]["status"] == "draft"
    assert "Partnerships team" in drafted["drafts"][0]["body"]


def test_high_profile_partners_are_supported_and_stretch_segments_include_flagship_reach(intelligence: PartnerIntelligence):
    figure = intelligence.create_prospect(
        {
            "organisation_name": "Award-Winning Author",
            "website": "https://author.example",
            "partner_type": "public_figure",
            "research_summary": "Bestselling author, speaker and public figure.",
        },
        actor="tester",
    )
    brand = intelligence.create_prospect(
        {
            "organisation_name": "Purpose Brand",
            "website": "https://brand.example",
            "partner_type": "brand",
            "research_summary": "A major purpose-led wellbeing brand.",
        },
        actor="tester",
    )
    assert "Publicist" in figure["suggested_roles"]
    assert "Head of Brand Partnerships" in brand["suggested_roles"]
    intelligence.add_evidence(
        figure["id"],
        {"source_url": "https://author.example/news", "source_title": "News",
         "fact_text": "Award-Winning Author announced a new bestselling resilience book and international speaking tour."},
        actor="tester",
    )
    intelligence.add_evidence(
        figure["id"],
        {"source_url": "https://media.example/profile", "source_title": "Profile",
         "fact_text": "Media coverage describes the author as a bestselling public figure and award-winning speaker."},
        actor="tester",
    )
    loaded = intelligence.get_prospect(figure["id"])
    assert loaded["tier"] == "flagship"
    assert loaded["score"]["mutual_value"] == 10
    brief = intelligence.lookalike_brief()
    assert [segment["partner_type"] for segment in brief["stretch_segments"]] == ["public_figure", "brand"]
    assert brief["stretch_goal"]["principles"]
    assert "named decision-makers" in brief["stretch_goal"]["quality_gate"].lower()


def test_partner_engine_autoselects_role_inbox_fallback_only_for_strong_fit(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "partner-engine-role-inbox.db")
    monkeypatch.setattr("guest_database_manager.web_interface.curated_signals", lambda: [])
    monkeypatch.setenv("MIRROR_TALK_PARTNER_AUTO_SELECT_HIGH_CONFIDENCE", "true")
    prospect = service.partner_intelligence.create_prospect(
        {
            "organisation_name": "Hope Press",
            "website": "https://hope.example",
            "partner_type": "author_publisher",
            "research_summary": "A values-aligned publisher with a current resilience programme.",
        },
        actor="tester",
    )
    _add_two_sources(service.partner_intelligence, prospect["id"])
    with service.partner_intelligence.database._connect() as conn:
        conn.execute(
            """INSERT INTO partner_contact_candidates
               (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                evidence_text, provider, verification_status)
               VALUES (?, '', 'partnerships@hope.example', 'Partnerships / organisation inbox', 'high',
                       'https://hope.example/contact', 'Published contact.', 'public_web', 'published')""",
            (prospect["id"],),
        )
        conn.commit()
    monkeypatch.setattr(
        service.partner_intelligence,
        "enrich_from_free_sources",
        lambda prospect_id, *, actor: service.partner_intelligence.get_prospect(prospect_id),
    )
    monkeypatch.setattr(
        service.partner_intelligence,
        "analyze_fit",
        lambda prospect_id, *, actor, episode_context=None, pitch_preferences=None:
            service.partner_intelligence.get_prospect(prospect_id),
    )

    summary = service.run_partner_engine_cycle(actor="tester", max_prospects=1)
    refreshed = service.partner_intelligence.get_prospect(prospect["id"])

    assert summary["auto_selected"] == 1
    assert summary["role_inbox_fallbacks"] == 1
    assert summary["drafts_created"] >= 1
    assert refreshed["contact_name"] == "Partnerships team"
    assert refreshed["recipient_kind"] == "role_inbox"
    assert refreshed["recommendation"]["role_inbox_fallback"] is True
    assert refreshed["recommendation"]["recommended"] is True
    assert refreshed["drafts"]


def test_partner_engine_drafts_ready_prospect_even_when_stage_is_pitch(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "partner-engine-pitch-stage.db")
    monkeypatch.setattr("guest_database_manager.web_interface.curated_signals", lambda: [])
    prospect = service.partner_intelligence.create_prospect(
        {
            "organisation_name": "Hope Press",
            "website": "https://hope.example",
            "contact_name": "Ava Stone",
            "contact_email": "ava.stone@hope.example",
            "partner_type": "author_publisher",
            "research_summary": "A values-aligned publisher with a timely resilience programme.",
        },
        actor="tester",
    )
    _add_two_sources(service.partner_intelligence, prospect["id"])
    service.partner_intelligence.add_contact_research(
        prospect["id"],
        {
            "contact_name": "Ava Stone",
            "source_url": "https://hope.example/team",
            "source_title": "Team",
            "fact_text": "Ava Stone leads partnerships at Hope Press.",
        },
        actor="tester",
    )
    assert service._partner_stage(service.partner_intelligence.get_prospect(prospect["id"])) == "pitch"
    monkeypatch.setattr(
        service.partner_intelligence,
        "enrich_from_free_sources",
        lambda prospect_id, *, actor: service.partner_intelligence.get_prospect(prospect_id),
    )
    monkeypatch.setattr(
        service.partner_intelligence,
        "analyze_fit",
        lambda prospect_id, *, actor, episode_context=None, pitch_preferences=None:
            service.partner_intelligence.get_prospect(prospect_id),
    )

    summary = service.run_partner_engine_cycle(actor="tester", max_prospects=1)
    refreshed = service.partner_intelligence.get_prospect(prospect["id"])

    assert summary["prospects_processed"] == 1
    assert summary["drafts_created"] == 1
    assert refreshed["drafts"]
    assert all(draft["status"] == "draft" for draft in refreshed["drafts"])


def test_noisy_automated_signals_do_not_inflate_fit_or_flagship(intelligence: PartnerIntelligence):
    prospect = intelligence.create_prospect(
        {
            "organisation_name": "Editorial Propulsion",
            "website": "https://propulsion.example",
            "contact_name": "Alex Founder",
            "contact_email": "alex@propulsion.example",
            "partner_type": "other",
            "research_summary": "Apollo export candidate: Founder and Head of Partnerships and Content in financial services. Organisation fit still requires public-source research.",
        },
        actor="tester",
    )
    for source_url, provider, fact in (
        ("https://crossref.org/item/1", "crossref", "Crossref indexes “Emotional Intelligence and Academic Resilience Among Students” from Editorial Propulsion."),
        ("https://openalex.org/W1", "openalex", "OpenAlex identifies Institute of Propulsion as a facility with 508 indexed works."),
    ):
        intelligence.add_evidence(
            prospect["id"],
            {"source_url": source_url, "source_title": "Signal", "fact_text": fact, "provider": provider},
            actor="tester",
        )
    with pytest.raises(PartnerIntelligenceError, match="clean, human-readable"):
        intelligence.add_evidence(
            prospect["id"],
            {"source_url": "https://propulsion.example/contact", "source_title": "Signal", "provider": "first_party",
             "fact_text": "document.documentElement.classList.add('wf-loading') @keyframes fonts-loading { 0%, 99% { color: transparent; } }"},
            actor="tester",
        )
    loaded = intelligence.get_prospect(prospect["id"])
    assert loaded["tier"] == "growth"
    assert loaded["score"]["mission_alignment"] == 6
    assert loaded["score"]["evidence_quality"] == 0
    assert loaded["fit_score"] < 70
    assert loaded["recommendation"]["recommended"] is False
    assert "Classify the partner type before recommending" in loaded["recommendation"]["reasons"]
    assert "Needs clearer mission and editorial alignment" in loaded["recommendation"]["reasons"]


def test_rescore_prospects_previews_and_updates_stale_scores(intelligence: PartnerIntelligence):
    prospect = _prospect(intelligence)
    _add_two_sources(intelligence, prospect["id"])
    with intelligence.database._connect() as conn:
        conn.execute(
            "UPDATE partner_prospects SET fit_score = 99, confidence = 'medium', score_json = ? WHERE id = ?",
            ('{"total": 10, "mission_alignment": 0, "editorial_connection": 0, "evidence_quality": 0}', prospect["id"]),
        )
        conn.commit()
    assert intelligence.get_prospect(prospect["id"])["recommendation"]["recommended"] is False

    preview = intelligence.rescore_prospects(actor="tester", dry_run=True)
    assert preview["dry_run"] is True
    assert preview["changed"] == 1
    assert preview["updated"] == 0
    assert preview["recommended_after"] is None
    assert preview["items"][0]["old_fit_score"] == 99
    assert preview["items"][0]["new_fit_score"] >= 70
    assert intelligence.get_prospect(prospect["id"])["fit_score"] == 99

    applied = intelligence.rescore_prospects(actor="tester", dry_run=False)
    assert applied["dry_run"] is False
    assert applied["updated"] == 1
    assert applied["changed"] == 1
    assert applied["recommended_after"] == 1
    refreshed = intelligence.get_prospect(prospect["id"])
    assert refreshed["fit_score"] == preview["items"][0]["new_fit_score"]
    assert refreshed["recommendation"]["recommended"] is True
    events = intelligence.database.list_audit_events("partner_prospect", prospect["id"])
    assert any(event["event_type"] == "prospect_rescored" for event in events)


def temp_db_connect(intelligence):
    return intelligence.database._connect()


def test_outcome_loop_blocks_backwards_and_duplicate_outcomes_and_tracks_recipient(intelligence):
    from guest_database_manager.partner_intelligence import PartnerIntelligenceError
    prospect = _prospect(intelligence)
    _add_two_sources(intelligence, prospect["id"])
    intelligence.add_contact_research(prospect["id"], {
        "contact_name": "Ava", "source_url": "https://hope.example/team", "source_title": "Team",
        "fact_text": "Ava leads Hope Press's current resilience and personal growth publishing programme.",
    }, actor="tester")
    drafted = intelligence.draft_pitch(prospect["id"], actor="tester")
    draft_id = drafted["drafts"][0]["id"]
    intelligence.review_draft(draft_id, "approved", actor="editor")
    intelligence.record_outcome(prospect["id"], {"outcome": "contacted", "pitch_draft_id": draft_id}, actor="editor")
    intelligence.record_outcome(prospect["id"], {"outcome": "replied", "pitch_draft_id": draft_id, "notes": "Interested"}, actor="editor")
    with pytest.raises(PartnerIntelligenceError, match="backwards"):
        intelligence.record_outcome(prospect["id"], {"outcome": "contacted", "pitch_draft_id": draft_id}, actor="editor")
    with temp_db_connect(intelligence) as conn:
        rows = conn.execute(
            "SELECT outcome, recipient_email FROM partner_outreach_outcomes WHERE pitch_draft_id=? ORDER BY id",
            (draft_id,),
        ).fetchall()
    assert [row[0] for row in rows] == ["contacted", "replied"]
    assert rows[-1][1] == "ava@hope.example"


def test_outcome_summary_includes_rates_and_template_confidence_intervals(intelligence):
    prospect = _prospect(intelligence)
    _add_two_sources(intelligence, prospect["id"])
    intelligence.add_contact_research(prospect["id"], {
        "contact_name": "Ava", "source_url": "https://hope.example/team", "source_title": "Team",
        "fact_text": "Ava leads Hope Press's current resilience and personal growth publishing programme.",
    }, actor="tester")
    drafted = intelligence.draft_pitch(prospect["id"], actor="tester")
    draft_id = drafted["drafts"][0]["id"]
    intelligence.review_draft(draft_id, "approved", actor="editor")
    intelligence.queue_approved_draft(draft_id, actor="editor")
    intelligence.record_outcome(prospect["id"], {"outcome": "replied", "pitch_draft_id": draft_id}, actor="editor")
    summary = intelligence.outcome_summary()
    assert summary["distinct_outreach_threads"] >= 1
    assert summary["rates_pct"]["replied"] > 0
    row = next(item for item in summary["by_template_angle"] if item["replies"] == 1)
    assert row["sample_size"] == 1
    assert row["reply_rate_pct"] == 100.0
    assert row["reply_rate_pct_ci_low"] is not None
    assert row["reply_rate_pct_ci_high"] is not None


def test_close_prospect_requires_reason_and_audits(intelligence):
    from guest_database_manager.partner_intelligence import PartnerIntelligenceError
    prospect = _prospect(intelligence)
    with pytest.raises(PartnerIntelligenceError, match="reason"):
        intelligence.close_prospect(prospect["id"], reason="", actor="editor")
    closed = intelligence.close_prospect(prospect["id"], reason="Not aligned with this season", actor="editor")
    assert closed["status"] == "rejected"
    events = intelligence.database.list_audit_events("partner_prospect", prospect["id"])
    assert any(event["event_type"] == "prospect_closed" for event in events)
