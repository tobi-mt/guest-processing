from datetime import date, timedelta

from guest_database_manager.content_amplification import ContentAmplification
from guest_database_manager.web_interface import GuestWebService


def test_amplification_prioritizes_fresh_underperformer_and_evergreen_winner(temp_db):
    service = GuestWebService(temp_db.db_path)
    fresh = service.create_episode(
        {
            "guest_name": "Fresh Guest",
            "guest_email": "fresh@example.com",
            "episode_title": "Fresh Underperforming Episode",
            "topic": "Healing after burnout",
            "category": "Healing",
            "release_date": (date.today() - timedelta(days=30)).isoformat(),
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
            "show_notes_url": "https://example.com/episodes/fresh",
        }
    )
    evergreen = service.create_episode(
        {
            "guest_name": "Evergreen Guest",
            "guest_email": "evergreen@example.com",
            "episode_title": "Evergreen Winner Episode",
            "topic": "Purpose and resilience",
            "category": "Healing",
            "release_date": (date.today() - timedelta(days=400)).isoformat(),
            "release_status": "released",
            "production_status": "released",
            "promotion_status": "released",
            "show_notes_url": "https://example.com/episodes/evergreen",
        }
    )
    service.record_growth_observations(
        {
            "observations": [
                {
                    "episode_id": fresh["id"],
                    "provider": "spotify",
                    "metric_name": "plays_downloads",
                    "metric_value": 10,
                    "period_start": "2026-11-01",
                    "period_end": "2026-12-01",
                    "source_reference": "spotify.csv",
                },
                {
                    "episode_id": evergreen["id"],
                    "provider": "spotify",
                    "metric_name": "plays_downloads",
                    "metric_value": 300,
                    "period_start": "2026-11-01",
                    "period_end": "2026-12-01",
                    "source_reference": "spotify.csv",
                },
            ]
        },
        actor="test",
    )

    result = ContentAmplification(temp_db.db_path).opportunities(limit=10)
    by_id = {item["episode_id"]: item for item in result["opportunities"]}

    assert by_id[fresh["id"]]["action"] == "Repromote the fresh episode"
    assert by_id[evergreen["id"]]["action"] == "Re-amplify an evergreen winner"
    assert by_id[fresh["id"]]["score"] > by_id[evergreen["id"]]["score"]
    assert "utm_source=linkedin" in by_id[fresh["id"]]["tracked_links"]["linkedin"]
    assert "utm_source=instagram" in by_id[fresh["id"]]["tracked_links"]["instagram"]
    assert "utm_campaign=amplify_episode_" in by_id[fresh["id"]]["tracked_links"]["linkedin"]
    assert by_id[fresh["id"]]["drafts"]["linkedin"]
    assert by_id[fresh["id"]]["drafts"]["instagram"]
    assert by_id[fresh["id"]]["drafts"]["guest_co_promotion"]
    assert result["guardrails"]["publishes_automatically"] is False
    assert result["guardrails"]["requires_human_approval"] is True


def test_amplification_opportunities_are_review_only(temp_db):
    service = GuestWebService(temp_db.db_path)
    result = service.list_amplification_opportunities(limit=3)

    assert result["guardrails"]["publishes_automatically"] is False
    assert result["guardrails"]["schedules_posts_automatically"] is False
    assert result["guardrails"]["contacts_guests_automatically"] is False
    assert result["guardrails"]["requires_human_approval"] is True
