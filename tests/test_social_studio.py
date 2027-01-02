from datetime import date, datetime, timedelta, timezone

import pytest

from guest_database_manager.social_studio import SocialStudio, SocialStudioError


def _episode(temp_db):
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Garth Delikan",
            "episode_title": "Soulful Conversation with Garth Delikan",
            "release_date": "2026-12-15",
            "release_status": "scheduled",
        }
    )
    return episode_id


def test_release_window_runs_through_the_following_monday():
    window = SocialStudio.release_window(date(2026, 12, 15))
    assert window == [
        date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 17),
        date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 20),
        date(2026, 12, 21),
    ]
    assert SocialStudio.release_window(date(2026, 12, 14))[-1] == date(2026, 12, 21)


def test_social_studio_schedules_one_clip_per_day_for_release_window(temp_db):
    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    clips = [
        {
            "source_filename": f"GD - Topic {index}.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": f"Topic {index}",
            "duration_seconds": 45,
            "bundle_upload_id": f"upload_{index}",
        }
        for index in range(1, 8)
    ]
    studio.import_clips(clips, actor="test")

    result = studio.schedule_release_window(
        guest_name="Garth Delikan",
        platforms=["instagram", "linkedin", "youtube", "facebook", "threads", "bluesky", "tiktok"],
        actor="test",
    )

    assert result["clips_scheduled"] == 7
    assert result["window"][0] == "2026-12-15"
    assert result["window"][-1] == "2026-12-21"
    library = studio.library()
    assert library["stats"]["scheduled"] == 49
    instagram = next(row for row in library["queue"] if row["platform"] == "instagram")
    assert "http" not in instagram["text"]
    assert "link in bio" in instagram["text"].lower()
    linkedin = next(row for row in library["queue"] if row["platform"] == "linkedin")
    assert f"/l/{episode_id}/linkedin" in linkedin["text"]


def test_social_studio_rejects_long_clips_and_missing_media(temp_db):
    _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [
            {
                "source_filename": "GD - Long.mp4",
                "initials": "GD",
                "guest_name": "Garth Delikan",
                "topic": "Long topic",
                "duration_seconds": 180,
                "bundle_upload_id": "upload_long",
            },
            {
                "source_filename": "GD - Local.mp4",
                "initials": "GD",
                "guest_name": "Garth Delikan",
                "topic": "Local topic",
                "duration_seconds": 40,
                "bundle_upload_id": "",
            },
        ],
        actor="test",
    )
    clips = {clip["source_filename"]: clip for clip in studio.library()["clips"]}
    assert clips["GD - Long.mp4"]["duration_seconds"] == 180
    assert clips["GD - Local.mp4"]["status"] == "local"

    try:
        studio.schedule_clip(
            99999, platforms=["instagram"], scheduled_for=datetime.now(timezone.utc), actor="test"
        )
    except Exception as exc:
        assert "not found" in str(exc).lower()
    else:
        raise AssertionError("missing clip should fail")


def test_trim_target_only_cuts_for_stricter_platforms():
    from guest_database_manager.social_studio import trim_target

    assert trim_target(92.6, "facebook") == 88.0
    assert trim_target(92.6, "instagram") is None
    assert trim_target(45.0, "facebook") is None
    assert trim_target(600.0, "tiktok") is None


def test_scheduling_records_a_trim_for_facebook_only(temp_db):
    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Longish.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Longish",
            "duration_seconds": 92.6,
            "bundle_upload_id": "upload_long",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]

    studio.schedule_clip(
        clip_id,
        platforms=["facebook", "instagram"],
        scheduled_for=datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc),
        actor="test",
    )

    with __import__("guest_database_manager.db_connection", fromlist=["connect_database"]).connect_database(temp_db.db_path) as conn:
        rows = dict(conn.execute(
            "SELECT platform, trim_to_seconds FROM social_clip_posts WHERE clip_id=?", (clip_id,)
        ).fetchall())
    assert rows["facebook"] == 88.0
    assert rows["instagram"] is None


def test_mark_handed_off_parks_the_post(temp_db):
    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Handoff.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Handoff",
            "duration_seconds": 45,
            "bundle_upload_id": "upload_handoff",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    studio.schedule_clip(
        clip_id, platforms=["facebook"],
        scheduled_for=datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc), actor="test",
    )
    post_id = studio.library()["queue"][0]["id"]

    studio.mark_handed_off(post_id, reference="make:123")

    with __import__("guest_database_manager.db_connection", fromlist=["connect_database"]).connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            "SELECT status, provider_post_id, handed_off_at FROM social_clip_posts WHERE id=?",
            (post_id,),
        ).fetchone()
    assert row[0] == "handed_off"
    assert row[1] == "make:123"
    assert row[2]


