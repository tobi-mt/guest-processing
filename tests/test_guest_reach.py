import sqlite3
from datetime import date

from guest_database_manager.guest_reach import GuestReach


def _episode(db_path, *, guest_name, title, guest_id=None, release_status="released"):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            """INSERT INTO episodes (guest_name, guest_id, published_title, episode_title, release_status)
               VALUES (?, ?, ?, ?, ?)""",
            (guest_name, guest_id, title, title, release_status),
        ).lastrowid


def _guest(db_path, full_name):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            "INSERT INTO guests (name, full_name) VALUES (?, ?)", (full_name, full_name)
        ).lastrowid


def _social(db_path, episode_id, platform, *, error_code="", **metrics):
    with sqlite3.connect(db_path) as conn:
        post_id = conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, provider_permalink)
               VALUES (?, ?, ?, 'Draft', ?, 'sent', 'https://example.com/post')""",
            (episode_id, platform, f"campaign-{episode_id}", f"key-{episode_id}-{platform}-{error_code or 'ok'}"),
        ).lastrowid
        conn.execute(
            """INSERT INTO social_post_engagement
               (amplification_post_id, episode_id, platform, permalink, platform_post_id,
                captured_date, impressions, views, likes, comments, shares, saves,
                source, error_code)
               VALUES (?, ?, ?, 'https://example.com/post', 'native-1', ?, ?, ?, ?, ?, ?, ?, 'test', ?)""",
            (
                post_id,
                episode_id,
                platform,
                date.today().isoformat(),
                metrics.get("impressions"),
                metrics.get("views"),
                metrics.get("likes"),
                metrics.get("comments"),
                metrics.get("shares"),
                metrics.get("saves"),
                error_code,
            ),
        )


def test_guest_reach_combines_podcast_and_incremental_social(temp_db):
    episode_id = _episode(
        temp_db.db_path, guest_name="Howard Sambol", title="Unique Genius"
    )
    _social(
        temp_db.db_path, episode_id, "linkedin",
        impressions=500, views=200, likes=10, comments=2, shares=3,
    )
    _social(temp_db.db_path, episode_id, "instagram", views=100)
    _social(temp_db.db_path, episode_id, "youtube", views=9999)
    _social(temp_db.db_path, episode_id, "threads", views=777, error_code="plan_required")
    performance = [
        {
            "episode_id": episode_id,
            "activity": 1000,
            "measurement_status": "measured",
            "period_end": "2026-12-09",
        }
    ]

    report = GuestReach(temp_db.db_path).dashboard(performance)

    row = report["guests"][0]
    assert row["guest"] == "Howard Sambol"
    assert row["podcast_reach"] == 1000
    assert row["social_reach"] == 600
    assert row["total_reach"] == 1600
    assert row["engagement"] == 15
    assert row["social_platforms"] == ["instagram", "linkedin"]
    assert report["measured_guests"] == 1


def test_same_guest_name_groups_episodes_and_reports_coverage(temp_db):
    first = _episode(temp_db.db_path, guest_name="Haley Carbajal", title="Episode One")
    second = _episode(temp_db.db_path, guest_name="  haley   carbajal ", title="Episode Two")
    performance = [
        {"episode_id": first, "activity": 500, "measurement_status": "measured", "period_end": "2026-12-01"},
        {"episode_id": second, "activity": None, "measurement_status": "not_measured", "period_end": None},
    ]

    report = GuestReach(temp_db.db_path).dashboard(performance)

    assert len(report["guests"]) == 1
    row = report["guests"][0]
    assert row["episodes"] == 2
    assert row["measured_episodes"] == 1
    assert row["total_reach"] == 500
    assert row["measurement_status"] == "measured"


def test_guest_id_prefers_canonical_guest_record(temp_db):
    guest_id = _guest(temp_db.db_path, "Tobi Ojekunle")
    episode_id = _episode(
        temp_db.db_path,
        guest_name="T. Ojekunle",
        title="Canonical Episode",
        guest_id=guest_id,
    )

    report = GuestReach(temp_db.db_path).dashboard(
        [{"episode_id": episode_id, "activity": 250, "measurement_status": "measured", "period_end": "2026-12-01"}]
    )

    assert report["guests"][0]["guest"] == "Tobi Ojekunle"


def test_unmeasured_guest_is_labeled_not_zeroed(temp_db):
    _episode(temp_db.db_path, guest_name="New Guest", title="Awaiting Measurement")

    report = GuestReach(temp_db.db_path).dashboard([])

    row = report["guests"][0]
    assert row["measurement_status"] == "not_measured"
    assert row["measured_episodes"] == 0


def test_guest_reach_sorts_by_total_and_limits_results(temp_db):
    low = _episode(temp_db.db_path, guest_name="Low Reach", title="Low")
    high = _episode(temp_db.db_path, guest_name="High Reach", title="High")
    performance = [
        {"episode_id": low, "activity": 10, "measurement_status": "measured", "period_end": "2026-12-01"},
        {"episode_id": high, "activity": 9000, "measurement_status": "measured", "period_end": "2026-12-01"},
    ]

    report = GuestReach(temp_db.db_path).dashboard(performance, limit=1)

    assert [row["guest"] for row in report["guests"]] == ["High Reach"]
    assert report["total_guests"] == 2


def test_series_labels_are_excluded_from_guest_ranking(temp_db):
    _episode(temp_db.db_path, guest_name="Confessions Series", title="Series One")
    _episode(temp_db.db_path, guest_name="Real Guest", title="Real Episode")

    report = GuestReach(temp_db.db_path).dashboard([])

    assert [row["guest"] for row in report["guests"]] == ["Real Guest"]
    assert report["excluded_episodes"] == 1


def test_youtube_only_guest_is_labeled_not_measured_instead_of_zero_podcast(temp_db):
    episode_id = _episode(
        temp_db.db_path, guest_name="Richard Riccardi", title="YouTube Only", release_status="released"
    )

    report = GuestReach(temp_db.db_path).dashboard(
        [
            {
                "episode_id": episode_id,
                "activity": 690,
                "metrics": {"video_lifetime_views": 690},
                "youtube_attributed_views": 690,
                "youtube_video_count": 21,
                "measurement_status": "measured",
                "period_end": "2026-12-10",
            }
        ]
    )

    row = report["guests"][0]
    assert row["podcast_measured"] is False
    assert row["podcast_reach"] == 0
    assert row["youtube_reach"] == 690
    assert row["total_reach"] == 690
