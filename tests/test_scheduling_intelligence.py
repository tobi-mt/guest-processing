"""Confidence-aware scheduling model and Social Studio timing integration."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from threading import Thread
from unittest.mock import patch

import requests

from guest_database_manager.db_connection import connect_database
from guest_database_manager.growth_loops import GrowthLoops
from guest_database_manager.scheduling_intelligence import (
    AUDIENCE_TZ_ENV,
    audience_profile,
    choose_best_slot,
    rebuild_slot_model,
)
from guest_database_manager.social_studio import SocialStudio


def _add_country_evidence(temp_db, *, share_us: float = 64.0, share_de: float = 18.0):
    with connect_database(temp_db.db_path) as conn:
        for suffix, value in (("united_states", share_us), ("germany", share_de)):
            conn.execute(
                """INSERT INTO growth_metric_observations
                   (provider, metric_name, metric_value, unit, traffic_scope,
                    period_start, period_end, source_reference, source_hash,
                    observation_key, idempotency_key, actor)
                   VALUES ('spotify', ?, ?, 'percent', 'all', '2026-12-21', '2026-12-21',
                           'test-evidence', ?, ?, ?, 'tester')""",
                (f"country_audience_share_pct_{suffix}", value, f"hash-{suffix}", f"obs-{suffix}", f"idem-{suffix}"),
            )
        conn.commit()


def test_audience_timezone_is_inferred_from_latest_measured_geography(temp_db, monkeypatch):
    monkeypatch.delenv(AUDIENCE_TZ_ENV, raising=False)
    _add_country_evidence(temp_db)
    with connect_database(temp_db.db_path) as conn:
        profile = audience_profile(conn)
    assert profile["timezone"] == "America/New_York"
    assert profile["source"] == "audience_evidence"
    assert profile["country_code"] == "US"
    monkeypatch.setenv(AUDIENCE_TZ_ENV, "Europe/London")
    with connect_database(temp_db.db_path) as conn:
        configured = audience_profile(conn)
    assert configured["timezone"] == "Europe/London"
    assert configured["source"] == "environment"


def test_amplification_clicks_feed_learned_timing_with_audience_timezone(temp_db, monkeypatch):
    monkeypatch.delenv(AUDIENCE_TZ_ENV, raising=False)
    _add_country_evidence(temp_db)
    episode_ids = [
        temp_db.upsert_episode(
            {
                "guest_name": f"Timing Guest {index}",
                "episode_title": f"Timing Episode {index}",
                "release_date": "2026-12-01",
                "release_status": "released",
            }
        )[0]
        for index in range(3)
    ]
    with connect_database(temp_db.db_path) as conn:
        for index, episode_id in enumerate(episode_ids):
            campaign = f"amplify_episode_{episode_id}"
            conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, idempotency_key, status, sent_at)
                   VALUES (?, 'facebook', ?, 'Caption', ?, 'sent', ?)""",
                (episode_id, campaign, f"timing-amp-{index}", f"2026-12-{7 + index * 7:02d} 00:03:00"),
            )
            for click_index in range(6):
                conn.execute(
                    """INSERT INTO amplification_clicks
                       (episode_id, platform, campaign, destination, clicked_at, is_bot, is_unique)
                       VALUES (?, 'facebook', ?, 'https://example.com/listen', ?, 0, 1)""",
                    (episode_id, campaign, f"2026-12-{7 + index * 7:02d} 01:00:00"),
                )
        conn.commit()
        rebuilt = rebuild_slot_model(conn)
        choice = choose_best_slot(conn, "facebook", date(2026, 12, 20))
        row = conn.execute(
            """SELECT learned, samples FROM social_time_slots
               WHERE platform='facebook' AND weekday=6 AND hour=19"""
        ).fetchone()
    assert rebuilt["amplification_posts"] == 3
    assert rebuilt["timezone"] == "America/New_York"
    assert row[0] == 2.0
    assert row[1] == 3
    assert choice["hour"] == 19
    assert choice["source"] == "weekday_learned"
    assert choice["confidence"] == "low"


