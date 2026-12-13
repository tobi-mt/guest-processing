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


def test_amplification_click_attribution_and_quote_card(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Quote Guest",
            "episode_title": "A Conversation Worth Sharing",
            "topic": "Healing and purpose",
            "category": "Healing",
            "show_notes_url": "https://example.com/episodes/quote",
        }
    )
    amplifier = service.content_amplification
    amplifier.record_click(
        episode_id=episode["id"],
        platform="linkedin",
        campaign=f"amplify_episode_{episode['id']}",
        destination="https://example.com/episodes/quote?utm_source=linkedin",
        referrer="https://www.linkedin.com/",
    )

    performance = amplifier.performance()
    svg = amplifier.quote_card_svg(episode["id"])

    assert performance["by_platform"][0]["platform"] == "linkedin"
    assert performance["by_platform"][0]["clicks"] == 1
    assert performance["by_episode"][episode["id"]]["linkedin"] == 1
    assert performance["total_clicks"] == 1
    assert "<svg" in svg
    assert "Quote Guest" in svg
    assert "A Conversation Worth Sharing" in svg


def test_amplification_auto_publish_queue_is_idempotent_and_daily_limited(temp_db):
    service = GuestWebService(temp_db.db_path)
    first = service.create_episode({"guest_name": "Queue One", "episode_title": "Queue Episode One"})
    second = service.create_episode({"guest_name": "Queue Two", "episode_title": "Queue Episode Two"})
    opportunities = [
        {
            "episode_id": first["id"], "score": 90,
            "drafts": {"linkedin": "LinkedIn one", "x": "X one"},
            "tracked_links": {"linkedin": "https://example.com/one?utm_source=linkedin", "x": "https://example.com/one?utm_source=x"},
        },
        {
            "episode_id": second["id"], "score": 86,
            "drafts": {"linkedin": "LinkedIn two", "x": "X two"},
            "tracked_links": {"linkedin": "https://example.com/two?utm_source=linkedin", "x": "https://example.com/two?utm_source=x"},
        },
    ]
    amplifier = service.content_amplification

    queued = amplifier.queue_auto_publish(
        opportunities, allowed_platforms=["linkedin", "x"], min_score=85, daily_limit=2
    )
    duplicate = amplifier.queue_auto_publish(
        opportunities, allowed_platforms=["linkedin", "x"], min_score=85, daily_limit=2
    )

    assert queued["queued"] == 2
    assert duplicate["queued"] == 0
    assert amplifier.publish_status()["counts"]["queued"] == 2

    claimed = amplifier.claim_due_posts(limit=2)
    assert len(claimed) == 2
    amplifier.mark_post_sent(int(claimed[0]["id"]))
    amplifier.mark_post_failed(
        int(claimed[1]["id"]), error="webhook unavailable", attempts=1,
        next_attempt_at=None, terminal=True,
    )
    status = amplifier.publish_status()
    assert status["counts"]["sent"] == 1
    assert status["counts"]["failed"] == 1


def test_amplification_worker_sends_queued_post_to_webhook(temp_db, monkeypatch):
    import time

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "Worker Guest", "episode_title": "Worker Episode"})
    service.content_amplification.queue_auto_publish(
        [{
            "episode_id": episode["id"], "score": 90,
            "drafts": {"linkedin": "Approved LinkedIn draft"},
            "tracked_links": {"linkedin": "https://example.com/worker?utm_source=linkedin"},
        }],
        allowed_platforms=["linkedin"], min_score=85, daily_limit=1,
    )
    calls = []

    class StubResponse:
        def raise_for_status(self):
            return None

    def fake_post(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return StubResponse()

    monkeypatch.setattr("guest_database_manager.web_interface.requests.post", fake_post)
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", "https://hooks.example/amplify")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "linkedin")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_DAILY_LIMIT", "1")

    service.start_amplification_publish_worker(interval_seconds=60)
    for _ in range(60):
        if calls:
            break
        time.sleep(0.05)
    service.stop_amplification_publish_worker()

    assert calls
    assert calls[0]["json"]["platform"] == "linkedin"
    assert calls[0]["json"]["text"] == "Approved LinkedIn draft"
    assert calls[0]["json"]["idempotency_key"].startswith(f"amplify:{episode['id']}:linkedin:")
    assert service.content_amplification.publish_status()["counts"]["sent"] == 1


def test_amplification_provider_reconciliation_marks_failed_and_published(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "Reconcile Guest", "episode_title": "Reconcile Episode"})
    amplifier = service.content_amplification
    amplifier.queue_auto_publish(
        [{
            "episode_id": episode["id"], "score": 90,
            "drafts": {"linkedin": "Draft", "x": "Draft"},
            "tracked_links": {"linkedin": "https://example.com/a", "x": "https://example.com/b"},
        }],
        allowed_platforms=["linkedin", "x"], min_score=85, daily_limit=2,
    )
    claimed = amplifier.claim_due_posts(limit=2)
    assert len(claimed) == 2
    amplifier.mark_post_sent(int(claimed[0]["id"]), provider="bundle.social", provider_status="SCHEDULED")
    amplifier.mark_post_sent(int(claimed[1]["id"]), provider="bundle.social", provider_status="SCHEDULED")

    amplifier.update_post_provider(int(claimed[0]["id"]), provider_status="ERROR", error="Not enough credits")
    amplifier.update_post_provider(
        int(claimed[1]["id"]), provider_status="POSTED",
        provider_post_id="post_123", provider_permalink="https://linkedin.com/feed/update/123",
    )

    status = amplifier.publish_status()
    failed = next(item for item in status["recent"] if item["id"] == claimed[0]["id"])
    posted = next(item for item in status["recent"] if item["id"] == claimed[1]["id"])
    assert failed["status"] == "failed"
    assert "credits" in failed["last_error"]
    assert posted["status"] == "sent"
    assert posted["provider_status"] == "POSTED"
    assert posted["provider_permalink"] == "https://linkedin.com/feed/update/123"