def test_completed_clips_lists_only_fully_published_clips(temp_db):
    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [
            {"source_filename": "GD - Done.mp4", "initials": "GD", "guest_name": "Garth Delikan",
             "episode_id": episode_id, "topic": "Done", "duration_seconds": 40, "bundle_upload_id": "u1"},
            {"source_filename": "GD - Pending.mp4", "initials": "GD", "guest_name": "Garth Delikan",
             "episode_id": episode_id, "topic": "Pending", "duration_seconds": 40, "bundle_upload_id": "u2"},
        ],
        actor="test",
    )
    clips = {clip["source_filename"]: clip["id"] for clip in studio.library()["clips"]}
    studio.schedule_clip(clips["GD - Done.mp4"], platforms=["bluesky", "facebook"],
                         scheduled_for=datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc), actor="test")
    studio.schedule_clip(clips["GD - Pending.mp4"], platforms=["bluesky"],
                         scheduled_for=datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc), actor="test")

    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            "UPDATE social_clip_posts SET status='posted' WHERE clip_id=?", (clips["GD - Done.mp4"],)
        )
        conn.execute(
            "UPDATE social_clip_posts SET status='scheduled' WHERE clip_id=?", (clips["GD - Pending.mp4"],)
        )
        conn.commit()

    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_clip_posts (clip_id, platform, text, scheduled_for, status, idempotency_key)
               VALUES (?, 'bluesky', 'old', '2026-12-01T09:00:00+00:00', 'cancelled', 'cancelled-extra')""",
            (clips["GD - Done.mp4"],),
        )
        conn.commit()

    completed = studio.completed_clips()

    assert [row["source_filename"] for row in completed] == ["GD - Done.mp4"]


def test_linkedin_hold_release_and_requeue_failed_post(temp_db):
    from guest_database_manager.db_connection import connect_database

    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Hold.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Hold topic",
            "duration_seconds": 40,
            "bundle_upload_id": "u_hold",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    studio.schedule_clip(
        clip_id, platforms=["linkedin"],
        scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=1), actor="test",
    )
    claimed = studio.claim_due_posts(limit=5)
    assert len(claimed) == 1
    post_id = int(claimed[0]["id"])
    with connect_database(temp_db.db_path) as conn:
        assert conn.execute(
            "SELECT attempts FROM social_clip_posts WHERE id=?", (post_id,)
        ).fetchone()[0] == 1

    studio.hold_post(
        post_id,
        error="Holding LinkedIn post until LinkedIn is connected in Social Studio.",
        retry_minutes=60,
    )
    with connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            "SELECT status, attempts, last_error, next_attempt_at FROM social_clip_posts WHERE id=?",
            (post_id,),
        ).fetchone()
    assert row[0] == "scheduled"
    assert row[1] == 0
    assert row[2].startswith("Holding LinkedIn")
    assert row[3]
    held_clip = next(item for item in studio.library()["clips"] if int(item["id"]) == int(clip_id))
    assert held_clip["scheduled_count"] == 1
    assert held_clip["held_count"] == 1
    assert held_clip["next_post_at"] is None

    assert studio.release_holds("linkedin") == 1
    with connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            "SELECT last_error, next_attempt_at, scheduled_for FROM social_clip_posts WHERE id=?",
            (post_id,),
        ).fetchone()
    assert row[0] == ""
    assert row[1] is None
    assert datetime.fromisoformat(row[2]) > datetime.now(timezone.utc)

    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            "UPDATE social_clip_posts SET status='failed', attempts=3, last_error='old failure' WHERE id=?",
            (post_id,),
        )
        conn.commit()
    requeued = studio.requeue_failed_post(post_id, actor="tester")
    assert requeued["status"] == "scheduled"
    assert requeued["platform"] == "linkedin"
    with connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            "SELECT status, attempts, last_error, provider_post_id, provider_permalink FROM social_clip_posts WHERE id=?",
            (post_id,),
        ).fetchone()
        audits = conn.execute(
            "SELECT event_type FROM audit_events WHERE entity_type='social_clip_post' AND entity_id=?",
            (str(post_id),),
        ).fetchall()
    assert tuple(row) == ("scheduled", 0, "", "", "")
    assert [audit[0] for audit in audits] == ["hold_rescheduled", "requeued"]
    with pytest.raises(SocialStudioError, match="Only failed posts"):
        studio.requeue_failed_post(post_id, actor="tester")


def test_release_holds_reschedules_expired_posts_to_next_open_learned_slot(temp_db):
    from guest_database_manager.db_connection import connect_database
    from guest_database_manager.scheduling_intelligence import (
        audience_timezone,
        choose_best_slot,
        to_utc,
    )

    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Held slots.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Held slots",
            "duration_seconds": 40,
            "bundle_upload_id": "u_held_slots",
        }],
        actor="test",
    )
    clip_id = int(studio.library()["clips"][0]["id"])
    now = datetime.now(timezone.utc)
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        local_tz = audience_timezone(conn)
        occupied_day = (now.astimezone(local_tz).date() + timedelta(days=1)).isoformat()
        occupied_slot = to_utc(
            date.fromisoformat(occupied_day),
            int(choose_best_slot(conn, "x", date.fromisoformat(occupied_day))["hour"]),
            offset_minutes=7,
            tz=local_tz,
        )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key)
               VALUES (?, 'x', 'Existing occupied slot', ?, 'scheduled', 'existing-x-day')""",
            (clip_id, occupied_slot.isoformat()),
        )
        conn.commit()
    studio.schedule_clip(
        clip_id, platforms=["x"],
        scheduled_for=now - timedelta(hours=2), actor="test",
    )
    with connect_database(temp_db.db_path) as conn:
        held_id = int(conn.execute(
            "SELECT id FROM social_clip_posts WHERE idempotency_key LIKE 'clip:%:x:%' AND idempotency_key != 'existing-x-day' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0])
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            "UPDATE social_clip_posts SET status='sending', attempts=1 WHERE id=?",
            (held_id,),
        )
        conn.commit()
    studio.hold_post(
        held_id,
        error="Holding X post until the X channel is connected in Buffer.",
    )
    assert studio.release_holds("x") == 1
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        row = conn.execute(
            "SELECT status, scheduled_for, last_error, next_attempt_at, idempotency_key "
            "FROM social_clip_posts WHERE id=?",
            (held_id,),
        ).fetchone()
        audit = conn.execute(
            "SELECT after_json FROM audit_events WHERE entity_type='social_clip_post' "
            "AND entity_id=? AND event_type='hold_rescheduled'",
            (str(held_id),),
        ).fetchone()
    assert row["status"] == "scheduled"
    assert row["last_error"] == ""
    assert row["next_attempt_at"] is None
    rescheduled = datetime.fromisoformat(row["scheduled_for"])
    assert rescheduled > now + timedelta(minutes=10)
    assert ":held-rescheduled:" in row["idempotency_key"]
    assert rescheduled.astimezone(local_tz).date().isoformat() != occupied_day
    assert audit is not None
    assert "slot_source" in audit["after_json"]


def test_release_holds_keeps_future_held_slot_unchanged(temp_db):
    from guest_database_manager.db_connection import connect_database

    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Future held.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Future held",
            "duration_seconds": 40,
            "bundle_upload_id": "u_future_held",
        }],
        actor="test",
    )
    clip_id = int(studio.library()["clips"][0]["id"])
    future_slot = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
        minute=7, second=0, microsecond=0
    )
    studio.schedule_clip(clip_id, platforms=["tiktok"], scheduled_for=future_slot, actor="test")
    with connect_database(temp_db.db_path) as conn:
        post_id = int(conn.execute(
            "SELECT id FROM social_clip_posts WHERE clip_id=? AND platform='tiktok'",
            (clip_id,),
        ).fetchone()[0])
        conn.execute(
            "UPDATE social_clip_posts SET status='sending', attempts=1 WHERE id=?",
            (post_id,),
        )
        conn.commit()
    studio.hold_post(
        post_id,
        error="Holding TIKTOK post until the TIKTOK channel is connected in Buffer.",
    )
    assert studio.release_holds("tiktok") == 1
    with connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            "SELECT scheduled_for, last_error, next_attempt_at FROM social_clip_posts WHERE id=?",
            (post_id,),
        ).fetchone()
    assert datetime.fromisoformat(row[0]) == future_slot
    assert row[1] == "" and row[2] is None


