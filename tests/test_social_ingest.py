from datetime import date, timedelta

import pytest

from guest_database_manager.social_ingest import (
    SocialIngest,
    content_hash,
    parse_initials,
    parse_topic,
    release_window,
)


def _episode(temp_db, *, release_date: str = "", guest: str = "Garth Delikan"):
    release_date = release_date or (date.today() + timedelta(days=1)).isoformat()
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": guest,
            "episode_title": f"Soulful Conversation with {guest}",
            "release_date": release_date,
            "release_status": "scheduled",
        }
    )
    return episode_id


def _bluesky_account(temp_db):
    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT OR IGNORE INTO social_accounts
               (platform, account_label, username, credentials_ciphertext, status)
               VALUES ('bluesky', 'Test Bluesky', 'test.bsky.social', 'cipher', 'connected')"""
        )
        conn.commit()


def _clip(name: str, hash_value: str, *, duration: float = 45.0) -> dict:
    return {
        "filename": name,
        "path": f"/clips/{name}",
        "content_hash": hash_value,
        "duration_seconds": duration,
        "width": 1080,
        "height": 1920,
        "size_bytes": 50_000_000,
    }


def test_filename_parsing_maps_initials_and_topic():
    assert parse_initials("GD - Faith in the Unknown.mp4") == "GD"
    assert parse_initials("35 - Random clip.mp4") == ""
    assert parse_initials("thereelconvos trailer.mp4") == ""
    assert parse_topic("GD - Faith in the Unknown.mp4") == "Faith in the Unknown"
    assert parse_topic("XB - Body and Mind A Two-Way Street.mp4") == "Body and Mind A Two-Way Street"


def test_release_window_matches_social_studio():
    assert release_window(date(2026, 12, 20)) == [
        date(2026, 12, 20), date(2026, 12, 21),
    ]
    assert release_window(date(2026, 12, 15))[-1] == date(2026, 12, 21)


def test_new_clip_registers_matches_guest_and_schedules(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest(
        [_clip("GD - Faith in the Unknown.mp4", "hash-gd-1")],
        actor="test",
        platforms=["bluesky"],
    )

    entry = result["results"][0]
    assert entry["status"] == "registered"
    assert entry["guest"] == "Garth Delikan"
    assert entry["confidence"] >= 0.8
    assert entry["schedule"]["status"] == "scheduled"
    slot = entry["schedule"]["slots"][0]
    assert slot["platform"] == "bluesky"
    assert slot["status"] == "scheduled"


def test_duplicate_hash_is_not_posted_twice(temp_db):
    _episode(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    item = _clip("GD - Faith in the Unknown.mp4", "hash-dup")

    first = ingest.ingest([item], actor="test", platforms=["bluesky"])
    second = ingest.ingest([{**item, "filename": "GD - Renamed.mp4"}], actor="test", platforms=["bluesky"])

    assert first["accepted"] == 1
    assert second["duplicates"] == 1
    assert second["accepted"] == 0


def test_long_clip_is_rejected_and_never_scheduled(temp_db):
    _episode(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest(
        [_clip("GD - Full Episode Cut.mp4", "hash-long", duration=240.0)],
        actor="test",
        platforms=["bluesky"],
    )

    assert result["accepted"] == 0
    assert "3 minutes" in result["results"][0]["reason"]


def test_unknown_guest_is_held_for_review(temp_db):
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest([_clip("ZZ - Mystery.mp4", "hash-unknown")], actor="test")

    entry = result["results"][0]
    assert entry["status"] == "registered"
    assert entry["review_status"] == "needs_review"
    assert entry["schedule"]["status"] == "held_for_review"


def test_one_clip_per_day_keeps_the_next_clip_on_a_new_day(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    first = ingest.ingest([_clip("GD - One.mp4", "hash-day-1")], actor="test", platforms=["bluesky"])
    second = ingest.ingest([_clip("GD - Two.mp4", "hash-day-2")], actor="test", platforms=["bluesky"])

    first_day = first["results"][0]["schedule"]["date"]
    second_day = second["results"][0]["schedule"]["date"]
    assert first_day != second_day


def test_best_hour_prefers_learned_slots(temp_db):
    ingest = SocialIngest(temp_db.db_path)
    day = date(2026, 12, 16)
    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('bluesky', ?, 6, 1.0, 1.9, 5)""",
            (day.weekday(),),
        )
        conn.commit()
        assert ingest.best_hour(conn, "bluesky", day) == 6


def test_content_hash_detects_identical_content(tmp_path):
    first = tmp_path / "a.mp4"
    second = tmp_path / "b.mp4"
    first.write_bytes(b"x" * 5000)
    second.write_bytes(b"x" * 5000)

    assert content_hash(first) == content_hash(second)

    second.write_bytes(b"x" * 5000 + b"y")
    assert content_hash(first) != content_hash(second)


def test_clip_outside_the_current_window_is_held_for_the_archive(temp_db):
    _episode(temp_db, release_date=(date.today() + timedelta(days=60)).isoformat())
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest([_clip("GD - Classic.mp4", "hash-archive")], actor="test")

    entry = result["results"][0]
    assert entry["schedule"]["status"] == "archive"
    assert result["accepted"] == 1


