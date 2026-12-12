import sqlite3
from datetime import date

from guest_database_manager.growth_intelligence import GrowthIntelligence
from guest_database_manager.guest_reach import GuestReach
from guest_database_manager.podcast_insights import PodcastInsights
from guest_database_manager.youtube_attribution import YouTubeAttributionCollector


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _episode(db_path, *, release_date, title, guest_name="Guest"):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            """INSERT INTO episodes
               (guest_name, published_title, episode_title, release_status, release_date)
               VALUES (?, ?, ?, 'released', ?)""",
            (guest_name, title, title, release_date),
        ).lastrowid


def test_match_episode_uses_pre_release_day_and_seven_day_window():
    episodes = [(1, date(2026, 12, 1)), (2, date(2026, 12, 8))]

    assert YouTubeAttributionCollector.match_episode(date(2026, 11, 30), episodes) == 1
    assert YouTubeAttributionCollector.match_episode(date(2026, 12, 1), episodes) == 1
    assert YouTubeAttributionCollector.match_episode(date(2026, 12, 6), episodes) == 1
    assert YouTubeAttributionCollector.match_episode(date(2026, 12, 7), episodes) == 2
    assert YouTubeAttributionCollector.match_episode(date(2026, 12, 9), episodes) == 2
    assert YouTubeAttributionCollector.match_episode(date(2026, 12, 15), episodes) == 2
    assert YouTubeAttributionCollector.match_episode(date(2026, 12, 16), episodes) is None
    assert YouTubeAttributionCollector.match_episode(date(2026, 11, 29), episodes) is None


def test_collector_attributes_uploads_and_updates_views(temp_db):
    episode_id = _episode(temp_db.db_path, release_date="2026-12-01", title="Release Episode")
    state = {"views": "100"}

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("/channels"):
            return FakeResponse(
                {
                    "items": [
                        {
                            "id": "UC1",
                            "snippet": {"title": "Mirror Talk"},
                            "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}},
                        }
                    ]
                }
            )
        if url.endswith("/playlistItems"):
            return FakeResponse(
                {
                    "items": [
                        {"contentDetails": {"videoId": "video-1"}},
                        {"contentDetails": {"videoId": "video-2"}},
                    ]
                }
            )
        if url.endswith("/videos"):
            return FakeResponse(
                {
                    "items": [
                        {
                            "id": "video-1",
                            "snippet": {"publishedAt": "2026-11-30T10:00:00Z", "title": "Teaser"},
                            "statistics": {"viewCount": state["views"], "likeCount": "5", "commentCount": "1"},
                        },
                        {
                            "id": "video-2",
                            "snippet": {"publishedAt": "2026-12-20T10:00:00Z", "title": "Unrelated"},
                            "statistics": {"viewCount": "7"},
                        },
                    ]
                }
            )
        raise AssertionError(f"unexpected url {url}")

    collector = YouTubeAttributionCollector(
        temp_db.db_path,
        youtube_tokens=lambda: [{"access_token": "token"}],
        http_get=fake_get,
    )

    result = collector.collect(actor="test")

    assert result == {
        "status": "completed", "videos": 2, "attributed": 1,
        "unmatched": 1, "channels": 1, "actor": "test",
    }
    with sqlite3.connect(temp_db.db_path) as conn:
        teaser = conn.execute(
            "SELECT episode_id, views FROM youtube_video_attribution WHERE video_id='video-1'"
        ).fetchone()
        unrelated = conn.execute(
            "SELECT episode_id FROM youtube_video_attribution WHERE video_id='video-2'"
        ).fetchone()
    assert teaser == (episode_id, 100)
    assert unrelated == (None,)

    state["views"] = "250"
    collector.collect(actor="test")
    with sqlite3.connect(temp_db.db_path) as conn:
        assert conn.execute(
            "SELECT views FROM youtube_video_attribution WHERE video_id='video-1'"
        ).fetchone()[0] == 250
        assert conn.execute("SELECT COUNT(*) FROM youtube_video_attribution").fetchone()[0] == 2


