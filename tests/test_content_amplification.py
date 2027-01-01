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
    assert result["mode"] == "autonomous_policy_gated"
    assert result["guardrails"]["publishes_automatically"] is False
    assert result["guardrails"]["requires_human_approval"] is False
    assert result["guardrails"]["policy_gated"] is True
    assert result["guardrails"]["preflight_required"] is True


def test_amplification_opportunities_are_review_only(temp_db):
    service = GuestWebService(temp_db.db_path)
    result = service.list_amplification_opportunities(limit=3)

    assert result["guardrails"]["publishes_automatically"] is False
    assert result["guardrails"]["schedules_posts_automatically"] is False
    assert result["guardrails"]["contacts_guests_automatically"] is False
    assert result["guardrails"]["requires_human_approval"] is False
    assert result["guardrails"]["policy_gated"] is True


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

    assert queued["queued"] == 4
    assert duplicate["queued"] == 0
    status_after_queue = amplifier.publish_status()
    assert status_after_queue["counts"]["queued"] == 4
    assert status_after_queue["today"]["campaigns"] == 2
    assert status_after_queue["today"]["queued"] == 4

    claimed = amplifier.claim_due_posts(limit=4)
    assert len(claimed) == 4
    amplifier.mark_post_sent(int(claimed[0]["id"]))
    amplifier.mark_post_failed(
        int(claimed[1]["id"]), error="webhook unavailable", attempts=1,
        next_attempt_at=None, terminal=True,
    )
    status = amplifier.publish_status()
    assert status["counts"]["sent"] == 1
    assert status["counts"]["failed"] == 1
    assert status["counts"]["sending"] == 2
    assert status["today"]["sent"] == 1


def test_amplification_worker_sends_queued_post_to_webhook(temp_db, monkeypatch):
    import time

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "Worker Guest", "episode_title": "Worker Episode"})
    service.content_amplification.queue_auto_publish(
        [{
            "episode_id": episode["id"], "score": 90,
            "drafts": {"bluesky": "Approved Bluesky draft"},
            "tracked_links": {"bluesky": "https://example.com/worker?utm_source=bluesky"},
        }],
        allowed_platforms=["bluesky"], min_score=85, daily_limit=1,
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
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "bluesky")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_DAILY_LIMIT", "1")
    monkeypatch.setenv("MIRROR_TALK_BUNDLE_SOCIAL_ENABLED", "false")

    service.start_amplification_publish_worker(interval_seconds=60)
    for _ in range(60):
        if calls:
            break
        time.sleep(0.05)
    service.stop_amplification_publish_worker()

    assert calls
    assert calls[0]["json"]["platform"] == "bluesky"
    assert calls[0]["json"]["text"] == "Approved Bluesky draft"
    assert calls[0]["json"]["idempotency_key"].startswith(f"amplify:{episode['id']}:bluesky:")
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

    subscriber_drafts = service.content_amplification._drafts(
        {"id": episode["id"]},
        {
            "summary": "A conversation about giving love without losing yourself.",
            "social_caption": "A conversation about giving love without losing yourself.",
            "quote_pull": "What does it mean to give love without losing yourself?",
        },
        title="All The Love You Give",
        guest_name="Confessions Series",
        category="Personal Development",
        activity=690,
        median_activity=100,
        links={platform: f"https://example.com/r/amplify?episode={episode['id']}&platform={platform}" for platform in
               ("linkedin", "instagram", "facebook", "threads", "bluesky", "x", "youtube", "guest")},
        cta_arm="subscribe_alerts",
    )
    assert "subscribe" in subscriber_drafts["instagram"].lower()
    assert "episode alerts" in subscriber_drafts["instagram"].lower()
    assert "episode alerts" in subscriber_drafts["linkedin"].lower()
    assert f"/l/{episode['id']}/linkedin?cta_arm=subscribe_alerts" in subscriber_drafts["linkedin"]
    assert len(subscriber_drafts["x"]) <= 280
    assert len(subscriber_drafts["bluesky"]) <= 300