def test_old_release_window_is_archived_too(temp_db):
    _episode(temp_db, release_date=(date.today() - timedelta(days=60)).isoformat())
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest([_clip("GD - Archive.mp4", "hash-old")], actor="test")

    assert result["results"][0]["schedule"]["status"] == "archive"


def test_upcoming_guest_within_two_weeks_is_scheduled(temp_db):
    _episode(temp_db, release_date=(date.today() + timedelta(days=9)).isoformat())
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest([_clip("GD - Soon.mp4", "hash-soon")], actor="test")

    assert result["results"][0]["schedule"]["status"] == "scheduled"


def test_backfill_schedules_matched_clips_that_have_no_posts(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    ingest.ingest([_clip("GD - One.mp4", "hash-bf-1")], actor="test", platforms=["bluesky"])

    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.execute("DELETE FROM social_clip_posts")
        conn.execute("UPDATE social_clips SET scheduled_count=0")
        conn.commit()

    first = ingest.backfill()
    second = ingest.backfill()

    assert first["scheduled"] == 1
    assert second["scheduled"] == 0


def test_third_clip_on_the_same_day_is_cancelled(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    for index in range(3):
        ingest.ingest([_clip(f"GD - Day {index}.mp4", f"hash-day-{index}")], actor="test")

    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.execute("UPDATE social_clip_posts SET scheduled_for='2026-12-20T09:00:00+00:00'")
        conn.commit()

    cancelled = ingest.dedupe_days()

    assert cancelled == 1
    with connect_database(temp_db.db_path) as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM social_clip_posts WHERE status='scheduled'"
        ).fetchone()[0]
    assert remaining == 2


def test_previous_week_guest_is_not_scheduled_as_catch_up(temp_db):
    _episode(temp_db, release_date=(date.today() - timedelta(days=5)).isoformat(), guest="Meredith Oke")
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest([_clip("MO - Old Week.mp4", "hash-last-week")], actor="test")

    assert result["results"][0]["schedule"]["status"] == "archive"


def test_metrics_are_measured_once_and_feed_the_slot_model(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    ingest.ingest([_clip("GD - Measured.mp4", "hash-measure")], actor="test", platforms=["bluesky"])

    from guest_database_manager.db_connection import connect_database
    from guest_database_manager.social_studio import SocialStudio

    studio = SocialStudio(temp_db.db_path)
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """UPDATE social_clip_posts
               SET status='posted', provider_post_id='at://did:plc:x/app.bsky.feed.post/1',
                   sent_at=datetime('now','-2 days')"""
        )
        conn.commit()

    pending = studio.posts_needing_metrics()
    assert len(pending) == 1
    post = pending[0]

    studio.record_metrics(post["id"], likes=10, reposts=2, replies=1, score=1.4)
    sent_at = __import__("datetime").datetime.fromisoformat(post["sent_at"]).replace(
        tzinfo=__import__("datetime").timezone.utc
    )
    ingest.learn_from_post(platform="bluesky", posted_at=sent_at, score=1.4)

    assert studio.posts_needing_metrics() == []
    with connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            "SELECT samples FROM social_time_slots WHERE platform='bluesky'"
        ).fetchone()
    assert row[0] == 1


