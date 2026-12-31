import time
from datetime import datetime, timedelta, timezone

from guest_database_manager.content_amplification import (
    CONTENT_FORMATS,
    PLATFORM_CONTENT_FORMATS,
    ContentAmplification,
)
from guest_database_manager.episode_planner import build_episode_copy_assist
from guest_database_manager.media_packs import caption_limit


def _episode(service, **overrides):
    payload = {
        "guest_name": "Nadia Reed",
        "episode_title": "Rebuilding Trust After Burnout",
        "published_description": (
            "Nadia Reed explains how burnout quietly eroded her confidence and how small daily "
            "rituals helped her rebuild trust in her own pace. In this conversation she shares "
            "what changed when she stopped measuring her worth by output."
        ),
        "category": "Healing",
        "release_status": "released",
        "production_status": "released",
        "release_date": "2026-12-20",
    }
    payload.update(overrides)
    return service.create_episode(payload)


def _opportunity(service, episode_id, *, formats=("text_starter", "text_cta")):
    amplifier = service.content_amplification
    record = amplifier._enrich_record(amplifier.episode_record(episode_id) or {})
    title = "Rebuilding Trust After Burnout"
    guest = str(record.get("guest_name") or "Nadia Reed")
    category = str(record.get("category") or "Healing")
    copy_assist = build_episode_copy_assist({
        **record,
        "guest_name": guest,
        "episode_title": title,
        "category": category,
        "transcript_text": "",
    })
    platforms = list(PLATFORM_CONTENT_FORMATS)
    links = {
        platform: f"https://go.mirrortalkpodcast.com/l/{episode_id}/{platform}?utm_source={platform}"
        for platform in [*platforms, "guest"]
    }
    drafts = {
        platform: f"Mirror Talk draft for {platform} with the full conversation and one clear listen link."
        for platform in platforms
    }
    format_variants = {}
    for arm in ("listen_only", "subscribe_alerts"):
        built = amplifier._format_drafts(
            record,
            copy_assist,
            title=title,
            guest_name=guest,
            category=category,
            links=links,
            cta_arm=arm,
        )
        format_variants[arm] = {
            "text_starter": built["text_starter"] if "text_starter" in formats else {},
            "text_cta": built["text_cta"] if "text_cta" in formats else {},
        }
    return {
        "episode_id": episode_id,
        "score": 95,
        "drafts": drafts,
        "cta_variants": {arm: dict(drafts) for arm in ("listen_only", "subscribe_alerts")},
        "format_variants": format_variants,
        "tracked_links": links,
    }


def _fixed_now():
    return datetime.now(timezone.utc).replace(hour=8, minute=0, second=0, microsecond=0)


