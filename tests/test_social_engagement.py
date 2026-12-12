import sqlite3

from guest_database_manager.bundle_social import BundleSocialError
from guest_database_manager.social_engagement import (
    SocialEngagementCollector,
    bluesky_post_parts,
    youtube_video_id,
)


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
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