def test_social_drafts_and_graphics_strip_html_markup(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "<b>Quote Guest</b>",
            "episode_title": "<p>A Conversation <em>Worth Sharing</em></p>",
            "topic": "<p>Healing &amp; purpose</p>",
            "category": "<b>Healing</b>",
            "published_description": "<p>A <strong>tender</strong> talk &amp; honest reflection.</p>",
            "transcript_text": "<p>You are allowed to rest without earning it.</p>",
            "release_date": "2026-12-01",
            "release_status": "released",
            "production_status": "released",
        }
    )
    amplifier = service.content_amplification
    links = {
        platform: f"https://example.com/r/amplify?episode={episode['id']}&platform={platform}"
        for platform in ("linkedin", "instagram", "facebook", "threads", "bluesky", "x", "youtube", "guest")
    }
    drafts = amplifier._drafts(
        {"id": episode["id"], "published_description": "<p>A <strong>tender</strong> talk &amp; honest reflection.</p>"},
        {
            "summary": "<p>Quote Guest joins us to explore things that matter.</p>",
            "social_caption": "<p>New on Mirror Talk: A Conversation Worth Sharing. A grounded episode.</p>",
            "quote_pull": "<p>You are allowed to <em>rest</em> &amp; breathe.</p>",
        },
        title="<p>A Conversation <em>Worth Sharing</em></p>",
        guest_name="<b>Quote Guest</b>",
        category="<b>Healing</b>",
        activity=None,
        median_activity=0,
        links=links,
    )
    for platform, text in drafts.items():
        assert "<" not in text, platform
        assert "&lt;" not in text and "&amp;" not in text, platform
    assert "A tender talk & honest reflection" in drafts["linkedin"]
    assert "rest & breathe" in drafts["instagram"]
    assert "Healing" in drafts["instagram"]

    svg = amplifier.quote_card_svg(episode["id"])
    assert "<svg" in svg
    assert "Quote Guest" in svg
    assert "A Conversation Worth Sharing" in svg
    assert "&lt;p&gt;" not in svg and "&lt;strong&gt;" not in svg

    copy = amplifier._artwork_copy(amplifier.episode_record(episode["id"]))
    assert copy["category"] == "Healing"
    assert copy["guest"] == "Quote Guest"
    assert "<" not in copy["description"]
    assert "&" in copy["description"]
    for slide in amplifier.carousel_manifest(episode["id"], "instagram")["slides"]:
        assert "<" not in slide["alt_text"]


def test_carousel_slides_render_for_every_platform(temp_db):
    from io import BytesIO

    from PIL import Image

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Maya Thompson",
            "episode_title": "Healing After Burnout",
            "topic": "Healing after burnout",
            "category": "Healing",
            "published_description": "A tender conversation about rebuilding energy and purpose.",
            "release_date": "2026-12-10",
            "release_status": "released",
            "production_status": "released",
        }
    )
    amplifier = service.content_amplification
    manifest = amplifier.carousel_manifest(episode["id"], "instagram")
    assert manifest["slide_count"] == 5
    assert [slide["kind"] for slide in manifest["slides"]] == ["cover", "point", "point", "point", "cta"]
    assert [slide["label"] for slide in manifest["slides"]] == ["Cover", "Key idea 1", "Key idea 2", "Key idea 3", "Like, save & subscribe"]
    assert manifest["slides"][0]["image_path"] == f"/api/amplification/{episode['id']}/carousel/0.png?platform=instagram"
    assert manifest["slides"][-1]["kind"] == "cta"
    assert "Like, save, share and subscribe" in manifest["slides"][-1]["alt_text"]

    instagram = amplifier.carousel_pngs(episode["id"], "instagram")
    assert len(instagram) == 5
    for index, slide in enumerate(instagram):
        image = Image.open(BytesIO(slide["png"]))
        assert image.size == (1080, 1350)
        assert len(slide["png"]) > 30_000
        assert slide["index"] == index
        assert slide["total"] == 5
    x_slides = amplifier.publish_slides(episode["id"], "x")
    assert len(x_slides) == 1
    assert [slide["kind"] for slide in x_slides] == ["cover"]
    assert x_slides[0]["total"] == 1
    assert Image.open(BytesIO(x_slides[0]["png"])).size == (1200, 675)
    linkedin_media = amplifier.publish_slides(episode["id"], "linkedin")
    assert len(linkedin_media) == 1
    assert linkedin_media[0]["total"] == 1
    assert Image.open(BytesIO(linkedin_media[0]["png"])).size == (1200, 627)
    instagram_media = amplifier.publish_slides(episode["id"], "instagram")
    assert len(instagram_media) == 5
    for platform in ("linkedin", "facebook", "threads", "bluesky"):
        slides = amplifier.carousel_pngs(episode["id"], platform)
        assert len(slides) == amplifier.carousel_manifest(episode["id"], platform)["slide_count"]
        assert len(slides[0]["png"]) > 30_000