def test_requeue_failed_posts_dedupes_and_reschedules_future_learned_slots(temp_db):
    from guest_database_manager.db_connection import connect_database

    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips([
        {
            "source_filename": f"GD - Topic {index}.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": f"Topic {index}",
            "duration_seconds": 45,
            "bundle_upload_id": f"upload_{index}",
        }
        for index in range(1, 4)
    ], actor="test")
    clips = [int(item["id"]) for item in studio.library()["clips"]]
    now = datetime.now(timezone.utc)
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, attempts, last_error,
                idempotency_key, created_at)
               VALUES (?, 'youtube', 'Failed clip 1 older', ?, 'failed', 4,
                       'The YouTube connection needs to be reauthorized.',
                       'failed-yt-1-old', ?)""",
            (
                clips[0], (now - timedelta(days=3)).isoformat(),
                (now - timedelta(days=4)).strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, attempts, last_error,
                idempotency_key, created_at)
               VALUES (?, 'youtube', 'Failed clip 1 newer', ?, 'failed', 4,
                       'The YouTube connection needs to be reauthorized.',
                       'failed-yt-1-new', ?)""",
            (
                clips[0], (now - timedelta(days=2)).isoformat(),
                (now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, attempts, last_error,
                idempotency_key, created_at)
               VALUES (?, 'youtube', 'Failed clip 2', ?, 'failed', 4,
                       'The YouTube connection needs to be reauthorized.',
                       'failed-yt-2', ?)""",
            (
                clips[1], (now - timedelta(days=1)).isoformat(),
                (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, attempts, idempotency_key)
               VALUES (?, 'youtube', 'Already scheduled', ?, 'scheduled', 0, 'scheduled-yt-3')""",
            (clips[2], (now + timedelta(days=1)).replace(hour=21, minute=7, second=0, microsecond=0).isoformat()),
        )
        conn.commit()
    result = studio.requeue_failed_posts(actor="tester", platforms=["youtube"])
    assert result["counts"] == {"requeued": 2, "cancelled": 1, "skipped": 0}
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = [dict(row) for row in conn.execute(
            "SELECT id, clip_id, status, attempts, last_error, scheduled_for, idempotency_key "
            "FROM social_clip_posts ORDER BY id"
        ).fetchall()]
    failed = [row for row in rows if row["status"] == "failed"]
    assert failed == []
    cancelled = [row for row in rows if row["status"] == "cancelled"]
    assert len(cancelled) == 1 and cancelled[0]["idempotency_key"] == "failed-yt-1-old"
    requeued = [row for row in rows if row["status"] == "scheduled" and ":requeued:" in row["idempotency_key"]]
    assert len(requeued) == 2
    assert all(row["attempts"] == 0 and row["last_error"] == "" for row in requeued)
    assert all(datetime.fromisoformat(row["scheduled_for"]) > now for row in requeued)
    scheduled_days = {row["scheduled_for"][:10] for row in requeued}
    existing = next(row for row in rows if row["idempotency_key"] == "scheduled-yt-3")
    assert existing["scheduled_for"] == (now + timedelta(days=1)).replace(
        hour=21, minute=7, second=0, microsecond=0
    ).isoformat()
    assert len(scheduled_days) == 2
    with connect_database(temp_db.db_path) as conn:
        audits = conn.execute(
            "SELECT event_type, COUNT(*) FROM audit_events WHERE entity_type='social_clip_post' "
            "GROUP BY event_type"
        ).fetchall()
    assert dict(audits) == {"cancelled_duplicate": 1, "requeued": 2}
    library = studio.library()
    counts = {int(item["id"]): int(item.get("scheduled_count") or 0) for item in library["clips"]}
    assert counts[clips[0]] == 1 and counts[clips[1]] == 1 and counts[clips[2]] == 1


