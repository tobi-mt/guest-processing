import sqlite3

from guest_database_manager.bundle_social import BundleSocialError
from guest_database_manager.social_engagement import (
    SocialEngagementCollector,
    bluesky_post_parts,
    youtube_video_id,
)


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.ok = 200 <= status < 300

    def raise_for_status(self):
        if not self.ok:
            raise __import__("requests").HTTPError(f"HTTP {self.status_code}")
        return None

    def json(self):
        return self._payload


class FakeBundle:
    def __init__(self, payload=None, blocked=False):
        self.payload = payload or {}
        self.blocked = blocked
        self.calls = []

    def post_analytics(self, platform, post_id):
        self.calls.append((platform, post_id))
        if self.blocked:
            raise BundleSocialError(
                "Bundle.social rejected the request (HTTP 403): Analytics access is disabled for your subscription tier."
            )
        return self.payload


def _seed_post(
    db_path,
    *,
    platform,
    permalink,
    bundle_post_id="",
    title="Published Title",
    episode_id=None,
):
    with sqlite3.connect(db_path) as conn:
        if episode_id is None:
            episode_id = conn.execute(
                "INSERT INTO episodes (guest_name, episode_title, published_title) VALUES (?, ?, ?)",
                ("Guest", "Working Title", title),
            ).lastrowid
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status,
                provider_post_id, provider_permalink)
               VALUES (?, ?, ?, ?, ?, 'sent', ?, ?)""",
            (
                episode_id,
                platform,
                f"amplify_episode_{episode_id}",
                "Draft",
                f"test-{platform}-{episode_id}",
                bundle_post_id,
                permalink,
            ),
        )
        conn.commit()
    return episode_id


def test_permalink_parsers_handle_real_url_shapes():
    assert youtube_video_id("https://youtu.be/abc123XYZ") == "abc123XYZ"
    assert youtube_video_id("https://www.youtube.com/watch?v=abc123XYZ&t=4") == "abc123XYZ"
    assert youtube_video_id("https://www.youtube.com/shorts/abc123XYZ") == "abc123XYZ"
    assert youtube_video_id("https://example.com/watch?v=abc") == ""
    assert bluesky_post_parts("https://bsky.app/profile/mirrortalk.bsky.social/post/3n4abc") == (
        "mirrortalk.bsky.social",
        "3n4abc",
    )


def test_collects_bluesky_and_youtube_directly(temp_db):
    episode_id = _seed_post(
        temp_db.db_path,
        platform="bluesky",
        permalink="https://bsky.app/profile/mirrortalk.bsky.social/post/3n4abc",
        bundle_post_id="bundle-bsky",
    )
    _seed_post(
        temp_db.db_path,
        platform="youtube",
        permalink="https://www.youtube.com/shorts/abc123XYZ",
        bundle_post_id="bundle-yt",
        episode_id=episode_id,
    )

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("com.atproto.identity.resolveHandle"):
            return FakeResponse({"did": "did:plc:test"})
        if url.endswith("app.bsky.feed.getPosts"):
            return FakeResponse(
                {
                    "posts": [
                        {
                            "uri": "at://did:plc:test/app.bsky.feed.post/3n4abc",
                            "likeCount": 12,
                            "replyCount": 3,
                            "repostCount": 5,
                            "quoteCount": 2,
                        }
                    ]
                }
            )
        if url.endswith("/videos"):
            return FakeResponse(
                {
                    "items": [
                        {
                            "id": "abc123XYZ",
                            "statistics": {
                                "viewCount": "1000",
                                "likeCount": "88",
                                "commentCount": "9",
                            },
                        }
                    ]
                }
            )
        raise AssertionError(f"unexpected url {url}")

    collector = SocialEngagementCollector(
        temp_db.db_path,
        http_get=fake_get,
        youtube_tokens=lambda: [{"access_token": "token"}],
    )

    result = collector.collect(actor="test")
    dashboard = collector.dashboard()

    assert result["collected"] == 2
    by_platform = {post["platform"]: post for post in dashboard["posts"]}
    assert by_platform["bluesky"]["metrics"] == {"likes": 12, "comments": 3, "shares": 7}
    assert by_platform["bluesky"]["source"] == "bluesky_public"
    assert by_platform["youtube"]["metrics"] == {"views": 1000, "likes": 88, "comments": 9}
    assert by_platform["youtube"]["source"] == "youtube_data_api"
    assert dashboard["collected_posts"] == 2
    assert dashboard["eligible_posts"] == 2
    episode = dashboard["episodes"][0]
    assert episode["likes"] == 100
    assert episode["comments"] == 12
    assert episode["views"] == 1000


def test_bundle_fallback_is_used_only_when_direct_access_is_missing(temp_db):
    _seed_post(
        temp_db.db_path,
        platform="instagram",
        permalink="https://www.instagram.com/p/ABC123/",
        bundle_post_id="bundle-ig",
        title="Instagram Episode",
    )
    bundle = FakeBundle(
        payload={
            "items": [
                {
                    "impressions": 900,
                    "views": 300,
                    "likes": 50,
                    "comments": 4,
                    "shares": 2,
                    "saves": 7,
                }
            ]
        }
    )
    collector = SocialEngagementCollector(
        temp_db.db_path, bundle_client_factory=lambda: bundle
    )

    result = collector.collect(actor="test")
    dashboard = collector.dashboard()

    assert result["fallback"] == 1
    post = dashboard["posts"][0]
    assert post["platform"] == "instagram"
    assert post["source"] == "bundle_social"
    assert post["metrics"] == {
        "impressions": 900,
        "views": 300,
        "likes": 50,
        "comments": 4,
        "shares": 2,
        "saves": 7,
    }
    assert bundle.calls == [("instagram", "bundle-ig")]


def test_bundle_plan_block_is_labeled_and_does_not_erase_good_data(temp_db):
    _seed_post(
        temp_db.db_path,
        platform="linkedin",
        permalink="https://www.linkedin.com/feed/update/urn:li:share:123",
        bundle_post_id="bundle-li",
    )
    good = FakeBundle(payload={"items": [{"likes": 10, "comments": 1}]})
    collector = SocialEngagementCollector(
        temp_db.db_path, bundle_client_factory=lambda: good
    )
    collector.collect(actor="test")

    blocked = FakeBundle(blocked=True)
    collector._bundle_client_factory = lambda: blocked
    collector.collect(actor="test")

    post = collector.dashboard()["posts"][0]
    assert post["source"] == "bundle_social"
    assert post["metrics"] == {"likes": 10, "comments": 1}
    assert post["error_code"] == ""


def test_youtube_without_connection_marks_post_as_not_collected(temp_db):
    _seed_post(
        temp_db.db_path,
        platform="youtube",
        permalink="https://youtu.be/abc123XYZ",
        bundle_post_id="bundle-yt",
    )
    collector = SocialEngagementCollector(temp_db.db_path, youtube_tokens=lambda: [])

    result = collector.collect(actor="test")

    assert result["collected"] == 0
    post = collector.dashboard()["posts"][0]
    assert post["error_code"] == "youtube_not_connected"


def test_meta_first_party_metrics_are_collected_and_feed_growth_signals(temp_db, monkeypatch):
    from guest_database_manager import social_providers

    episode_id = _seed_post(
        temp_db.db_path,
        platform="facebook",
        permalink="https://www.facebook.com/361357070638383_123",
        title="Facebook Episode",
    )
    _seed_post(
        temp_db.db_path,
        platform="instagram",
        permalink="https://www.instagram.com/p/ABC123/",
        title="Instagram Episode",
        episode_id=episode_id,
    )
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            "UPDATE amplification_posts SET provider_post_id='361357_123', copy_arm='curiosity', art_arm='immersive', timing_arm='morning' WHERE platform='facebook'"
        )
        conn.execute(
            "UPDATE amplification_posts SET provider_post_id='ig-media-1' WHERE platform='instagram'"
        )
        conn.commit()

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("/361357_123"):
            return FakeResponse({
                "likes": {"summary": {"total_count": 12}},
                "comments": {"summary": {"total_count": 3}},
                "shares": {"count": 4},
            })
        if url.endswith("/361357_123/insights"):
            return FakeResponse({"data": [
                {"name": "post_media_view", "values": [{"value": 5000}]},
                {"name": "post_total_media_view_unique", "values": [{"value": 3200}]},
                {"name": "post_video_views", "values": [{"value": 1200}]},
            ]})
        if url.endswith("/ig-media-1"):
            return FakeResponse({"like_count": 42, "comments_count": 8, "media_type": "IMAGE"})
        if url.endswith("/ig-media-1/insights"):
            return FakeResponse({"data": [
                {"name": "impressions", "values": [{"value": 4000}]},
                {"name": "reach", "values": [{"value": 2800}]},
                {"name": "views", "values": [{"value": 1500}]},
                {"name": "saved", "values": [{"value": 11}]},
                {"name": "shares", "values": [{"value": 6}]},
                {"name": "likes", "values": [{"value": 42}]},
                {"name": "comments", "values": [{"value": 8}]},
            ]})
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(social_providers.requests, "get", fake_get)
    collect_credentials = lambda platform: (
        {"page_id": "361357070638383", "page_token": "page-token"}
        if platform == "facebook"
        else {"ig_user_id": "178414", "page_token": "page-token"}
    )
    collector = SocialEngagementCollector(
        temp_db.db_path, meta_credentials=collect_credentials
    )

    result = collector.collect(actor="test")
    dashboard = collector.dashboard()

    assert result["collected"] == 2
    by_platform = {post["platform"]: post for post in dashboard["posts"]}
    assert by_platform["facebook"]["source"] == "meta_graph"
    assert by_platform["facebook"]["metrics"]["impressions"] == 5000
    assert by_platform["facebook"]["metrics"]["impressions_unique"] == 3200
    assert by_platform["facebook"]["metrics"]["views"] == 1200
    assert by_platform["instagram"]["metrics"]["saves"] == 11
    assert by_platform["instagram"]["metrics"]["impressions_unique"] == 2800
    with sqlite3.connect(temp_db.db_path) as conn:
        rows = conn.execute(
            """SELECT entity_id, arm, meta_json FROM growth_signals
               WHERE domain='social' AND entity_type='amplification_post' AND metric='score'"""
        ).fetchall()
    assert len(rows) == 2
    import json
    meta = json.loads(rows[0][2])
    assert meta["measured"] is True
    assert meta["metrics"]["impressions"] == 4000 or meta["metrics"]["impressions"] == 5000
    assert rows[0][1].split("|")[0] in {"facebook", "instagram"}


def test_threads_first_party_metrics_are_collected_and_feed_growth_signals(temp_db, monkeypatch):
    from guest_database_manager import social_providers

    _seed_post(
        temp_db.db_path,
        platform="threads",
        permalink="https://www.threads.net/@mirrortalk.podcast/post/th-post-1",
    )
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            "UPDATE amplification_posts SET provider_post_id='th-post-1', copy_arm='editorial', art_arm='framed', timing_arm='evening' WHERE platform='threads'"
        )
        conn.commit()

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("/th-post-1/insights"):
            return FakeResponse({"data": [
                {"name": "views", "values": [{"value": 420}]},
                {"name": "likes", "values": [{"value": 17}]},
                {"name": "replies", "values": [{"value": 3}]},
                {"name": "reposts", "values": [{"value": 2}]},
                {"name": "quotes", "values": [{"value": 1}]},
            ]})
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(social_providers.requests, "get", fake_get)
    collector = SocialEngagementCollector(
        temp_db.db_path,
        threads_credentials=lambda platform: (
            {"access_token": "threads-token", "user_id": "99", "username": "mirrortalk.podcast"}
            if platform == "threads" else None
        ),
    )

    result = collector.collect(actor="test")
    dashboard = collector.dashboard()

    assert result["collected"] == 1
    assert result["failed"] == 0
    post = dashboard["posts"][0]
    assert post["platform"] == "threads"
    assert post["source"] == "threads_graph"
    assert post["error_code"] == ""
    assert post["metrics"] == {"views": 420, "likes": 17, "comments": 3, "shares": 3}
    with sqlite3.connect(temp_db.db_path) as conn:
        rows = conn.execute(
            """SELECT arm, meta_json FROM growth_signals
               WHERE domain='social' AND entity_type='amplification_post' AND metric='score'"""
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0].startswith("threads|")
    import json
    meta = json.loads(rows[0][1])
    assert meta["measured"] is True
    assert meta["metrics"]["views"] == 420