def test_format_drafts_generate_link_free_and_cta_starters_within_platform_limits(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    amplifier = service.content_amplification
    record = amplifier._enrich_record(amplifier.episode_record(episode["id"]) or {})
    copy_assist = build_episode_copy_assist({**record, "transcript_text": ""})
    links = {
        platform: f"https://go.mirrortalkpodcast.com/l/{episode['id']}/{platform}"
        for platform in (
            "x", "threads", "bluesky", "linkedin", "facebook",
            "mastodon", "telegram", "discord",
        )
    }
    drafts = amplifier._format_drafts(
        record, copy_assist, title="Rebuilding Trust After Burnout",
        guest_name="Nadia Reed", category="Healing", links=links,
    )
    for platform in links:
        starter = drafts["text_starter"][platform]
        cta = drafts["text_cta"][platform]
        assert starter and "http" not in starter
        assert cta and cta.count("http") == 1
        assert len(starter) <= caption_limit(platform)
        assert len(cta) <= caption_limit(platform)
        assert links[platform] in cta
        assert len(starter.split()) >= 6


def test_editorial_queue_creates_small_diverse_mix_and_respects_daily_and_weekly_caps(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    amplifier = service.content_amplification
    fixed = _fixed_now()
    monkeypatch.setattr(amplifier, "_editorial_now", lambda: fixed)
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_MAX_DAILY_POSTS", "6")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_MAX_PER_PLATFORM_PER_DAY", "1")
    opportunity = _opportunity(service, episode["id"])
    allowed = list(PLATFORM_CONTENT_FORMATS)
    result = amplifier.queue_auto_publish(
        [opportunity], allowed_platforms=allowed, min_score=85, daily_limit=1,
    )
    assert result["queued"] == 6
    with temp_db._connect() as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = [dict(row) for row in conn.execute(
            "SELECT platform, format, text, tracked_link, scheduled_for FROM amplification_posts "
            "WHERE episode_id = ? ORDER BY scheduled_for, id", (episode["id"],),
        ).fetchall()]
    assert len(rows) == 6
    assert len({row["platform"] for row in rows}) == 6
    formats = {row["format"] for row in rows}
    assert {"carousel", "text_starter", "text_cta", "short_clip", "single_image"} <= formats
    assert len(formats) == 6
    assert formats <= set(CONTENT_FORMATS) | {"gallery", "article", "single_image"}
    schedules = [str(row["scheduled_for"]) for row in rows]
    assert len(set(schedules)) == 6
    assert all(item.startswith(fixed.date().isoformat()) for item in schedules)
    starter_rows = [row for row in rows if row["format"] == "text_starter"]
    cta_rows = [row for row in rows if row["format"] == "text_cta"]
    assert len(starter_rows) == 1 and starter_rows[0]["tracked_link"] == ""
    assert "http" not in starter_rows[0]["text"]
    assert len(cta_rows) == 1 and cta_rows[0]["tracked_link"].startswith("https://")
    assert cta_rows[0]["text"].count("http") == 1

    # Re-running the same cycle is idempotent and can never double-post today.
    again = amplifier.queue_auto_publish(
        [opportunity], allowed_platforms=allowed, min_score=85, daily_limit=1,
    )
    assert again["queued"] == 0

    # A platform's weekly cap blocks further editorial posts even on a new day.
    other = _episode(service, guest_name="Second Guest", episode_title="Second Conversation")
    wordpress_opportunity = _opportunity(service, other["id"], formats=())
    wordpress_opportunity["drafts"] = {"wordpress": "WordPress gallery caption with listen link."}
    wordpress_opportunity["cta_variants"] = {
        "listen_only": {"wordpress": "WordPress gallery caption with listen link."},
        "subscribe_alerts": {"wordpress": "WordPress gallery caption with listen link."},
    }
    wordpress_opportunity["tracked_links"] = {
        "wordpress": f"https://go.mirrortalkpodcast.com/l/{other['id']}/wordpress",
    }
    with temp_db._connect() as conn:
        for offset in (1, 2):
            conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, tracked_link, idempotency_key,
                    status, scheduled_for, created_at)
                   VALUES (?, 'wordpress', ?, 'Existing WordPress post', '', ?, 'sent', ?, ?)""",
                (
                    episode["id"], f"amplify_episode_{episode['id']}",
                    f"seed-wp-{offset}",
                    (fixed - timedelta(days=offset)).strftime("%Y-%m-%d 12:00:00"),
                    (fixed - timedelta(days=offset)).strftime("%Y-%m-%d 12:00:00"),
                ),
            )
        conn.commit()
    monkeypatch.setattr(amplifier, "_editorial_now", lambda: fixed + timedelta(days=1))
    capped = amplifier.queue_auto_publish(
        [wordpress_opportunity], allowed_platforms=["wordpress"], min_score=85, daily_limit=1,
    )
    assert capped["queued"] == 0


def test_format_platform_performance_weights_measured_engagement(temp_db):
    from guest_database_manager.db_connection import connect_database
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    with connect_database(temp_db.db_path) as conn:
        samples = [
            ("instagram", "carousel"), ("instagram", "carousel"), ("instagram", "carousel"),
            ("facebook", "carousel"), ("facebook", "carousel"), ("facebook", "carousel"),
            ("instagram", "single_image"), ("instagram", "single_image"), ("instagram", "single_image"),
        ]
        for index, (platform, content_format) in enumerate(samples):
            cursor = conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, idempotency_key, status,
                    sent_at, format)
                   VALUES (?, ?, ?, 'Measured post', ?, 'sent', datetime('now', '-2 days'), ?)""",
                (
                    episode["id"], platform, f"perf-{platform}", f"perf-{platform}-{index}",
                    content_format,
                ),
            )
            post_id = int(cursor.lastrowid)
            high = platform == "instagram" and content_format == "carousel"
            conn.execute(
                """INSERT INTO social_post_engagement
                   (amplification_post_id, episode_id, platform, captured_date,
                    impressions, views, likes, comments, shares, saves, source, error_code)
                   VALUES (?, ?, ?, date('now'), ?, ?, ?, 0, 0, 0, 'test', '')""",
                (
                    post_id, episode["id"], platform,
                    1000, 1000, 80 if high else 0,
                ),
            )
        conn.commit()
    performance = service.content_amplification.format_platform_performance()
    assert performance["samples"]["formats"]["carousel"] == 6
    assert performance["samples"]["formats"]["single_image"] == 3
    assert performance["platform_weights"]["instagram"] > 1.0
    assert performance["platform_weights"]["facebook"] < 1.0
    assert performance["global_format_weights"]["carousel"] > 1.0
    assert performance["global_format_weights"]["single_image"] < 1.0
    assert performance["platform_format_weights"]["instagram"]["carousel"] > 1.0
    assert performance["platform_format_weights"]["instagram"]["single_image"] < 1.0
    assert performance["platform_format_weights"]["facebook"]["carousel"] == 1.0


