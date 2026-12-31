from guest_database_manager.content_amplification import ContentAmplification
from guest_database_manager.first_party_publisher import WordPressPublisher


def test_auto_publish_platforms_include_wordpress_with_operator_kill_switch(monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "mastodon,wordpress,linkedin")
    monkeypatch.delenv("MIRROR_TALK_AMPLIFICATION_ENABLE_WORDPRESS_PROMO", raising=False)
    settings = ContentAmplification.autopublish_settings()
    assert "wordpress" in settings["allowed_platforms"]
    assert "mastodon" in settings["allowed_platforms"]
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_ENABLE_WORDPRESS_PROMO", "false")
    assert "wordpress" not in ContentAmplification.autopublish_settings()["allowed_platforms"]
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_ENABLE_WORDPRESS_PROMO", "true")
    assert "wordpress" in ContentAmplification.autopublish_settings()["allowed_platforms"]


def test_wordpress_gallery_excerpt_does_not_cut_mid_word_or_repeat_title(monkeypatch):
    captured = {}

    class Response:
        ok = True

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, **kwargs):
        if url.endswith("/media"):
            return Response({"id": 1, "source_url": "https://site.example/a.png"})
        captured.update(kwargs["json"])
        return Response({"id": 9, "link": "https://site.example/post"})

    monkeypatch.setattr("guest_database_manager.first_party_publisher.requests.post", fake_post)
    publisher = WordPressPublisher({"base_url": "https://site.example", "username": "u", "app_password": "p w"})
    title = "Kris Land on rebuilding belief"
    body = title + " " + ("he believed " * 60)
    publisher.publish_gallery(title=title, body=body, images=[b"img"])
    excerpt = captured["excerpt"]
    assert len(excerpt) <= 281
    assert excerpt.endswith("…")
    assert "belie…" not in excerpt
    assert not excerpt.casefold().startswith(title.casefold())
    assert captured["meta"] == {"jetpack_publicize_feature_enabled": False}


def test_social_pack_waits_six_hours_after_recent_wordpress_post(temp_db):
    from datetime import datetime, timedelta, timezone
    episode_id, _ = temp_db.upsert_episode({"guest_name": "Clash Guest", "episode_title": "Clash"})
    wp_time = datetime.now(timezone.utc) - timedelta(hours=1)
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, tracked_link, idempotency_key, status, sent_at)
               VALUES (?, 'wordpress', ?, 'WordPress promo', '', 'wp-clash-1', 'sent', ?)""",
            (episode_id, f"amplify_episode_{episode_id}", wp_time.strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
    amplifier = ContentAmplification(temp_db.db_path)
    result = amplifier.queue_auto_publish(
        [{
            "episode_id": episode_id, "score": 95,
            "drafts": {"mastodon": "Clean Mastodon promotion"},
            "tracked_links": {"mastodon": "https://go.mirrortalkpodcast.com/l/1/mastodon"},
        }],
        allowed_platforms=["mastodon"], min_score=85, daily_limit=1, timing_experiment=False,
    )
    assert result["queued"] == 1
    with temp_db._connect() as conn:
        scheduled = conn.execute(
            "SELECT scheduled_for FROM amplification_posts WHERE platform='mastodon' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    expected_min = (wp_time + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
    assert scheduled >= expected_min