def test_held_clip_can_be_assigned_to_a_guest_and_booked(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    result = ingest.ingest([_clip("ZZ - Mystery.mp4", "hash-assign")], actor="test")
    clip_id = result["results"][0]["clip_id"]
    assert result["results"][0]["review_status"] == "needs_review"

    assigned = ingest.assign_guest(clip_id, "Garth Delikan", actor="test")

    assert assigned["guest"] == "Garth Delikan"
    assert assigned["schedule"]["status"] in {"scheduled", "archive"}
    with __import__("guest_database_manager.db_connection", fromlist=["connect_database"]).connect_database(temp_db.db_path) as conn:
        row = conn.execute("SELECT review_status, episode_id FROM social_clips WHERE id=?", (clip_id,)).fetchone()
    assert row[0] == "ok"
    assert row[1] is not None


def test_assign_rejects_unknown_guest(temp_db):
    ingest = SocialIngest(temp_db.db_path)
    ingest.ingest([_clip("ZZ - Other.mp4", "hash-assign-2")], actor="test")
    with pytest.raises(Exception):
        ingest.assign_guest(1, "Nobody Real")


def test_active_set_archives_clips_outside_the_shorts_folder(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    first = ingest.ingest([_clip("GD - Keep.mp4", "hash-keep")], actor="test")
    second = ingest.ingest([_clip("GD - Drop.mp4", "hash-drop")], actor="test")
    dropped_id = second["results"][0]["clip_id"]

    archived = ingest.sync_active_set(["hash-keep"])

    assert archived == 1
    from guest_database_manager.db_connection import connect_database
    with connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            "SELECT review_status FROM social_clips WHERE id=?", (dropped_id,)
        ).fetchone()
        posts = conn.execute(
            "SELECT COUNT(*) FROM social_clip_posts WHERE clip_id=? AND status='scheduled'",
            (dropped_id,),
        ).fetchone()[0]
    assert row[0] == "archive"
    assert posts == 0
    assert first["results"][0]["clip_id"] != dropped_id


def test_archived_clip_is_not_rescheduled(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    result = ingest.ingest([_clip("GD - Parked.mp4", "hash-parked")], actor="test")
    clip_id = result["results"][0]["clip_id"]
    ingest.sync_active_set([])

    again = ingest.schedule_clip(clip_id, actor="test")

    assert again["status"] == "archive"


def test_two_minute_clip_is_accepted_and_trimmed_per_platform(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest([_clip("GD - Longer.mp4", "hash-longer", duration=125.0)], actor="test")

    assert result["accepted"] == 1
    assert result["results"][0]["schedule"]["status"] == "scheduled"


def test_ingest_rejects_beyond_three_minutes(temp_db):
    _episode(temp_db)
    ingest = SocialIngest(temp_db.db_path)

    result = ingest.ingest([_clip("GD - Too Long.mp4", "hash-too-long", duration=200.0)], actor="test")

    assert result["accepted"] == 0
    assert "3 minutes" in result["results"][0]["reason"]


def test_recent_does_not_list_archived_clips_as_waiting(temp_db):
    _episode(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    ingest.ingest([_clip("ZZ - Unmatched.mp4", "hash-unmatched")], actor="test")
    ingest.sync_active_set([])

    events, held = ingest.recent()

    assert held == []


def test_connecting_a_platform_extends_existing_slots(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    result = ingest.ingest([_clip("GD - Extend.mp4", "hash-extend")], actor="test")
    assert result["results"][0]["schedule"]["status"] == "scheduled"

    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_accounts (platform, account_label, username, credentials_ciphertext, status)
               VALUES ('youtube', 'Test YouTube', 'chan', 'cipher', 'connected')"""
        )
        conn.commit()

    created = ingest.extend_platforms()

    assert created == 1
    with connect_database(temp_db.db_path) as conn:
        platforms = {row[0] for row in conn.execute(
            "SELECT platform FROM social_clip_posts WHERE status='scheduled'"
        ).fetchall()}
    assert platforms == {"bluesky", "youtube"}


def test_dedupe_counts_clips_not_platform_posts(temp_db):
    _episode(temp_db)
    _bluesky_account(temp_db)
    ingest = SocialIngest(temp_db.db_path)
    ingest.ingest([_clip("GD - One.mp4", "hash-dedupe-1")], actor="test")
    ingest.ingest([_clip("GD - Two.mp4", "hash-dedupe-2")], actor="test")

    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute("SELECT clip_id, platform, text, scheduled_for FROM social_clip_posts").fetchall()
        # Put both clips on the same day for two platforms each.
        conn.execute("UPDATE social_clip_posts SET scheduled_for='2026-12-20T09:00:00+00:00'")
        for row in rows:
            conn.execute(
                """INSERT INTO social_clip_posts (clip_id, platform, text, scheduled_for, status, idempotency_key)
                   VALUES (?, 'youtube', ?, '2026-12-20T09:00:00+00:00', 'scheduled', ?)""",
                (row["clip_id"], row["text"], f"yt-{row['clip_id']}"),
            )
        conn.commit()

    cancelled = ingest.dedupe_days()

    assert cancelled == 0
    with connect_database(temp_db.db_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM social_clip_posts WHERE status='scheduled'"
        ).fetchone()[0] == 4


def test_handoff_platforms_are_gated_by_configuration(monkeypatch):
    monkeypatch.delenv("MAKE_HANDOFF_ENABLED", raising=False)
    assert SocialIngest.handoff_platforms() == set()

    monkeypatch.setenv("MAKE_HANDOFF_ENABLED", "true")
    monkeypatch.setenv("MAKE_HANDOFF_PLATFORMS", "facebook,instagram")
    assert SocialIngest.handoff_platforms() == {"facebook", "instagram"}


def test_buffer_channels_are_scheduled_for_clips(temp_db, monkeypatch):
    from guest_database_manager.buffer_social import BufferPublisher
    from guest_database_manager.db_connection import connect_database

    _episode(temp_db)
    monkeypatch.setenv("BUFFER_API_KEY", "test-key")
    monkeypatch.setattr(BufferPublisher, "enabled", staticmethod(lambda: True))
    monkeypatch.setattr(
        BufferPublisher,
        "channel_platforms",
        lambda self: {"x": {"id": "chan-x"}, "tiktok": {"id": "chan-tt"}},
    )
    ingest = SocialIngest(temp_db.db_path)
    result = ingest.ingest([_clip("GD - On X.mp4", "hash-x-buffer")], actor="test")
    assert result["results"][0]["schedule"]["status"] == "scheduled"
    with connect_database(temp_db.db_path) as conn:
        platforms = {
            row[0] for row in conn.execute(
                "SELECT platform FROM social_clip_posts WHERE status='scheduled'"
            ).fetchall()
        }
    assert {"x", "tiktok"} <= platforms