def test_schedule_assigns_a_copy_experiment_arm(temp_db):
    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Arm.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Arm topic",
            "duration_seconds": 40,
            "bundle_upload_id": "u_arm",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    studio.schedule_clip(
        clip_id, platforms=["instagram", "bluesky"],
        scheduled_for=datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc), actor="test",
    )

    with __import__("guest_database_manager.db_connection", fromlist=["connect_database"]).connect_database(temp_db.db_path) as conn:
        rows = {row[0]: (row[1], row[2]) for row in conn.execute(
            "SELECT platform, experiment_arm, text FROM social_clip_posts WHERE clip_id=?", (clip_id,)
        ).fetchall()}
    assert rows["bluesky"][0] == "default"
    assert rows["instagram"][0] in {"short_cta", "long_cta"}
    assert "link in bio" in rows["instagram"][1].lower()


def test_refresh_public_links_rewrites_only_unpublished_clip_captions(temp_db, monkeypatch):
    from guest_database_manager.db_connection import connect_database

    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Links.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Link topic",
            "duration_seconds": 40,
            "bundle_upload_id": "u_links",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    studio.schedule_clip(
        clip_id, platforms=["threads"],
        scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1), actor="test",
    )
    old = f"https://guest-processing-production.up.railway.app/l/{episode_id}/threads"
    new = f"https://go.mirrortalkpodcast.com/l/{episode_id}/threads"
    with connect_database(temp_db.db_path) as conn:
        scheduled_id = conn.execute(
            "SELECT id FROM social_clip_posts WHERE clip_id=? AND platform='threads'",
            (clip_id,),
        ).fetchone()[0]
        conn.execute(
            "UPDATE social_clip_posts SET text=? WHERE id=?",
            (f"Listen: {old}\n\n#MirrorTalk", scheduled_id),
        )
        failed_id = conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, attempts, idempotency_key)
               VALUES (?, 'threads', ?, '2026-12-22T00:00:00+00:00', 'failed', 3, 'links-failed')""",
            (clip_id, f"Listen: {old}"),
        ).lastrowid
        posted_id = conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, attempts, idempotency_key)
               VALUES (?, 'threads', ?, '2026-12-21T00:00:00+00:00', 'posted', 1, 'links-posted')""",
            (clip_id, f"Listen: {old}"),
        ).lastrowid
        conn.commit()

    assert studio.refresh_public_links("https://go.mirrortalkpodcast.com/") == 2
    with connect_database(temp_db.db_path) as conn:
        texts = {
            int(row[0]): str(row[1])
            for row in conn.execute(
                "SELECT id, text FROM social_clip_posts WHERE id IN (?, ?, ?)",
                (scheduled_id, failed_id, posted_id),
            ).fetchall()
        }
    assert texts[int(scheduled_id)] == f"Listen: {new}\n\n#MirrorTalk"
    assert texts[int(failed_id)] == f"Listen: {new}"
    assert old in texts[int(posted_id)]
    assert studio.refresh_public_links("https://go.mirrortalkpodcast.com/") == 0

    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.com")
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        clip = dict(conn.execute("SELECT * FROM social_clips WHERE id=?", (clip_id,)).fetchone())
    drafts = studio.clip_drafts(clip)
    assert f"https://go.mirrortalkpodcast.com/l/{episode_id}/threads" in drafts["threads"]
    assert "guest-processing-production.up.railway.app" not in drafts["threads"]