def test_editorial_selection_uses_performance_weight_between_eligible_platforms(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    amplifier = service.content_amplification
    fixed = _fixed_now()
    monkeypatch.setattr(amplifier, "_editorial_now", lambda: fixed)
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_MAX_DAILY_POSTS", "1")
    monkeypatch.setattr(amplifier, "format_platform_performance", lambda conn=None: {
        "platform_weights": {"instagram": 0.8, "facebook": 1.25},
        "global_format_weights": {"carousel": 1.0},
        "platform_format_weights": {"instagram": {"carousel": 0.9}, "facebook": {"carousel": 1.2}},
        "samples": {},
        "measured_posts": 6,
    })
    # Empty text starter variants force the only eligible category to be the
    # carousel, so the two eligible platforms are compared directly.
    opportunity = _opportunity(service, episode["id"], formats=())
    result = amplifier.queue_auto_publish(
        [opportunity], allowed_platforms=["instagram", "facebook"], min_score=85, daily_limit=1,
    )
    assert result["queued"] == 1
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT platform, format FROM amplification_posts WHERE episode_id=?",
            (episode["id"],),
        ).fetchone()
    assert row[0] == "facebook"
    assert row[1] == "carousel"


def test_editorial_daily_cap_counts_retries_sent_today_even_if_created_earlier(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    old = _episode(service, guest_name="Old Guest", episode_title="Old Conversation")
    amplifier = service.content_amplification
    fixed = _fixed_now()
    monkeypatch.setattr(amplifier, "_editorial_now", lambda: fixed)
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_MAX_DAILY_POSTS", "1")
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, tracked_link, idempotency_key,
                status, created_at, sent_at)
               VALUES (?, 'instagram', ?, 'Recovered missed post', '', 'retry-sent-today', 'sent', ?, ?)""",
            (
                old["id"], f"amplify_episode_{old['id']}",
                (fixed - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"),
                fixed.strftime("%Y-%m-%d 06:00:00"),
            ),
        )
        conn.commit()
    result = amplifier.queue_auto_publish(
        [_opportunity(service, episode["id"])],
        allowed_platforms=list(PLATFORM_CONTENT_FORMATS), min_score=85, daily_limit=1,
    )
    assert result["queued"] == 0


def test_direct_text_publish_skips_artwork_and_uses_threads_text_endpoint(temp_db, monkeypatch):
    from guest_database_manager.social_providers import ThreadsPublisher
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    monkeypatch.setattr(service, "_connected_first_party_accounts", lambda platform: [])
    calls = []

    def fake_publish_text(self, *, text):
        calls.append(text)
        return {"provider": "threads", "provider_post_id": "threads-text-1", "provider_permalink": "https://threads.net/p/1"}

    monkeypatch.setattr(ThreadsPublisher, "publish_text", fake_publish_text)
    monkeypatch.setattr(
        service.content_amplification, "publish_slides",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("slides should not render")),
    )
    result = service._direct_social_publish(
        episode["id"], "threads", "What helps you rebuild trust in your own pace?",
        {"access_token": "token", "user_id": "123"}, actor="tester", content_format="text_starter",
    )
    assert result["provider"] == "threads"
    assert calls == ["What helps you rebuild trust in your own pace?"]


def test_facebook_and_linkedin_text_publishers_use_page_and_company_endpoints(monkeypatch):
    from guest_database_manager import social_providers
    from guest_database_manager.social_providers import FacebookPublisher, LinkedInPublisher

    class Response:
        ok = True
        status_code = 200
        headers = {"x-restli-id": "urn:li:share:123"}

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if "facebook.com" in url:
            return Response({"id": "page-post-1"})
        return Response({"id": "urn:li:share:123"})

    monkeypatch.setattr(social_providers.requests, "post", fake_post)
    facebook = FacebookPublisher({"page_id": "page-1", "page_token": "token"})
    linkedin = LinkedInPublisher({"access_token": "token", "author_urn": "urn:li:organization:777"})
    assert facebook.publish_text(text="Plain conversation starter?")["provider_post_id"] == "page-post-1"
    assert linkedin.publish_text(text="Plain conversation starter?")["provider_post_id"] == "urn:li:share:123"
    assert calls[0][0].endswith("/page-1/feed")
    assert calls[0][1]["data"]["message"] == "Plain conversation starter?"
    assert calls[1][0].endswith("/rest/posts")
    assert "content" not in calls[1][1]["json"]
    assert calls[1][1]["json"]["commentary"] == "Plain conversation starter?"


def test_editorial_opportunities_expose_format_variants_and_worker_publishes_text_via_buffer(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    amplifier = service.content_amplification
    monkeypatch.setattr(amplifier, "insights", type("Insights", (), {
        "dashboard": lambda self: {"episode_performance": [{
            "episode_id": episode["id"],
            "release_date": (datetime.now(timezone.utc) - timedelta(days=2)).date().isoformat(),
            "measurement_status": "measured",
            "activity": 10,
            "category": "Healing",
            "title": "Rebuilding Trust After Burnout",
            "providers": ["youtube"],
        }]},
    })())
    generated = amplifier.opportunities(limit=5, public_base_url="https://go.mirrortalkpodcast.com")
    assert generated["opportunities"]
    assert generated["opportunities"][0]["format_variants"]["listen_only"]["text_starter"]

    # A text-only starter bypasses artwork generation and publishes through Buffer.
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "x")
    monkeypatch.setenv("MIRROR_TALK_BUNDLE_SOCIAL_ENABLED", "false")
    monkeypatch.delenv("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", raising=False)
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, tracked_link, idempotency_key, format, status)
               VALUES (?, 'x', ?, 'What helps you rebuild trust in your own pace?', '', 'editorial-text-x', 'text_starter', 'queued')""",
            (episode["id"], f"amplify_episode_{episode['id']}"),
        )
        conn.commit()
    calls = []

    class FakeBuffer:
        platforms = ["x", "linkedin", "tiktok"]

        def channel_platforms(self):
            return {"x": {"id": "chan-x", "name": "mirrortalkTO", "type": "profile"}}

        def create_post(self, platform, text, **kwargs):
            calls.append({"platform": platform, "text": text, **kwargs})
            return {"provider": "buffer", "provider_post_id": "buf-text-1", "provider_status": "SCHEDULED"}

        def get_post(self, post_id):
            return {"id": post_id, "status": "SENT", "error": ""}

    def fail_slides(*_args, **_kwargs):
        raise AssertionError("text-only editorial posts must not render slides")

    monkeypatch.setattr(service.content_amplification, "publish_slides", fail_slides)
    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBuffer())
    service.start_amplification_publish_worker(interval_seconds=60)
    try:
        for _ in range(100):
            if calls:
                break
            time.sleep(0.05)
    finally:
        service.stop_amplification_publish_worker()
    assert calls
    assert calls[0]["platform"] == "x"
    assert "http" not in calls[0]["text"]
    assert "images" not in calls[0] and "videos" not in calls[0]