def test_podcast_insights_adds_attributed_views_to_episode_activity(temp_db):
    episode_id = _episode(temp_db.db_path, release_date="2026-12-01", title="Attributed Episode")
    with sqlite3.connect(temp_db.db_path) as conn:
        for video_id, views in (("video-1", 100), ("video-2", 50)):
            conn.execute(
                """INSERT INTO youtube_video_attribution
                   (video_id, channel_id, channel_title, episode_id, published_at, title, views)
                   VALUES (?, 'UC1', 'Mirror Talk', ?, '2026-12-02', 'Clip', ?)""",
                (video_id, episode_id, views),
            )

    payload = PodcastInsights(temp_db.db_path).dashboard()
    episode = next(item for item in payload["episode_performance"] if item["episode_id"] == episode_id)

    assert episode["youtube_attributed_views"] == 150
    assert episode["youtube_video_count"] == 2
    assert episode["activity"] == 150
    assert episode["metrics"]["video_lifetime_views"] == 150
    assert episode["measurement_status"] == "measured"


def test_native_youtube_episode_metrics_skip_attribution_to_avoid_double_counting(temp_db):
    episode_id = _episode(temp_db.db_path, release_date="2026-12-01", title="Native Episode")
    GrowthIntelligence(temp_db.db_path).record_observations(
        [
            {
                "episode_id": episode_id,
                "provider": "youtube:uc1",
                "metric_name": "plays",
                "metric_value": 500,
                "period_start": "2026-12-01",
                "period_end": "2026-12-10",
                "source_reference": "youtube-analytics-api",
            }
        ],
        actor="test",
    )
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO youtube_video_attribution
               (video_id, channel_id, channel_title, episode_id, published_at, title, views)
               VALUES ('video-1', 'UC1', 'Mirror Talk', ?, '2026-12-02', 'Clip', 150)""",
            (episode_id,),
        )

    payload = PodcastInsights(temp_db.db_path).dashboard()
    episode = next(item for item in payload["episode_performance"] if item["episode_id"] == episode_id)

    assert "youtube_attributed_views" not in episode
    assert episode["activity"] == 500


def test_guest_reach_splits_podcast_and_youtube_totals(temp_db):
    episode_id = _episode(
        temp_db.db_path, release_date="2026-12-01", title="Split Episode", guest_name="Split Guest"
    )

    report = GuestReach(temp_db.db_path).dashboard(
        [
            {
                "episode_id": episode_id,
                "activity": 1000,
                "youtube_attributed_views": 400,
                "youtube_video_count": 3,
                "measurement_status": "measured",
                "period_end": "2026-12-10",
            }
        ]
    )

    row = report["guests"][0]
    assert row["podcast_reach"] == 600
    assert row["youtube_reach"] == 400
    assert row["youtube_videos"] == 3
    assert row["total_reach"] == 1000


def test_collector_follows_playlist_pages(temp_db):
    _episode(temp_db.db_path, release_date="2026-12-01", title="Paged Episode")
    pages = {"count": 0}

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("/channels"):
            return FakeResponse({"items": [{
                "id": "UC1", "snippet": {"title": "Channel"},
                "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}},
            }]})
        if url.endswith("/playlistItems"):
            pages["count"] += 1
            if pages["count"] == 1:
                return FakeResponse({"items": [{"contentDetails": {"videoId": "v1"}}], "nextPageToken": "next"})
            return FakeResponse({"items": [{"contentDetails": {"videoId": "v2"}}]})
        if url.endswith("/videos"):
            ids = params["id"].split(",")
            return FakeResponse({"items": [{
                "id": video_id,
                "snippet": {"publishedAt": "2026-12-02T10:00:00Z", "title": "Clip"},
                "statistics": {"viewCount": "10"},
            } for video_id in ids]})
        raise AssertionError(url)

    collector = YouTubeAttributionCollector(
        temp_db.db_path, youtube_tokens=lambda: [{"access_token": "token"}], http_get=fake_get
    )

    result = collector.collect(actor="test")

    assert pages["count"] == 2
    assert result["videos"] == 2
    assert result["attributed"] == 2