def test_x_clip_schedules_and_publishes_through_buffer(temp_db, monkeypatch):
    from io import BytesIO

    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.com")
    episode_id = _episode(temp_db)
    service = GuestWebService(temp_db.db_path)
    studio = service.social_studio
    studio.import_clips(
        [{
            "source_filename": "GD - On X.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "X clip topic",
            "duration_seconds": 40,
            "bundle_upload_id": "u_x",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    created = studio.schedule_clip(
        clip_id,
        platforms=["x"],
        scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=1),
        actor="test",
        allow_local_media=True,
    )
    assert [row["platform"] for row in created["created"]] == ["x"]
    service.social_media.store(clip_id, BytesIO(b"fake-mp4-video"), expected_bytes=14)
    claimed = studio.claim_due_posts(limit=5)
    assert len(claimed) == 1
    post = claimed[0]

    published = []

    class FakeBuffer:
        def create_post(self, platform, text, **kwargs):
            published.append((platform, text, kwargs))
            return {
                "provider": "buffer",
                "provider_post_id": "buffer-clip-1",
                "provider_permalink": "",
                "provider_status": "SCHEDULED",
            }

    assert service._publish_buffer_clip_post(post, FakeBuffer(), attempts=1) is True
    assert published and published[0][0] == "x"
    caption = published[0][1]
    assert "https://go.mirrortalkpodcast.com/l/" in caption
    assert caption.startswith("“X clip topic” — with Garth Delikan.")
    assert "Listen: https://" in caption
    assert caption.count("Garth Delikan") == 1
    assert len(caption) <= 280
    assert published[0][2]["videos"] == [b"fake-mp4-video"]
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT status, provider, provider_post_id, last_error FROM social_clip_posts WHERE id=?",
            (int(post["id"]),),
        ).fetchone()
    assert tuple(row) == ("posted", "buffer", "buffer-clip-1", "")
    assert not service.social_media.exists(clip_id)


def test_instagram_clip_fans_out_to_both_connected_accounts(temp_db, monkeypatch):
    from io import BytesIO

    from guest_database_manager.social_providers import InstagramPublisher
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "multi-ig-clip-key")
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.com")
    service = GuestWebService(temp_db.db_path)
    for label, ig_id, token in (
        ("@mirrortalk.podcast", "17841400001", "token-one"),
        ("@thereelconvos", "17841400002", "token-two"),
    ):
        service.social_accounts.save(
            platform="instagram", account_label=label, username=ig_id,
            credentials={"ig_user_id": ig_id, "page_id": "page", "page_token": token},
        )
    episode_id = _episode(temp_db)
    studio = service.social_studio
    studio.import_clips(
        [{
            "source_filename": "GD - IG Multi.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Multi account clip",
            "duration_seconds": 40,
            "bundle_upload_id": "u_ig_multi",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    studio.schedule_clip(
        clip_id, platforms=["instagram"],
        scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=1),
        actor="test", allow_local_media=True,
    )
    service.social_media.store(clip_id, BytesIO(b"fake-mp4-video"), expected_bytes=14)
    post = studio.claim_due_posts(limit=5)[0]
    calls = []

    def fake_publish(self, *, video_url, caption):
        calls.append((self.ig_id, video_url, caption))
        return {
            "provider": "instagram",
            "provider_post_id": f"reel-{len(calls)}",
            "provider_permalink": f"https://www.instagram.com/reel/{len(calls)}/",
        }

    monkeypatch.setattr(InstagramPublisher, "publish_reel", fake_publish)
    assert service._publish_first_party_post(post, attempts=1) is True
    assert sorted(call[0] for call in calls) == ["17841400001", "17841400002"]
    assert all(call[1].startswith("https://go.mirrortalkpodcast.com/") for call in calls)
    assert all("link in bio" in call[2].lower() for call in calls)
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT status, provider, provider_post_id FROM social_clip_posts WHERE id=?",
            (int(post["id"]),),
        ).fetchone()
    assert tuple(row) == ("posted", "instagram", "reel-1")
    deliveries = studio.list_post_deliveries(int(post["id"]))
    assert {item["account_label"] for item in deliveries} == {"@mirrortalk.podcast", "@thereelconvos"}
    assert all(item["status"] == "posted" for item in deliveries)
    assert not service.social_media.exists(clip_id)


def test_instagram_clip_partial_failure_retries_only_the_failed_account(temp_db, monkeypatch):
    from io import BytesIO

    from guest_database_manager.social_providers import InstagramPublisher, PublisherError
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "multi-ig-retry-key")
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.com")
    service = GuestWebService(temp_db.db_path)
    for label, ig_id, token in (
        ("@mirrortalk.podcast", "17841400001", "token-one"),
        ("@thereelconvos", "17841400002", "token-two"),
    ):
        service.social_accounts.save(
            platform="instagram", account_label=label, username=ig_id,
            credentials={"ig_user_id": ig_id, "page_id": "page", "page_token": token},
        )
    episode_id = _episode(temp_db)
    studio = service.social_studio
    studio.import_clips(
        [{
            "source_filename": "GD - IG Retry.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Retry clip",
            "duration_seconds": 40,
            "bundle_upload_id": "u_ig_retry",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    studio.schedule_clip(
        clip_id, platforms=["instagram"],
        scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=1),
        actor="test", allow_local_media=True,
    )
    service.social_media.store(clip_id, BytesIO(b"fake-mp4-video"), expected_bytes=14)
    post = studio.claim_due_posts(limit=5)[0]
    calls = []
    fail_second = {"enabled": True}

    def fake_publish(self, *, video_url, caption):
        calls.append(self.ig_id)
        if self.ig_id == "17841400002" and fail_second["enabled"]:
            raise PublisherError("Instagram rejected the upload (HTTP 500).")
        return {
            "provider": "instagram",
            "provider_post_id": f"reel-{len(calls)}",
            "provider_permalink": f"https://www.instagram.com/reel/{len(calls)}/",
        }

    monkeypatch.setattr(InstagramPublisher, "publish_reel", fake_publish)
    assert service._publish_first_party_post(post, attempts=1) is True
    assert calls == ["17841400001", "17841400002"]
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT status, provider_post_id FROM social_clip_posts WHERE id=?",
            (int(post["id"]),),
        ).fetchone()
    assert tuple(row) == ("posted", "reel-1")
    deliveries = studio.list_post_deliveries(int(post["id"]))
    by_label = {item["account_label"]: item for item in deliveries}
    assert by_label["@mirrortalk.podcast"]["status"] == "posted"
    assert by_label["@thereelconvos"]["status"] == "failed"
    assert by_label["@thereelconvos"]["attempts"] == 1
    assert service.social_media.exists(clip_id)

    recent_iso = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    with temp_db._connect() as conn:
        conn.execute(
            """UPDATE social_clip_post_deliveries
               SET next_attempt_at=?
               WHERE status='failed'""",
            (recent_iso,),
        )
        conn.commit()
    assert len(studio.due_failed_deliveries()) == 1
    queue_row = next(row for row in studio.library()["queue"] if int(row["id"]) == int(post["id"]))
    failed_delivery = next(item for item in queue_row["deliveries"] if item["status"] == "failed")
    assert failed_delivery["account_label"] == "@thereelconvos"
    queued = studio.retry_delivery(int(post["id"]), account_id=int(failed_delivery["account_id"]))
    assert queued["queued"] == 1
    assert len(studio.due_failed_deliveries()) == 1
    fail_second["enabled"] = False
    calls.clear()
    service._retry_failed_clip_deliveries()
    assert calls == ["17841400002"]
    deliveries = studio.list_post_deliveries(int(post["id"]))
    assert all(item["status"] == "posted" for item in deliveries)
    assert not service.social_media.exists(clip_id)


def test_stale_sending_clip_posts_are_recovered_with_a_bounded_retry(temp_db):
    from guest_database_manager.db_connection import connect_database

    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Stale.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": "Stale clip",
            "duration_seconds": 40,
            "bundle_upload_id": "u_stale",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, attempts,
                idempotency_key, next_attempt_at)
               VALUES (?, 'threads', 'Recover me', '2026-12-23T09:00:00+00:00', 'sending', 1,
                       'stale-1', '2026-12-23T09:15:00+00:00')""",
            (clip_id,),
        )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, attempts,
                idempotency_key, next_attempt_at)
               VALUES (?, 'threads', 'Exhausted', '2026-12-23T09:00:00+00:00', 'sending', 3,
                       'stale-3', '2026-12-23T09:15:00+00:00')""",
            (clip_id,),
        )
        conn.commit()
    assert studio.recover_stale_sending_posts(limit=10) == 2
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = {
            row["idempotency_key"]: dict(row)
            for row in conn.execute(
                "SELECT idempotency_key, status, last_error, next_attempt_at FROM social_clip_posts"
            ).fetchall()
        }
    assert rows["stale-1"]["status"] == "scheduled"
    assert "retrying safely" in rows["stale-1"]["last_error"]
    assert rows["stale-3"]["status"] == "failed"
    assert "interrupted" in rows["stale-3"]["last_error"].lower()
    assert rows["stale-3"]["next_attempt_at"] is None


