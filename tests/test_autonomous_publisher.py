from datetime import datetime, timedelta, timezone

from guest_database_manager.autonomous_publisher import (
    channel_should_pause, daily_report, duplicate_of_recent, is_safe_destination,
    links_to_audit, preflight_post,
)


def test_preflight_rejects_local_links_duplicates_and_negative_language():
    good = preflight_post(
        text="Listen to this grounded conversation on rebuilding after burnout: https://go.mirrortalkpodcast.com/r/amplify?episode=1",
        link="https://go.mirrortalkpodcast.com/r/amplify?episode=1",
        platform="x",
    )
    assert good["passed"] is True
    assert is_safe_destination("http://localhost:8080/test") is False
    assert is_safe_destination("https://go.mirrortalkpodcast.com/listen/1") is True
    duplicate = preflight_post(
        text="Listen to this grounded conversation on rebuilding after burnout: https://go.mirrortalkpodcast.com/r/amplify?episode=2",
        link="https://go.mirrortalkpodcast.com/r/amplify?episode=2",
        platform="x",
        recent_texts=[good["platform"] and "Listen to this grounded conversation on rebuilding after burnout: https://go.mirrortalkpodcast.com/r/amplify?episode=1"],
    )
    assert "duplicate_of_recent_post" in duplicate["errors"]
    bad = preflight_post(
        text="You won't believe this shocking story https://go.mirrortalkpodcast.com/listen/1",
        link="https://go.mirrortalkpodcast.com/listen/1",
        platform="x",
    )
    assert bad["passed"] is False
    assert "negative_signal_language" in bad["errors"]


def test_channel_pause_threshold_and_daily_report_and_audit_window():
    assert channel_should_pause(2) is False
    assert channel_should_pause(3) is True
    report = daily_report(published=[{"id": 1}], skipped=[{"reason": "duplicate"}])
    assert report["published_count"] == 1 and report["skipped_count"] == 1
    now = datetime.now(timezone.utc)
    posts = [
        {"id": 1, "platform": "x", "link": "https://example.com/1", "sent_at": (now - timedelta(days=2)).isoformat()},
        {"id": 2, "platform": "x", "link": "https://example.com/2", "sent_at": (now - timedelta(days=45)).isoformat()},
    ]
    audited = links_to_audit(posts, now=now, days=30)
    assert [item["id"] for item in audited] == [1]
    assert duplicate_of_recent("Listen to this conversation about resilience and purpose", ["listen to this conversation about resilience and purpose"]) is not None