def test_amplification_worker_posts_carousel_to_bundle_social(temp_db, monkeypatch):
    import time

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "Carousel Guest", "episode_title": "Carousel Episode"})
    service.content_amplification.queue_auto_publish(
        [{
            "episode_id": episode["id"], "score": 90,
            "drafts": {"instagram": "<p>Clean <strong>caption</strong></p><p>Second line</p>"},
            "tracked_links": {"instagram": "https://example.com/carousel?utm_source=instagram"},
        }],
        allowed_platforms=["instagram"], min_score=85, daily_limit=1,
    )
    calls = []

    def fake_create_post(self, platform, text, **kwargs):
        calls.append({"platform": platform, "text": text, **kwargs})
        return {"status": "scheduled", "post": {"id": "bundle-post-1", "status": "SCHEDULED"}}

    def fake_get_post(self, reference_key):
        return {"id": "bundle-post-1", "status": "POSTED"}

    monkeypatch.setattr("guest_database_manager.bundle_social.BundleSocialClient.create_post", fake_create_post)
    monkeypatch.setattr("guest_database_manager.bundle_social.BundleSocialClient.get_post", fake_get_post)
    monkeypatch.setenv("BUNDLE_SOCIAL_API_KEY", "bundle-key")
    monkeypatch.setenv("BUNDLE_SOCIAL_TEAM_ID", "team-1")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "instagram")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_DAILY_LIMIT", "1")

    service.start_amplification_publish_worker(interval_seconds=60)
    for _ in range(100):
        if calls and service.content_amplification.publish_status()["counts"].get("sent"):
            break
        time.sleep(0.05)
    service.stop_amplification_publish_worker()

    assert calls, "worker did not publish through Bundle.social"
    sent = calls[0]
    assert sent["platform"] == "instagram"
    assert sent["text"] == "Clean caption\n\nSecond line"
    assert len(sent["images"]) == 5
    assert all(isinstance(item, (bytes, bytearray)) and len(item) > 30_000 for item in sent["images"])
    assert service.content_amplification.publish_status()["counts"]["sent"] == 1


