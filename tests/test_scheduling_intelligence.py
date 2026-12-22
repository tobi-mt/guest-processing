"""Confidence-aware scheduling model and Social Studio timing integration."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from threading import Thread
from unittest.mock import patch

import requests

from guest_database_manager.db_connection import connect_database
from guest_database_manager.growth_loops import GrowthLoops
from guest_database_manager.scheduling_intelligence import choose_best_slot
from guest_database_manager.social_studio import SocialStudio


def test_choose_best_slot_uses_prior_when_evidence_is_thin_or_noisy(temp_db):
    day = date(2026, 12, 15)  # Tuesday
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('bluesky', ?, 6, 1.0, 1.9, 2)""",
            (day.weekday(),),
        )
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('bluesky', ?, 8, 1.0, 0.215, 12)""",
            (day.weekday(),),
        )
        conn.commit()
        choice = choose_best_slot(conn, "bluesky", day)
    assert choice["source"] == "prior"
    assert choice["confidence"] == "prior"
    assert choice["hour"] == 10  # highest-weighted bluesky prior


def test_choose_best_slot_shrinks_measured_slots_and_prefers_strong_evidence(temp_db):
    day = date(2026, 12, 15)
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('bluesky', ?, 6, 1.0, 1.9, 5)""",
            (day.weekday(),),
        )
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('bluesky', ?, 8, 1.0, 0.9, 3)""",
            (day.weekday(),),
        )
        conn.commit()
        choice = choose_best_slot(conn, "bluesky", day)
    assert choice["hour"] == 6
    assert choice["source"] == "weekday_learned"
    assert choice["confidence"] == "low"
    assert choice["smoothed_score"] < choice["learned_score"]


def test_choose_best_slot_falls_back_to_pooled_platform_evidence(temp_db):
    day = date(2026, 12, 15)
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('youtube', 0, 10, 1.0, 0.82, 4)"""
        )
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('youtube', 2, 10, 1.0, 0.74, 4)"""
        )
        conn.commit()
        choice = choose_best_slot(conn, "youtube", day)
    assert choice["source"] == "platform_learned"
    assert choice["hour"] == 10
    assert choice["samples"] == 8


def test_social_studio_release_window_uses_shared_learned_and_prior_slots(temp_db):
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Garth Delikan",
            "episode_title": "Soulful Conversation with Garth Delikan",
            "release_date": "2026-12-15",
            "release_status": "scheduled",
        }
    )
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": f"GD - Topic {index}.mp4",
            "initials": "GD", "guest_name": "Garth Delikan",
            "episode_id": episode_id, "topic": f"Topic {index}",
            "duration_seconds": 45, "bundle_upload_id": f"upload_{index}",
        } for index in range(1, 8)],
        actor="test",
    )
    tuesday = date(2026, 12, 15).weekday()
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('bluesky', ?, 6, 1.0, 1.85, 6)""",
            (tuesday,),
        )
        conn.commit()
    result = studio.schedule_release_window(
        guest_name="Garth Delikan",
        platforms=["bluesky", "linkedin"],
        actor="test",
    )
    assert result["clips_scheduled"] == 7
    assert len(result["timing_plan"]) == 14
    bluesky_plan = next(
        item for item in result["timing_plan"] if item["platform"] == "bluesky" and item["date"] == "2026-12-15"
    )
    assert bluesky_plan["source"] == "weekday_learned"
    assert bluesky_plan["local_hour"] == 6
    assert bluesky_plan["scheduled_for"].startswith("2026-12-15T05:00:00")
    linkedin_plan = next(
        item for item in result["timing_plan"] if item["platform"] == "linkedin"
    )
    assert linkedin_plan["source"] == "prior"
    with connect_database(temp_db.db_path) as conn:
        scheduled = {
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT substr(scheduled_for, 1, 16) FROM social_clip_posts WHERE status='scheduled'"
            ).fetchall()
        }
    assert len(scheduled) > 1  # platform-specific timing, not a flat 09:00 UTC slot