def test_instagram_clip_main_account_falls_back_to_buffer_when_meta_rejects_publish(temp_db, monkeypatch):
    from io import BytesIO

    from guest_database_manager.social_providers import InstagramPublisher, PublisherError
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "ig-buffer-fallback-key")
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.com")
    service = GuestWebService(temp_db.db_path)
    for label, ig_id, token in (
        ("@mirrortalk.podcast", "17841400001", "token-one"),
        ("@thereelconvos", "17841400002", "token-two"),
    ):
        service.social_accounts.save(
            platform="instagram", account_label=label, username=ig_id,
            credentials={"ig_user_id": ig_id, "page_id": "page", "page_token": token},
        )
    episode_id = _episode(temp_db)
    studio = service.social_studio
    studio.import_clips(
        [{
            "source_filename": "BF - IG Buffer.mp4",
            "initials": "BF",
            "guest_name": "Buffer Fallback Guest",
            "episode_id": episode_id,
            "topic": "Buffer fallback clip",
            "duration_seconds": 40,
            "bundle_upload_id": "u_ig_buffer",
        }],
        actor="test",
    )
    clip_id = int(studio.library()["clips"][0]["id"])
    studio.schedule_clip(
        clip_id, platforms=["instagram"],
        scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=1),
        actor="test", allow_local_media=True,
    )
    service.social_media.store(clip_id, BytesIO(b"fake-mp4-video"), expected_bytes=14)
    post = studio.claim_due_posts(limit=5)[0]
    direct_calls = []

    def fake_publish_reel(self, *, video_url, caption):
        direct_calls.append(self.ig_id)
        if self.ig_id == "17841400001":
            raise PublisherError(
                "Instagram rejected the publish (HTTP 400): Fatal; code -1/2207085. "
                "Verify this Instagram account is linked to its Facebook Page."
            )
        return {
            "provider": "instagram",
            "provider_post_id": "reel-direct-2",
            "provider_permalink": "https://www.instagram.com/reel/reel-direct-2/",
        }

    buffer_calls = []

    class FakeBuffer:
        def create_post(self, platform, caption, **kwargs):
            buffer_calls.append({"platform": platform, "caption": caption, **kwargs})
            return {
                "provider": "buffer",
                "provider_post_id": "buffer-ig-reel-1",
                "provider_permalink": "",
                "provider_status": "SCHEDULED",
                "due_at": "2026-12-25T06:10:00.000Z",
            }

    monkeypatch.setattr(InstagramPublisher, "publish_reel", fake_publish_reel)
    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBuffer())
    assert service._publish_first_party_post(post, attempts=1) is True
    assert sorted(direct_calls) == ["17841400001", "17841400002"]
    assert len(buffer_calls) == 1
    assert buffer_calls[0]["platform"] == "instagram"
    assert buffer_calls[0]["instagram_user_id"] == "17841400001"
    assert buffer_calls[0]["instagram_username"] == "mirrortalk.podcast"
    assert buffer_calls[0]["videos"] == [b"fake-mp4-video"]
    assert "link in bio" in buffer_calls[0]["caption"].lower()
    deliveries = {
        item["account_label"]: item for item in studio.list_post_deliveries(int(post["id"]))
    }
    assert deliveries["@mirrortalk.podcast"]["status"] == "posted"
    assert deliveries["@mirrortalk.podcast"]["provider"] == "buffer"
    assert deliveries["@mirrortalk.podcast"]["provider_post_id"] == "buffer-ig-reel-1"
    assert deliveries["@thereelconvos"]["status"] == "posted"
    assert deliveries["@thereelconvos"]["provider"] == "instagram"
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT status, provider FROM social_clip_posts WHERE id=?",
            (int(post["id"]),),
        ).fetchone()
    assert tuple(row) == ("posted", "buffer")