def test_daily_pack_completes_started_episode_and_supports_cooldown(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "Pack Guest", "episode_title": "Pack Episode"})
    other = service.create_episode({"guest_name": "Old Guest", "episode_title": "Old Episode"})
    amplifier = service.content_amplification
    drafts = {p: f"Draft for {p}" for p in ("linkedin", "instagram", "facebook", "threads", "bluesky")}
    links = {p: f"https://example.com/{p}" for p in drafts}

    # Simulate an earlier run today that only reached LinkedIn (legacy partial pack).
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, tracked_link, idempotency_key, status)
               VALUES (?, 'linkedin', ?, 'Old draft', '', ?, 'sent')""",
            (episode["id"], f"amplify_episode_{episode['id']}", f"amplify:{episode['id']}:linkedin:amplify_episode_{episode['id']}"),
        )
        # An older, fully covered episode gets a fresh cycle after cooldown.
        for platform in drafts:
            conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, tracked_link, idempotency_key, status, created_at)
                   VALUES (?, ?, ?, 'Old cycle', '', ?, 'sent', datetime('now', '-45 days'))""",
                (other["id"], platform, f"amplify_episode_{other['id']}", f"amplify:{other['id']}:{platform}:amplify_episode_{other['id']}"),
            )
        conn.commit()

    opportunities = [
        {"episode_id": episode["id"], "score": 92, "drafts": drafts, "tracked_links": links},
        {"episode_id": other["id"], "score": 88, "drafts": drafts, "tracked_links": links},
    ]
    result = amplifier.queue_auto_publish(
        opportunities, allowed_platforms=list(drafts), min_score=85, daily_limit=1,
        pack_mode=True, cooldown_days=30,
    )

    # The started-today episode is completed across all remaining platforms
    # without spending the single daily pack slot; the older episode waits.
    assert result["queued"] == 4
    with temp_db._connect() as conn:
        rows = conn.execute(
            "SELECT platform FROM amplification_posts WHERE episode_id=? AND status='queued' ORDER BY platform",
            (episode["id"],),
        ).fetchall()
    assert [row[0] for row in rows] == ["bluesky", "facebook", "instagram", "threads"]

    # A day with no started pack picks up the cooled-down episode with cycle keys.
    with temp_db._connect() as conn:
        conn.execute("UPDATE amplification_posts SET created_at = datetime('now', '-1 day') WHERE episode_id = ?", (episode["id"],))
        conn.commit()
    next_day = amplifier.queue_auto_publish(
        opportunities[1:], allowed_platforms=list(drafts), min_score=85, daily_limit=1,
        pack_mode=True, cooldown_days=30,
    )
    assert next_day["queued"] == 5
    with temp_db._connect() as conn:
        cycle_keys = conn.execute(
            "SELECT idempotency_key FROM amplification_posts WHERE episode_id=? AND idempotency_key LIKE '%:cycle:%'",
            (other["id"],),
        ).fetchall()
    assert len(cycle_keys) == 5


def test_carousel_copy_is_distinct_per_slide_and_ends_with_like_save_subscribe_cta(temp_db):
    from io import BytesIO

    from PIL import Image

    service = GuestWebService(temp_db.db_path)
    description = (
        "<p>Garth Delikan, known as <em>The Lifestyle Guy</em>, once built businesses employing 71 people "
        "and generating £7.1 million in annual turnover. But professional betrayal, business upheaval, "
        "divorce, anxiety and depression eventually left him questioning the identity and success he had "
        "worked so hard to build.</p><p><br></p><p>In this conversation, Garth reflects on the family support "
        "that helped him through a devastating season and the small morning routine that gave him a place to "
        "begin again. He shares how fitness, coaching, NLP, faith and curiosity helped him find a new "
        "direction—and why material success can enhance happiness but cannot create inner contentment or "
        "replace purpose.</p><p><br></p><p><strong>In this episode:</strong></p>"
        "<ul><li>How early ambition shaped Garth’s identity</li></ul><p>Connect with Garth at example.com</p>"
    )
    episode = service.create_episode(
        {
            "guest_name": "Garth Delikan",
            "episode_title": "Soulful Conversation with Garth Delikan",
            "category": "",
            "release_date": "2026-12-15",
            "release_status": "released",
            "production_status": "released",
        }
    )
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE episodes SET published_title = ?, published_description = ? WHERE id = ?",
            (
                "When Success No Longer Feels Like You: Rebuilding Confidence After Betrayal (with Garth Delikan)",
                description,
                episode["id"],
            ),
        )
        conn.commit()
    amplifier = service.content_amplification
    copy = amplifier._artwork_copy(amplifier.episode_record(episode["id"]))
    assert copy["title"] == "When Success No Longer Feels Like You: Rebuilding Confidence After Betrayal"
    assert copy["cover_hook"] == "When Success No Longer Feels Like You"
    assert copy["cover_subtitle"] == "Rebuilding Confidence After Betrayal"
    assert copy["guest"] == "Garth Delikan"
    points = list(copy["key_points"])
    assert len(points) == 3
    assert len({point.casefold() for point in points}) == 3
    assert all(point.endswith(".") for point in points)
    assert all("joins us" not in point.casefold() for point in points)
    assert all("(with" not in point.casefold() for point in points)
    assert all("example.com" not in point for point in points)
    assert all("Connect with" not in point for point in points)
    assert "measured success by who you are becoming" in copy["reflection_question"]
    assert copy["quote"].casefold() not in copy["story_text"].casefold()

    slides = amplifier.carousel_pngs(episode["id"], "instagram")
    assert slides[-1]["kind"] == "cta"
    assert slides[-1]["label"] == "Like, save & subscribe"
    assert Image.open(BytesIO(slides[-1]["png"])).size == (1080, 1350)
    assert len(slides[-1]["png"]) > 30_000
    alts = amplifier.carousel_manifest(episode["id"], "instagram")["slides"]
    assert points[0] in alts[1]["alt_text"]
    assert "Like, save, share and subscribe" in alts[-1]["alt_text"]