def test_social_timing_loop_learns_from_amplification_clicks_without_growth_signals(temp_db, monkeypatch):
    monkeypatch.delenv(AUDIENCE_TZ_ENV, raising=False)
    _add_country_evidence(temp_db)
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    episode_ids = [
        temp_db.upsert_episode(
            {"guest_name": f"Click Guest {index}", "episode_title": f"Click Episode {index}",
             "release_date": "2026-12-01", "release_status": "released"}
        )[0]
        for index in range(3)
    ]
    with connect_database(temp_db.db_path) as conn:
        for index, episode_id in enumerate(episode_ids):
            campaign = f"amplify_episode_{episode_id}"
            conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, idempotency_key, status, sent_at)
                   VALUES (?, 'facebook', ?, 'Caption', ?, 'sent', ?)""",
                (episode_id, campaign, f"loop-amp-{index}", f"2026-12-{7 + index * 7:02d} 00:03:00"),
            )
            conn.execute(
                """INSERT INTO amplification_clicks
                   (episode_id, platform, campaign, destination, clicked_at, is_bot, is_unique)
                   VALUES (?, 'facebook', ?, 'https://example.com/listen', '2026-12-07 01:00:00', 0, 1)""",
                (episode_id, campaign),
            )
        conn.commit()
    result = loops.run_cycle()
    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["slots_updated"] >= 1
    with connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            """SELECT learned, samples FROM social_time_slots
               WHERE platform='facebook' AND weekday=6 AND hour=19"""
        ).fetchone()
    assert row[1] >= 3
    assert row[0] > 0.2


def test_weak_noisy_pooled_evidence_does_not_override_priors(temp_db):
    with connect_database(temp_db.db_path) as conn:
        for weekday in (0, 1, 2, 3, 4):
            conn.execute(
                """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
                   VALUES ('youtube', ?, 4, 1.0, 0.256, 1)""",
                (weekday,),
            )
        conn.commit()
        choice = choose_best_slot(conn, "youtube", date(2026, 12, 22))
    assert choice["source"] == "prior"
    assert choice["hour"] == 16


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
    future = (datetime.now(timezone.utc) + timedelta(days=3)).replace(hour=3, minute=0, second=0, microsecond=0)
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


def test_slot_model_recency_weights_newer_posts_without_losing_raw_samples(temp_db):
    from guest_database_manager.social_studio import SocialStudio

    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    old_time = now - timedelta(days=210)
    studio = SocialStudio(temp_db.db_path)
    episode_id, _ = temp_db.upsert_episode({
        "guest_name": "Recency Guest", "episode_title": "Recency",
        "release_date": "2026-12-01", "release_status": "released",
    })
    studio.import_clips(
        [{
            "source_filename": "RG - Recency.mp4", "initials": "RG", "guest_name": "Recency Guest",
            "episode_id": episode_id, "topic": "Recency", "duration_seconds": 40,
            "bundle_upload_id": "u_recency",
        }],
        actor="test",
    )
    clip_id = int(studio.library()["clips"][0]["id"])
    with connect_database(temp_db.db_path) as conn:
        for key, sent_at, score in (
            ("recency-old", old_time.isoformat(), 0.2),
            ("recency-new", now.isoformat(), 2.0),
        ):
            conn.execute(
                """INSERT INTO social_clip_posts
                   (clip_id, platform, text, scheduled_for, status, idempotency_key,
                    provider_post_id, sent_at, metric_score, metrics_at)
                   VALUES (?, 'bluesky', 'Caption', ?, 'posted', ?, 'at://post',
                           ?, ?, CURRENT_TIMESTAMP)""",
                (clip_id, sent_at, key, sent_at, score),
            )
        conn.commit()
        rebuilt = rebuild_slot_model(conn, tz=timezone.utc)
        row = conn.execute(
            """SELECT learned, samples, effective_samples FROM social_time_slots
               WHERE platform='bluesky'"""
        ).fetchone()
    assert rebuilt["observations"] == 2
    assert row[1] == 2
    assert 0.5 < float(row[2]) < 2.0
    # Simple average would be 1.1; recency weighting pulls toward the fresh 2.0.
    assert float(row[0]) > 1.6


def test_choose_best_slot_uses_daypart_fallback_when_exact_hours_are_sparse(temp_db):
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('bluesky', 0, 9, 1.0, 1.8, 2)"""
        )
        conn.execute(
            """INSERT INTO social_time_slots (platform, weekday, hour, prior, learned, samples)
               VALUES ('bluesky', 0, 10, 1.0, 1.9, 2)"""
        )
        conn.commit()
        choice = choose_best_slot(conn, "bluesky", date(2026, 12, 15))
    assert choice["source"] == "daypart_learned"
    assert choice["hierarchy"] == "daypart:morning"
    assert choice["hour"] == 10
    assert choice["samples"] == 4


def test_platform_timezone_override_is_isolated_to_that_platform(temp_db, monkeypatch):
    from guest_database_manager.scheduling_intelligence import audience_timezone, timing_insights

    monkeypatch.delenv(AUDIENCE_TZ_ENV, raising=False)
    monkeypatch.setenv("MIRROR_TALK_AUDIENCE_TZ_TIKTOK", "Asia/Tokyo")
    _add_country_evidence(temp_db)
    with connect_database(temp_db.db_path) as conn:
        assert str(audience_timezone(conn)) == "America/New_York"
        assert str(audience_timezone(conn, "tiktok")) == "Asia/Tokyo"
        tiktok_profile = audience_profile(conn, "tiktok")
        instagram_profile = audience_profile(conn, "instagram")
        insights = timing_insights(conn, platforms=["tiktok", "instagram"])
    assert tiktok_profile["source"] == "platform_environment"
    assert tiktok_profile["timezone"] == "Asia/Tokyo"
    assert instagram_profile["timezone"] == "America/New_York"
    by_platform = {item["platform"]: item for item in insights["platforms"]}
    assert by_platform["tiktok"]["timezone"] == "Asia/Tokyo"
    assert by_platform["instagram"]["timezone"] == "America/New_York"