def test_failed_instagram_delivery_retries_via_buffer_without_retrying_meta(temp_db, monkeypatch):
    from io import BytesIO

    from guest_database_manager.social_providers import InstagramPublisher, PublisherError
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "ig-buffer-retry-key")
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.com")
    service = GuestWebService(temp_db.db_path)
    for label, ig_id, token in (
        ("@mirrortalk.podcast", "17841400001", "token-one"),
        ("@thereelconvos", "17841400002", "token-two"),
    ):
        service.social_accounts.save(
            platform="instagram", account_label=label, username=ig_id,
            credentials={"ig_user_id": ig_id, "page_id": "page", "page_token": token},
        )
    episode_id = _episode(temp_db)
    studio = service.social_studio
    studio.import_clips(
        [{
            "source_filename": "BR - IG Buffer Retry.mp4",
            "initials": "BR",
            "guest_name": "Buffer Retry Guest",
            "episode_id": episode_id,
            "topic": "Buffer retry clip",
            "duration_seconds": 40,
            "bundle_upload_id": "u_ig_buffer_retry",
        }],
        actor="test",
    )
    clip_id = int(studio.library()["clips"][0]["id"])
    studio.schedule_clip(
        clip_id, platforms=["instagram"],
        scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=1),
        actor="test", allow_local_media=True,
    )
    service.social_media.store(clip_id, BytesIO(b"fake-mp4-video"), expected_bytes=14)
    post = studio.claim_due_posts(limit=5)[0]
    direct_calls = []

    def fake_publish_reel(self, *, video_url, caption):
        direct_calls.append(self.ig_id)
        if self.ig_id == "17841400001":
            raise PublisherError("Instagram rejected the publish (HTTP 400): code -1/2207085.")
        return {
            "provider": "instagram",
            "provider_post_id": "reel-direct-retry",
            "provider_permalink": "https://www.instagram.com/reel/reel-direct-retry/",
        }

    monkeypatch.setattr(InstagramPublisher, "publish_reel", fake_publish_reel)
    assert service._publish_first_party_post(post, attempts=1) is True
    failed = next(
        item for item in studio.list_post_deliveries(int(post["id"]))
        if item["account_label"] == "@mirrortalk.podcast"
    )
    assert failed["status"] == "failed"
    assert "2207085" in failed["error"]
    recent_iso = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    with temp_db._connect() as conn:
        conn.execute(
            """UPDATE social_clip_post_deliveries
               SET next_attempt_at=? WHERE id=?""",
            (recent_iso, int(failed["id"])),
        )
        conn.commit()
    buffer_calls = []

    class FakeBuffer:
        def create_post(self, platform, caption, **kwargs):
            buffer_calls.append({"platform": platform, "caption": caption, **kwargs})
            return {
                "provider": "buffer",
                "provider_post_id": "buffer-ig-retry-1",
                "provider_permalink": "",
                "provider_status": "SCHEDULED",
                "due_at": "2026-12-25T16:50:00.000Z",
            }

    direct_calls.clear()
    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBuffer())
    service._retry_failed_clip_deliveries()
    assert direct_calls == []
    assert len(buffer_calls) == 1
    assert buffer_calls[0]["platform"] == "instagram"
    assert buffer_calls[0]["instagram_user_id"] == "17841400001"
    assert buffer_calls[0]["videos"] == [b"fake-mp4-video"]
    updated = next(
        item for item in studio.list_post_deliveries(int(post["id"]))
        if item["account_label"] == "@mirrortalk.podcast"
    )
    assert updated["status"] == "posted"
    assert updated["provider"] == "buffer"
    assert updated["provider_post_id"] == "buffer-ig-retry-1"
    assert not service.social_media.exists(clip_id)