def test_cta_slide_draws_the_brand_logo_only_once(temp_db, monkeypatch):
    import guest_database_manager.social_artwork as artwork

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Logo Check Guest",
            "episode_title": "Logo Check Episode",
            "category": "Healing",
            "published_description": "A calm conversation about rest, boundaries and beginning again.",
            "release_date": "2026-12-10",
            "release_status": "released",
            "production_status": "released",
        }
    )
    amplifier = service.content_amplification
    copy = amplifier._artwork_copy(amplifier.episode_record(episode["id"]))
    calls = []
    original = artwork._draw_logo

    def spy(canvas, poster, x, y, size):
        calls.append((x, y, size))
        return original(canvas, poster, x, y, size)

    monkeypatch.setattr(artwork, "_draw_logo", spy)
    artwork._cached_png.cache_clear()
    png = artwork._render_png(copy, "instagram", "cta", 4, 5)
    artwork._cached_png.cache_clear()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(calls) == 1


def test_episode_artwork_drives_cover_and_ambient_slides(temp_db, monkeypatch):
    from io import BytesIO

    from PIL import Image, ImageDraw

    import guest_database_manager.social_artwork as artwork

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Artwork Guest",
            "episode_title": "An Episode With Real Artwork",
            "category": "Personal Development",
            "published_description": "A grounded conversation about rebuilding confidence after a difficult season.",
            "release_date": "2026-12-10",
            "release_status": "released",
            "production_status": "released",
        }
    )
    art_url = "https://d111111abcdef8.cloudfront.net/episode-art.jpg"
    with temp_db._connect() as conn:
        conn.execute("UPDATE episodes SET rss_artwork_url = ? WHERE id = ?", (art_url, episode["id"]))
        conn.commit()
    fake = Image.new("RGB", (1200, 1200), (30, 42, 70))
    draw = ImageDraw.Draw(fake)
    draw.ellipse((420, 160, 1020, 760), fill=(225, 165, 130))
    draw.rectangle((0, 760, 1200, 1200), fill=(18, 25, 44))
    monkeypatch.setattr(artwork, "_load_artwork", lambda url: fake if url == art_url else None)
    artwork._cached_png.cache_clear()
    amplifier = service.content_amplification
    copy = amplifier._artwork_copy(amplifier.episode_record(episode["id"]))
    assert copy["artwork_url"] == art_url
    slides = amplifier.carousel_pngs(episode["id"], "instagram")
    artwork._cached_png.cache_clear()
    assert len(slides) == 5
    for slide in slides:
        assert Image.open(BytesIO(slide["png"])).size == (1080, 1350)
        assert len(slide["png"]) > 30_000
    assert artwork.select_theme("", "betrayal confidence success identity") == "mountain_dawn"
    assert artwork.select_theme("Health", "circadian sleep energy") == "botanical_gold"


