from guest_database_manager.bundle_social import BundleSocialError
from guest_database_manager.social_analytics import SocialAnalyticsCollector


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeBundle:
    def __init__(self, *, payloads=None, blocked=False):
        self.payloads = payloads or {}
        self.blocked = blocked
        self.calls = []

    def account_analytics(self, platform):
        self.calls.append(platform)
        if self.blocked:
            raise BundleSocialError(
                "Bundle.social rejected the request (HTTP 403): Analytics access is disabled for your subscription tier."
            )
        return self.payloads.get(platform, {"socialAccount": {"username": platform}, "items": []})


def test_bluesky_public_snapshot_is_stored_and_rendered(temp_db):
    collector = SocialAnalyticsCollector(
        temp_db.db_path,
        http_get=lambda *args, **kwargs: FakeResponse(
            {"followersCount": 26, "followsCount": 2, "postsCount": 1218}
        ),
    )

    result = collector.collect_bluesky(actor="test", handle="mirrortalk.bsky.social")
    dashboard = collector.dashboard()

    assert result["status"] == "collected"
    bluesky = next(item for item in dashboard["channels"] if item["platform"] == "bluesky")
    assert bluesky["status"] == "current"
    assert bluesky["account"] == "mirrortalk.bsky.social"
    assert bluesky["metrics"]["followers"] == 26
    assert bluesky["metrics"]["posts"] == 1218
    assert bluesky["history"][-1]["followers"] == 26
    assert collector.due() is False


def test_bundle_analytics_plan_block_marks_every_channel_without_repeated_calls(temp_db):
    bundle = FakeBundle(blocked=True)
    collector = SocialAnalyticsCollector(temp_db.db_path)

    results = collector.collect_bundle(bundle, actor="test")
    dashboard = collector.dashboard()

    assert [item["status"] for item in results] == ["plan_required"] * len(results)
    assert bundle.calls == ["linkedin"]
    statuses = {item["platform"]: item["status"] for item in dashboard["channels"]}
    assert statuses["instagram"] == "plan_required"
    assert statuses["bluesky"] == "plan_required"


def test_bundle_analytics_snapshot_persists_normalized_metrics(temp_db):
    bundle = FakeBundle(
        payloads={
            "instagram": {
                "socialAccount": {"username": "mirrortalk.podcast"},
                "items": [
                    {
                        "followers": 1234,
                        "impressions": 9000,
                        "views": 4000,
                        "likes": 210,
                        "comments": 17,
                        "postCount": 88,
                    }
                ],
            }
        }
    )
    collector = SocialAnalyticsCollector(temp_db.db_path)

    collector.collect_bundle(bundle, actor="test")
    dashboard = collector.dashboard()

    instagram = next(item for item in dashboard["channels"] if item["platform"] == "instagram")
    assert instagram["status"] == "current"
    assert instagram["account"] == "mirrortalk.podcast"
    assert instagram["metrics"] == {
        "followers": 1234,
        "posts": 88,
        "impressions": 9000,
        "views": 4000,
        "likes": 210,
        "comments": 17,
    }


def test_youtube_channel_is_marked_covered_when_analytics_live_elsewhere(temp_db):
    collector = SocialAnalyticsCollector(temp_db.db_path)

    dashboard = collector.dashboard()
    youtube = next(item for item in dashboard["channels"] if item["platform"] == "youtube")

    assert youtube["status"] == "covered_by_youtube_analytics"
    assert dashboard["collected_platforms"] == 1
    assert dashboard["expected_platforms"] == 9


def test_failed_channel_does_not_overwrite_a_good_snapshot(temp_db):
    collector = SocialAnalyticsCollector(
        temp_db.db_path,
        http_get=lambda *args, **kwargs: FakeResponse(
            {"followersCount": 26, "followsCount": 2, "postsCount": 10}
        ),
    )
    collector.collect_bluesky(actor="test", handle="mirrortalk.bsky.social")
    collector.collect_bundle(FakeBundle(blocked=True), actor="test")

    bluesky = next(item for item in collector.dashboard()["channels"] if item["platform"] == "bluesky")
    assert bluesky["status"] == "current"
    assert bluesky["metrics"]["followers"] == 26


def test_youtube_stays_covered_by_its_analytics_connector(temp_db):
    collector = SocialAnalyticsCollector(temp_db.db_path)
    collector.collect_bundle(FakeBundle(blocked=True), actor="test")

    youtube = next(item for item in collector.dashboard()["channels"] if item["platform"] == "youtube")

    assert youtube["status"] == "covered_by_youtube_analytics"


def test_meta_account_snapshots_are_collected_first_party(temp_db, monkeypatch):
    from guest_database_manager.social_analytics import SocialAnalyticsCollector

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("/361357"):
            return type("R", (), {"ok": True, "status_code": 200, "json": lambda self: {"name": "Mirror Talk Podcast", "followers_count": 2100}})()
        if url.endswith("/178414"):
            return type("R", (), {"ok": True, "status_code": 200, "json": lambda self: {"username": "mirrortalk.podcast", "followers_count": 4321, "follows_count": 10, "media_count": 88}})()
        raise AssertionError(url)

    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)
    collector = SocialAnalyticsCollector(temp_db.db_path)
    collector.collect_meta("facebook", {"page_id": "361357", "page_token": "t"}, actor="test")
    collector.collect_meta("instagram", {"ig_user_id": "178414", "page_token": "t"}, actor="test")
    dashboard = collector.dashboard()
    channels = {item["platform"]: item for item in dashboard["channels"]}
    assert channels["facebook"]["status"] == "current"
    assert channels["facebook"]["source"] == "meta_graph"
    assert channels["facebook"]["metrics"]["followers"] == 2100
    assert channels["instagram"]["metrics"]["followers"] == 4321
    assert channels["instagram"]["metrics"]["posts"] == 88


def test_threads_account_snapshot_is_collected_first_party(temp_db, monkeypatch):
    from guest_database_manager import social_providers
    from guest_database_manager.social_analytics import SocialAnalyticsCollector

    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append((url, params))
        if url.endswith("/99/threads_insights"):
            return type("R", (), {"ok": True, "status_code": 200, "json": lambda self: {"data": [
                {"name": "followers_count", "values": [{"value": 631}]},
                {"name": "views", "values": [{"value": 4200}]},
                {"name": "likes", "values": [{"value": 84}]},
                {"name": "replies", "values": [{"value": 9}]},
                {"name": "reposts", "values": [{"value": 4}]},
                {"name": "quotes", "values": [{"value": 2}]},
            ]}})()
        raise AssertionError(url)

    monkeypatch.setattr(social_providers.requests, "get", fake_get)
    collector = SocialAnalyticsCollector(temp_db.db_path)
    result = collector.collect_threads(
        {"access_token": "threads-token", "user_id": "99", "username": "mirrortalk.podcast"},
        actor="test",
    )
    channel = next(item for item in collector.dashboard()["channels"] if item["platform"] == "threads")
    assert result == {"platform": "threads", "status": "collected"}
    assert channel["status"] == "current"
    assert channel["source"] == "threads_graph"
    assert channel["account"] == "mirrortalk.podcast"
    assert channel["metrics"] == {"followers": 631, "views": 4200, "likes": 84, "comments": 9, "shares": 6}
    assert calls[0][1]["metric"] == "views,likes,replies,reposts,quotes,followers_count"