def test_claim_due_posts_reschedules_missed_clip_posts_without_burst(temp_db):
    from guest_database_manager.db_connection import connect_database
    from guest_database_manager.scheduling_intelligence import audience_timezone

    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips([
        {
            "source_filename": f"GD - Missed {index}.mp4",
            "initials": "GD",
            "guest_name": "Garth Delikan",
            "episode_id": episode_id,
            "topic": f"Missed {index}",
            "duration_seconds": 40,
            "bundle_upload_id": f"u_missed_{index}",
        }
        for index in range(1, 4)
    ], actor="test")
    clip_ids = [int(item["id"]) for item in studio.library()["clips"]]
    now = datetime.now(timezone.utc)
    with connect_database(temp_db.db_path) as conn:
        local_tz = audience_timezone(conn)
        for index, platform in enumerate(("x", "x", "x", "tiktok", "tiktok")):
            conn.execute(
                """INSERT INTO social_clip_posts
                   (clip_id, platform, text, scheduled_for, status, idempotency_key)
                   VALUES (?, ?, ?, ?, 'scheduled', ?)""",
                (
                    clip_ids[index % len(clip_ids)], platform,
                    f"Missed {platform} {index}",
                    (now - timedelta(hours=2 + index)).isoformat(),
                    f"missed-{platform}-{index}",
                ),
            )
        conn.commit()
    assert studio.claim_due_posts(limit=10) == []
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = [dict(row) for row in conn.execute(
            """SELECT id, platform, scheduled_for, last_error, next_attempt_at, idempotency_key
               FROM social_clip_posts WHERE idempotency_key LIKE '%:missed-rescheduled:%'
               ORDER BY id"""
        ).fetchall()]
        audits = conn.execute(
            "SELECT COUNT(*) FROM audit_events WHERE event_type='missed_rescheduled'"
        ).fetchone()[0]
        local_tz = audience_timezone(conn)
    assert len(rows) == 5
    assert audits == 5
    per_platform_days = {}
    for row in rows:
        moment = datetime.fromisoformat(row["scheduled_for"])
        assert moment > now + timedelta(minutes=10)
        assert row["last_error"] == ""
        assert row["next_attempt_at"] is None
        assert ":missed-rescheduled:" in row["idempotency_key"]
        per_platform_days.setdefault(row["platform"], set()).add(
            moment.astimezone(local_tz).date().isoformat()
        )
    assert len(per_platform_days["x"]) == 3
    assert len(per_platform_days["tiktok"]) == 2


def test_due_failed_deliveries_only_returns_actionable_retries(temp_db):
    from guest_database_manager.db_connection import connect_database

    episode_id = _episode(temp_db)
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips([{
        "source_filename": "GD - Deliveries.mp4", "initials": "GD",
        "guest_name": "Garth Delikan", "episode_id": episode_id,
        "topic": "Deliveries", "duration_seconds": 40,
        "bundle_upload_id": "u_deliveries",
    }], actor="test")
    clip_id = int(studio.library()["clips"][0]["id"])
    with connect_database(temp_db.db_path) as conn:
        post_id = int(conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key)
               VALUES (?, 'instagram', 'Caption', CURRENT_TIMESTAMP, 'posted', 'posted-deliveries')""",
            (clip_id,),
        ).lastrowid)
        conn.execute(
            """INSERT INTO social_clip_post_deliveries
               (clip_post_id, account_id, platform, account_label, status, error, attempts,
                next_attempt_at)
               VALUES (?, 8, 'instagram', '@mirrortalk.podcast', 'failed',
                       'The staged clip is no longer available; requeue the post to retry.', 1, NULL)""",
            (post_id,),
        )
        conn.execute(
            """INSERT INTO social_clip_post_deliveries
               (clip_post_id, account_id, platform, account_label, status, error, attempts,
                next_attempt_at)
               VALUES (?, 23, 'instagram', '@thereelconvos', 'failed',
                       'Buffer rate limit reached; retry later.', 1, CURRENT_TIMESTAMP)""",
            (post_id,),
        )
        conn.commit()
    due = studio.due_failed_deliveries(limit=10)
    assert len(due) == 1
    assert int(due[0]["account_id"]) == 23