def test_amplification_worker_releases_held_linkedin_post_and_uses_buffer(temp_db, monkeypatch):
    import time
    from guest_database_manager.db_connection import connect_database
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "linkedin")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_DAILY_LIMIT", "1")
    monkeypatch.setenv("MIRROR_TALK_BUNDLE_SOCIAL_ENABLED", "false")
    monkeypatch.delenv("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", raising=False)
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Buffer LinkedIn Guest",
        "episode_title": "Buffer LinkedIn Episode",
        "release_status": "released",
        "production_status": "released",
    })
    service.content_amplification.queue_auto_publish(
        [{
            "episode_id": episode["id"], "score": 95,
            "drafts": {"linkedin": "A grounded LinkedIn Company Page draft."},
            "tracked_links": {"linkedin": "https://example.com/li?utm_source=linkedin"},
        }],
        allowed_platforms=["linkedin"], min_score=85, daily_limit=1,
    )
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """UPDATE amplification_posts
               SET provider_status='HELD',
                   last_error='Holding LinkedIn post until LinkedIn is connected in Social Studio.'
               WHERE episode_id=? AND platform='linkedin'""",
            (episode["id"],),
        )
        conn.commit()
    calls = []

    class FakeBuffer:
        platforms = ["tiktok", "x", "linkedin"]

        def channel_platforms(self):
            return {"linkedin": {"id": "chan-li", "name": "Mirror Talk Podcast", "type": "page"}}

        def create_post(self, platform, text, **kwargs):
            calls.append({"platform": platform, "text": text, **kwargs})
            return {
                "provider": "buffer",
                "provider_post_id": "buffer-li-worker-1",
                "provider_permalink": "",
                "provider_status": "SCHEDULED",
                "due_at": "2026-12-26T14:28:00.000Z",
            }

        def get_post(self, post_id):
            return {"id": post_id, "status": "SENT", "error": ""}

    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBuffer())
    service.start_amplification_publish_worker(interval_seconds=60)
    try:
        for _ in range(100):
            if calls and service.content_amplification.publish_status()["counts"].get("sent"):
                break
            time.sleep(0.05)
    finally:
        service.stop_amplification_publish_worker()
    assert calls, "worker did not publish LinkedIn through Buffer"
    assert calls[0]["platform"] == "linkedin"
    assert len(calls[0]["images"]) == 1
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        row = conn.execute(
            """SELECT status, provider, provider_status, provider_post_id, last_error
               FROM amplification_posts WHERE episode_id=? AND platform='linkedin'""",
            (episode["id"],),
        ).fetchone()
    assert row["status"] == "sent"
    assert row["provider"] == "buffer"
    assert row["provider_status"] in {"SCHEDULED", "POSTED"}
    assert row["provider_post_id"] == "buffer-li-worker-1"
    assert row["last_error"] == ""