def test_manual_published_post_is_tracked_for_reconciliation(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "Manual Guest", "episode_title": "Manual Episode"})

    service.content_amplification.record_external_post(
        episode_id=episode["id"],
        platform="linkedin",
        text="Approved draft",
        idempotency_key="manual-amplify:test",
        provider="bundle.social",
        provider_status="SCHEDULED",
        provider_post_id="bundle-post-1",
    )

    pending = service.content_amplification.recent_posts_for_reconciliation()
    assert len(pending) == 1
    assert pending[0]["idempotency_key"] == "manual-amplify:test"
    assert pending[0]["provider_post_id"] == "bundle-post-1"

    service.content_amplification.update_post_provider(
        int(pending[0]["id"]),
        provider_status="POSTED",
        provider_post_id="bundle-post-1",
        provider_permalink="https://www.linkedin.com/feed/update/urn:li:share:1",
    )
    assert service.content_amplification.recent_posts_for_reconciliation() == []


def test_quote_cards_are_platform_sized_and_editorial(temp_db):
    from io import BytesIO

    from PIL import Image

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Confessions Series",
            "episode_title": "All The Love You Give",
            "category": "Personal Development",
            "published_description": "What does it mean to give love without losing yourself?",
        }
    )
    expected = {
        "instagram": (1080, 1350),
        "linkedin": (1200, 627),
        "facebook": (1200, 630),
        "threads": (1080, 1080),
        "bluesky": (1200, 675),
        "x": (1200, 675),
    }
    for platform, size in expected.items():
        png = service.content_amplification.quote_card_png(episode["id"], platform)
        image = Image.open(BytesIO(png))
        assert image.size == size
        assert len(png) > 40_000


def test_social_copy_is_platform_native_and_avoids_internal_metrics(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Confessions Series",
            "episode_title": "All The Love You Give",
            "category": "Personal Development",
            "published_description": "What does it mean to give love without losing yourself?",
        }
    )
    drafts = service.content_amplification._drafts(
        {"id": episode["id"]},
        {
            "summary": "Confessions Series joins us to explore all the love you give.",
            "social_caption": "New on Mirror Talk: All The Love You Give. Confessions Series joins us to explore all the love you give.",
            "quote_pull": "What does it mean to give love without losing yourself?",
        },
        title="All The Love You Give",
        guest_name="Confessions Series",
        category="Personal Development",
        activity=690,
        median_activity=100,
        links={platform: f"https://example.com/r/amplify?episode={episode['id']}&platform={platform}" for platform in
               ("linkedin", "instagram", "facebook", "threads", "bluesky", "x", "youtube", "guest")},
    )

    assert "link in bio" in drafts["instagram"].lower()
    assert "http" not in drafts["instagram"]
    assert "http" not in drafts["tiktok"]
    assert "link in bio" in drafts["tiktok"].lower()
    assert "joins us" not in drafts["instagram"].lower()
    assert "A Confessions Series episode of Mirror Talk" in drafts["instagram"]
    for platform in ("linkedin", "facebook", "threads", "bluesky", "x"):
        assert f"/l/{episode['id']}/{platform}" in drafts[platform]
    for value in drafts.values():
        assert "Measured lifetime reach" not in value
        assert "Category median" not in value
    assert len(drafts["x"]) <= 280
    assert len(drafts["bluesky"]) <= 300