def test_retime_pending_slots_moves_future_posts_and_keeps_past_posts(temp_db):
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Garth Delikan",
            "episode_title": "Soulful Conversation with Garth Delikan",
            "release_date": "2026-12-20",
            "release_status": "scheduled",
        }
    )
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Timing.mp4", "initials": "GD",
            "guest_name": "Garth Delikan", "episode_id": episode_id,
            "topic": "Timing", "duration_seconds": 45,
            "bundle_upload_id": "upload_timing",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    future = (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=3, minute=0, second=0, microsecond=0)
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    with connect_database(temp_db.db_path) as conn:
        for index, platform in enumerate(("bluesky", "linkedin")):
            conn.execute(
                """INSERT INTO social_clip_posts
                   (clip_id, platform, text, scheduled_for, status, idempotency_key)
                   VALUES (?, ?, 'Caption', ?, 'scheduled', ?)""",
                (clip_id, platform, (future - timedelta(days=index * 2)).isoformat(), f"timing-{platform}"),
            )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key)
               VALUES (?, 'threads', 'Past', ?, 'scheduled', 'timing-past')""",
            (clip_id, past.isoformat()),
        )
        conn.commit()
    result = studio.retime_pending_slots()
    assert result["checked"] == 2
    assert result["updated"] == 2
    with connect_database(temp_db.db_path) as conn:
        past_row = conn.execute(
            "SELECT scheduled_for FROM social_clip_posts WHERE idempotency_key='timing-past'"
        ).fetchone()
    assert past_row[0] == past.isoformat()


def test_metrics_refresh_learns_each_post_once_across_daily_refreshes(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Garth Delikan",
            "episode_title": "Timeline Conversation",
            "release_date": "2026-12-15",
            "release_status": "released",
        }
    )
    service.social_studio.import_clips(
        [{
            "source_filename": "GD - Once.mp4", "initials": "GD",
            "guest_name": "Garth Delikan", "episode_id": episode_id,
            "topic": "Once", "duration_seconds": 45,
            "bundle_upload_id": "upload_once",
        }],
        actor="test",
    )
    clip_id = service.social_studio.library()["clips"][0]["id"]
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_accounts
               (platform, account_label, username, credentials_ciphertext, status)
               VALUES ('bluesky', 'Test Bluesky', 'test.bsky.social', 'cipher', 'connected')"""
        )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key,
                provider_post_id, sent_at)
               VALUES (?, 'bluesky', 'Caption', '2026-12-15T09:00:00+00:00', 'posted',
                       'metrics-once', 'at://did:plc:x/app.bsky.feed.post/1',
                       datetime('now', '-2 days'))""",
            (clip_id,),
        )
        conn.commit()

    class FakeBluesky:
        def __init__(self, credentials):
            self.credentials = credentials

        def metrics(self, provider_id):
            return {"likes": 10, "reposts": 2, "replies": 1, "quotes": 0}

    monkeypatch.setattr("guest_database_manager.web_interface.BlueskyPublisher", FakeBluesky)
    monkeypatch.setattr(service.social_accounts, "credentials", lambda account_id: {"identifier": "x", "app_password": "y"})

    assert service._refresh_social_metrics() == 1
    with connect_database(temp_db.db_path) as conn:
        first_post = conn.execute(
            "SELECT slot_learned_at FROM social_clip_posts WHERE idempotency_key='metrics-once'"
        ).fetchone()
        assert first_post[0] is not None
        assert conn.execute("SELECT COALESCE(SUM(samples), 0) FROM social_time_slots").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM growth_signals WHERE domain='social' AND entity_type='social_post'"
        ).fetchone()[0] == 1
        # Simulate the next day's metrics refresh for the same post.
        conn.execute(
            "UPDATE social_clip_posts SET metrics_at=datetime('now', '-2 days') WHERE idempotency_key='metrics-once'"
        )
        conn.commit()

    assert service._refresh_social_metrics() == 1
    with connect_database(temp_db.db_path) as conn:
        assert conn.execute("SELECT COALESCE(SUM(samples), 0) FROM social_time_slots").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM growth_signals WHERE domain='social' AND entity_type='social_post'"
        ).fetchone()[0] == 1


def test_posts_needing_metrics_ignores_archival_posts_and_prioritizes_unlearned(temp_db):
    episode_id, _ = temp_db.upsert_episode(
        {"guest_name": "Garth Delikan", "episode_title": "Timeline", "release_date": "2026-12-15", "release_status": "released"}
    )
    studio = SocialStudio(temp_db.db_path)
    studio.import_clips(
        [{
            "source_filename": "GD - Metrics.mp4", "initials": "GD",
            "guest_name": "Garth Delikan", "episode_id": episode_id,
            "topic": "Metrics", "duration_seconds": 45, "bundle_upload_id": "upload_metrics",
        }],
        actor="test",
    )
    clip_id = studio.library()["clips"][0]["id"]
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key,
                provider_post_id, sent_at, metrics_at, slot_learned_at)
               VALUES (?, 'bluesky', 'Old', '2026-11-01T09:00:00+00:00', 'posted', 'old-metrics',
                       'at://old', datetime('now', '-20 days'), NULL, NULL)""",
            (clip_id,),
        )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key,
                provider_post_id, sent_at, metrics_at, slot_learned_at)
               VALUES (?, 'bluesky', 'New', '2026-12-10T09:00:00+00:00', 'posted', 'new-metrics',
                       'at://new', datetime('now', '-2 days'), datetime('now', '-2 days'),
                       datetime('now', '-2 days'))""",
            (clip_id,),
        )
        conn.commit()
    pending = studio.posts_needing_metrics()
    assert [row["provider_post_id"] for row in pending] == ["at://new"]


def test_growth_social_timing_deduplicates_repeated_entity_measurements(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    for value in (0.4, 0.5, 0.6, 1.9):
        loops.record_signal(
            domain="social", entity_type="social_post", entity_id=42, metric="score",
            value=value, arm="bluesky|1|10", source="bluesky", meta={"measured": True},
        )
    result = loops.run_cycle()
    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["slots_updated"] == 0
    with connect_database(temp_db.db_path) as conn:
        sample_count = conn.execute(
            "SELECT COUNT(*) FROM social_time_slots WHERE platform='bluesky' AND weekday=1 AND hour=10"
        ).fetchone()[0]
    assert sample_count == 0


@contextmanager
def _running_server(db_path):
    from guest_database_manager.web_interface import create_web_server

    with patch("socket.getfqdn", return_value="localhost"):
        server = create_web_server(host="127.0.0.1", port=0, db_path=db_path)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_social_timing_api_reports_model_provenance(monkeypatch, temp_db):
    from guest_database_manager.web_interface import (
        DASHBOARD_PASSWORD_ENV_VAR,
        DASHBOARD_ROLE_ENV_VAR,
        DASHBOARD_SESSION_SECRET_ENV_VAR,
        DASHBOARD_USERNAME_ENV_VAR,
    )

    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "timing-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "timing-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    with _running_server(temp_db.db_path) as base_url:
        assert requests.get(f"{base_url}/api/social/timing", timeout=5).status_code == 401
        session = requests.Session()
        assert session.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "timing-tester", "password": "local-password"},
            timeout=10,
        ).status_code == 200
        response = session.get(f"{base_url}/api/social/timing", timeout=5)
        assert response.status_code == 200
        payload = response.json()
        assert payload["min_independent_samples"] == 3
        assert payload["timezone"]
        assert {item["platform"] for item in payload["platforms"]} >= {"bluesky", "youtube", "instagram"}
        assert all(item["source"] in {"weekday_learned", "platform_learned", "prior"} for item in payload["platforms"])
        assert all("week_ahead" in item for item in payload["platforms"])
