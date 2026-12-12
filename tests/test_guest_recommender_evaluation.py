from guest_database_manager.guest_recommender import build_strategic_guest_scorecard, evaluate_guest_recommendations, score_guest


def test_recommendation_evaluation_reports_bands_disagreement_and_version():
    result = evaluate_guest_recommendations(
        [
            {"email_status": "accepted", "decision_support": {"score": 80, "suggested_decision": "approve"}},
            {"email_status": "rejected", "decision_support": {"score": 75, "suggested_decision": "approve"}},
            {"email_status": "accepted", "decision_support": {"score": 20, "suggested_decision": "decline"}},
        ]
    )

    assert result["model_version"] == "mirror-talk-intake-v1"
    assert result["evaluated_decisions"] == 3
    assert result["disagreement_count"] == 2
    assert result["override_rate"] == 0.667
    assert result["calibration_status"] == "insufficient_sample"


def test_strategic_guest_scorecard_uses_six_weighted_dimensions_without_inventing_reach():
    result = build_strategic_guest_scorecard({
        "background": "After addiction and grief, I rebuilt my life and now help families heal through honest conversations.",
        "life_experiences": "My recovery changed my identity, relationships, and understanding of purpose.",
        "profession": "Licensed therapist and author with twenty years of clinical practice.",
        "passionate_topics": "trauma healing, shame, attachment, and forgiveness",
        "message_takeaway": "Listeners can understand that recovery is possible and learn a grounded first step.",
        "core_values": "honesty compassion responsibility faith service and emotional courage",
        "additional_info": "I can discuss failures and difficult turning points without making the conversation promotional.",
        "website": "https://example.com",
        "social_media_handles": "@example",
    })

    assert set(result["dimensions"]) == {"transformation_story", "audience_relevance", "expertise_credibility", "emotional_depth", "distribution_potential", "originality"}
    assert sum(item["weight_pct"] for item in result["dimensions"].values()) == 100
    assert result["dimensions"]["distribution_potential"]["score"] == 60
    assert result["distribution_planning_score"] == 60
    assert result["distribution_affects_editorial_eligibility"] is False
    assert result["advisory_only"] is True


def test_intake_decision_support_includes_advisory_focus_classification():
    result = score_guest({
        "background": "I rebuilt my life after grief and recovery.",
        "passionate_topics": "healing trauma and self-compassion",
        "message_takeaway": "Recovery is possible.",
    })

    assert result["focus_classification"]["primary_pillar"] == "HEAL"
    assert result["focus_classification"]["source"] == "inferred"
    assert result["focus_classification"]["policy_version"] == "1.1.0"
    assert result["focus_classification"]["confidence_pct"] == 100
    assert result["focus_classification"]["evidence"][0]["source"] == "Background"
    assert result["focus_classification"]["conversation_angles"]
    assert sum(item["confidence_pct"] for item in result["focus_classification"]["pillar_scores"]) == 100


def test_focus_classification_combines_application_and_public_research_evidence():
    result = score_guest({
        "background": "I rebuilt my identity after a difficult career transition.",
        "passionate_topics": "courage, growth, confidence, and reinvention",
        "message_takeaway": "People can become who they were meant to be.",
        "guest_research": {
            "summary": "A leadership coach focused on transformation and disciplined change.",
            "likely_topics": ["identity", "growth"],
            "sources": [{"url": "https://example.com/about", "title": "A story of reinvention"}],
        },
    })["focus_classification"]

    assert result["primary_pillar"] == "BECOME"
    assert result["confidence"] == "strong"
    assert result["confidence_pct"] >= 70
    assert any(item["source"] == "Public-profile research" for item in result["evidence"])
    assert result["pillar_scores"][0]["pillar"] == "BECOME"
    assert sum(item["confidence_pct"] for item in result["pillar_scores"]) == 100


def test_focus_classification_does_not_force_a_pillar_without_evidence():
    result = score_guest({"background": "I would like to be on the podcast."})["focus_classification"]

    assert result["primary_pillar"] == ""
    assert result["confidence_pct"] == 0
    assert result["insufficient_evidence"] is True
    assert result["conversation_angles"] == []


def test_bulk_enrichment_matches_brute_force_scoring():
    """The indexed bulk path must return exactly the same advisory scores."""
    from guest_database_manager.guest_recommender import enrich_guests_with_recommendations

    guests = [
        {
            "id": "1", "full_name": "Amina Hart", "email": "amina@example.com",
            "website": "https://studio.example.com", "email_status": "accepted",
            "background": "After grief and recovery I help families heal through honest conversations about purpose.",
            "profession": "Therapist and author working in trauma healing and family resilience.",
            "passionate_topics": "healing, grief, family, purpose",
            "message_takeaway": "Recovery is possible and listeners can take a grounded first step.",
            "core_values": "honesty compassion faith service",
        },
        {
            "id": "2", "full_name": "Jordan Rivers", "email": "shared@example.com",
            "website": "https://studio.example.com", "email_status": "submitted",
            "background": "I rebuilt my life after loss and now mentor people through transformation.",
            "profession": "Mentor and community builder focused on resilience and purpose.",
            "passionate_topics": "healing, resilience, purpose, community",
            "message_takeaway": "Small honest steps can restore hope after loss.",
            "core_values": "honesty community service",
        },
        {
            "id": "3", "full_name": "Casey Lee", "email": "shared@example.com",
            "website": "https://studio.example.com", "email_status": "submitted",
            "background": "A short story about family and legacy.",
            "profession": "Writer",
            "passionate_topics": "family, legacy",
            "message_takeaway": "Legacy starts at home.",
            "core_values": "family",
        },
        {
            "id": "4", "full_name": "Priya Shah", "email": "priya@example.com",
            "website": "", "email_status": "rejected",
            "background": "", "profession": "", "passionate_topics": "",
            "message_takeaway": "", "core_values": "",
        },
    ]
    accepted_history = [guests[0]]

    indexed = enrich_guests_with_recommendations(guests)
    brute = [
        score_guest(guest, accepted_history=accepted_history, all_guests=guests)
        for guest in guests
    ]

    assert [item["decision_support"] for item in indexed] == brute