def test_release_holds_reschedules_missed_amplification_posts_to_next_editorial_slot(temp_db):
    from datetime import datetime, timezone

    from guest_database_manager.content_amplification import EDITORIAL_UTC_SLOT_HOURS
    from guest_database_manager.db_connection import connect_database

    service = GuestWebService(temp_db.db_path)
    episodes = [
        service.create_episode({
            "guest_name": f"Held Guest {index}",
            "guest_email": f"held{index}@example.com",
            "episode_title": f"Held Episode {index}",
            "release_status": "released",
            "production_status": "released",
        })
        for index in (1, 2)
    ]
    service.content_amplification.queue_auto_publish(
        [
            {
                "episode_id": episode["id"],
                "score": 95,
                "drafts": {"x": f"Measured X draft for episode {index}"},
                "tracked_links": {"x": f"https://example.com/held-{index}?utm_source=x"},
            }
            for index, episode in enumerate(episodes, start=1)
        ],
        allowed_platforms=["x"], min_score=85, daily_limit=2,
    )
    now = datetime.now(timezone.utc).replace(microsecond=0)
    future = (now + timedelta(days=3)).replace(hour=15, minute=0, second=0)
    with connect_database(temp_db.db_path) as conn:
        expired_id = int(conn.execute(
            "SELECT id FROM amplification_posts WHERE episode_id=? AND platform='x'",
            (episodes[0]["id"],),
        ).fetchone()[0])
        future_id = int(conn.execute(
            "SELECT id FROM amplification_posts WHERE episode_id=? AND platform='x'",
            (episodes[1]["id"],),
        ).fetchone()[0])
        conn.execute(
            """UPDATE amplification_posts
               SET scheduled_for=?, provider_status='HELD',
                   last_error='Holding X post until the X channel is connected in Buffer.'
               WHERE id=?""",
            ((now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"), expired_id),
        )
        conn.execute(
            """UPDATE amplification_posts
               SET scheduled_for=?, provider_status='HELD',
                   last_error='Holding X post until the X channel is connected in Buffer.'
               WHERE id=?""",
            (future.strftime("%Y-%m-%d %H:%M:%S"), future_id),
        )
        conn.commit()
    assert service.content_amplification.release_holds("x") == 2
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        expired = conn.execute(
            "SELECT scheduled_for, provider_status, last_error, next_attempt_at "
            "FROM amplification_posts WHERE id=?",
            (expired_id,),
        ).fetchone()
        future_row = conn.execute(
            "SELECT scheduled_for, provider_status, last_error, next_attempt_at "
            "FROM amplification_posts WHERE id=?",
            (future_id,),
        ).fetchone()
    rescheduled = datetime.fromisoformat(expired["scheduled_for"]).replace(tzinfo=timezone.utc)
    assert rescheduled > now + timedelta(minutes=10)
    assert rescheduled.hour in EDITORIAL_UTC_SLOT_HOURS
    assert rescheduled != future
    assert expired["provider_status"] == "" and expired["last_error"] == ""
    assert expired["next_attempt_at"] is None
    assert future_row["scheduled_for"] == future.strftime("%Y-%m-%d %H:%M:%S")
    assert future_row["provider_status"] == "" and future_row["last_error"] == ""
    assert future_row["next_attempt_at"] is None


def test_claim_due_posts_reschedules_missed_amplification_posts_without_burst(temp_db):
    from datetime import datetime, timezone

    from guest_database_manager.db_connection import connect_database

    service = GuestWebService(temp_db.db_path)
    amplifier = service.content_amplification
    episodes = [
        service.create_episode({
            "guest_name": f"Missed Amp {index}",
            "guest_email": f"missedamp{index}@example.com",
            "episode_title": f"Missed Amp Episode {index}",
            "release_status": "released",
            "production_status": "released",
        })
        for index in range(1, 4)
    ]
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with connect_database(temp_db.db_path) as conn:
        for index, platform in enumerate(("x", "x", "x", "threads", "threads")):
            conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, idempotency_key, status,
                    scheduled_for)
                   VALUES (?, ?, ?, ?, ?, 'queued', ?)""",
                (
                    episodes[index % len(episodes)]["id"], platform,
                    f"missed-amp-{index}", f"Missed amp post {platform} {index}",
                    f"missed-amp-{platform}-{index}",
                    (now - timedelta(hours=2 + index)).strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
        conn.commit()
    assert amplifier.claim_due_posts(limit=10) == []
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = [dict(row) for row in conn.execute(
            """SELECT platform, status, scheduled_for, provider_status, last_error
               FROM amplification_posts WHERE idempotency_key LIKE 'missed-amp-%' ORDER BY id"""
        ).fetchall()]
    assert len(rows) == 5
    per_platform_days = {}
    for row in rows:
        assert row["status"] == "queued"
        assert row["provider_status"] == "" and row["last_error"] == ""
        moment = datetime.fromisoformat(row["scheduled_for"]).replace(tzinfo=timezone.utc)
        assert moment > now + timedelta(minutes=10)
        per_platform_days.setdefault(row["platform"], set()).add(moment.date().isoformat())
    assert len(per_platform_days["x"]) == 3
    assert len(per_platform_days["threads"]) == 2
