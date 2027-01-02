"""Tests for failure classification, retry backoff, and publishing preflight."""

from datetime import datetime, timezone

import pytest

from guest_database_manager.publish_reliability import (
    classify_publish_error,
    fit_platform_text,
    is_retryable_failure,
    max_attempts_for_failure,
    next_retry_at,
    retry_delay_seconds,
    validate_publish_payload,
)


@pytest.mark.parametrize(
    ("message", "status", "expected"),
    [
        (
            "Bundle.social rejected the request (HTTP 403): {'message': 'Monthly post limit reached. Limit for this month is 20 posts.'}",
            "",
            "quota",
        ),
        ("Not enough credits to publish this X post.", "ERROR", "quota"),
        (
            "TikTok is currently experiencing issues with publishing photo posts, please see status.buffer.com for updates",
            "ERROR",
            "transient",
        ),
        ("Buffer could not be reached.", "", "transient"),
        ("Instagram did not finish processing the image in time.", "", "transient"),
        ("Facebook rejected the carousel post (HTTP 429).", "ERROR", "transient"),
        ("YouTube rejected the upload request (HTTP 503).", "ERROR", "transient"),
        ("Reconnect Threads to refresh the access token.", "", "config"),
        ("Buffer rejected the API key (HTTP 401).", "", "config"),
        ("No connected publisher for linkedin yet.", "", "config"),
        ("Facebook rejected the image post (HTTP 400).", "ERROR", "permanent"),
        ("A caption is required before publishing.", "", "permanent"),
        ("Something unusual happened.", "ERROR", "unknown"),
        ("Monthly quota exhausted.", "QUOTA", "quota"),
    ],
)
def test_classify_publish_error(message, status, expected):
    assert classify_publish_error(message, provider_status=status) == expected


def test_retry_policy_is_bounded_with_increasing_backoff():
    assert is_retryable_failure("transient") is True
    assert is_retryable_failure("unknown") is True
    assert is_retryable_failure("quota") is False
    assert is_retryable_failure("config") is False
    assert is_retryable_failure("permanent") is False
    assert max_attempts_for_failure("transient") > max_attempts_for_failure("unknown") > 1
    delays = [retry_delay_seconds(attempt) for attempt in range(1, 10)]
    assert delays[:3] == [300, 900, 1800]
    assert delays == sorted(delays)
    assert delays[-1] == 28800
    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    assert next_retry_at(1, now=now) == "2026-12-21 12:05:00"
    assert next_retry_at(3, now=now) == "2026-12-21 12:30:00"


def test_fit_platform_text_keeps_the_listen_link_within_x_and_bluesky_limits():
    long_text = (
        "Finding Purpose Through Pain and Building a Meaningful Life (with Ben Barbic) on "
        "personal development\n\n" + "A long reflection about purpose. " * 20 +
        "\n\nListen: https://guest-processing-production.up.railway.app/r/amplify?episode=774&platform=x"
    )
    fitted = fit_platform_text("x", long_text)
    assert len(fitted) <= 280
    assert "https://guest-processing-production.up.railway.app/r/amplify?episode=774&platform=x" in fitted
    assert "…" in fitted
    assert fit_platform_text("bluesky", long_text).__len__() <= 300
    short = "A short caption with https://example.com/link"
    assert fit_platform_text("x", short) == short


def test_validate_publish_payload_rejects_empty_captions_and_artwork():
    slide = {"png": b"PNG"}
    assert validate_publish_payload("instagram", "A caption", [slide]) == "A caption"
    with pytest.raises(ValueError, match="caption"):
        validate_publish_payload("instagram", "   ", [slide])
    with pytest.raises(ValueError, match="artwork"):
        validate_publish_payload("instagram", "A caption", [])
    with pytest.raises(ValueError, match="slide 1"):
        validate_publish_payload("tiktok", "A caption", [{"png": b""}])


def test_retry_failed_posts_dedupes_supersedes_and_fits_x_caption(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    amplifier = service.content_amplification
    first = service.create_episode({"guest_name": "Retry Guest", "episode_title": "Retry Episode"})
    second = service.create_episode({"guest_name": "Sent Guest", "episode_title": "Sent Episode"})
    long_x = (
        "A very long failed caption that should be fitted for X before retrying. " * 8
        + "Listen: https://example.com/r/amplify?episode=1&platform=x"
    )
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts, last_error, provider_status)
               VALUES (?, 'x', ?, ?, 'failed-x-1', 'failed', 3, 'Not enough credits', 'ERROR')""",
            (first["id"], f"amplify_episode_{first['id']}", long_x),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts, last_error, provider_status)
               VALUES (?, 'x', ?, ?, 'failed-x-2', 'failed', 1, 'Not enough credits', 'ERROR')""",
            (first["id"], f"manual-amplify-{first['id']}", "Duplicate failed attempt"),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, provider, provider_status)
               VALUES (?, 'x', ?, 'Already sent', 'sent-x', 'sent', 'bundle.social', 'POSTED')""",
            (second["id"], f"amplify_episode_{second['id']}"),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts, last_error, provider_status)
               VALUES (?, 'x', ?, 'Already sent duplicate', 'failed-x-3', 'failed', 1, 'Image was not uploaded', 'ERROR')""",
            (second["id"], f"amplify_episode_{second['id']}"),
        )
        conn.commit()

    result = amplifier.retry_failed_posts()
    assert result["counts"] == {"requeued": 1, "cancelled": 2, "skipped": 0}
    requeued_id = result["requeued"][0]["id"]
    with temp_db._connect() as conn:
        row = conn.execute(
            "SELECT status, attempts, next_attempt_at, text, provider_post_id, scheduled_for "
            "FROM amplification_posts WHERE id = ?",
            (requeued_id,),
        ).fetchone()
    assert row[0] == "queued"
    assert row[1] == 0
    assert row[2] is None
    assert row[5], "requeued failed post must be placed on a future slot, not publish immediately"
    assert len(row[3]) <= 280
    assert "https://example.com/r/amplify?episode=1&platform=x" in row[3]
    with temp_db._connect() as conn:
        statuses = dict(conn.execute(
            "SELECT idempotency_key, status FROM amplification_posts WHERE idempotency_key IN ('failed-x-2', 'failed-x-3')"
        ).fetchall())
    assert statuses == {"failed-x-2": "cancelled", "failed-x-3": "cancelled"}


def test_requeue_missed_posts_requeues_failed_and_stale_blocked_but_not_future_posts(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    amplifier = service.content_amplification
    episode = service.create_episode({"guest_name": "Missed Guest", "episode_title": "Missed Episode"})
    episode_id = episode["id"]
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts,
                last_error, provider_status)
               VALUES (?, 'pinterest', ?, 'Failed pin', 'failed-pin', 'failed', 1,
                       'Pinterest rejected (HTTP 403)', 'ERROR')""",
            (episode_id, f"amplify_episode_{episode_id}"),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts,
                last_error, provider_status)
               VALUES (?, 'substack', ?, 'Stale step up', 'stale-substack', 'queued', 1,
                       'Substack requires a fresh identity confirmation', 'STEP_UP')""",
            (episode_id, f"amplify_episode_{episode_id}"),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts,
                last_error, provider_status, scheduled_for)
               VALUES (?, 'instagram', ?, 'Future pack', 'future-ig', 'queued', 0, '', '',
                       datetime('now', '+12 hours'))""",
            (episode_id, f"amplify_episode_{episode_id}"),
        )
        conn.commit()

    result = service.requeue_missed_amplification_posts(actor="tester")
    assert result["counts"]["requeued"] == 1
    assert result["counts"]["requeued_blocked"] == 1
    with temp_db._connect() as conn:
        rows = {
            row[0]: (row[1], row[2], row[3], row[4])
            for row in conn.execute(
                """SELECT idempotency_key, status, provider_status, next_attempt_at, scheduled_for
                   FROM amplification_posts"""
            ).fetchall()
        }
    assert rows["failed-pin"][0:2] == ("queued", "")
    assert rows["failed-pin"][2] is None and rows["failed-pin"][3]
    assert rows["stale-substack"][0:2] == ("queued", "")
    assert rows["stale-substack"][2] is None and rows["stale-substack"][3]
    assert rows["future-ig"][0:2] == ("queued", "")
    assert rows["future-ig"][2] is None and rows["future-ig"][3]


def test_reconciliation_requeues_transient_provider_errors_but_fails_credits(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    amplifier = service.content_amplification
    episode = service.create_episode({"guest_name": "Recon Guest", "episode_title": "Recon Episode"})
    with temp_db._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, provider, provider_status)
               VALUES (?, 'tiktok', ?, 'Caption', 'recon-transient', 'sent', 'buffer', 'SCHEDULED')""",
            (episode["id"], f"amplify_episode_{episode['id']}"),
        )
        transient_id = int(cursor.lastrowid)
        cursor = conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, provider, provider_status)
               VALUES (?, 'x', ?, 'Caption', 'recon-quota', 'sent', 'bundle.social', 'SCHEDULED')""",
            (episode["id"], f"amplify_episode_{episode['id']}"),
        )
        quota_id = int(cursor.lastrowid)
        conn.commit()

    amplifier.update_post_provider(
        transient_id,
        provider_status="ERROR",
        error="TikTok is currently experiencing issues with publishing photo posts, please see status.buffer.com for updates",
    )
    amplifier.update_post_provider(
        quota_id,
        provider_status="ERROR",
        error="Not enough credits to publish this X post.",
    )
    with temp_db._connect() as conn:
        transient = conn.execute(
            "SELECT status, attempts, next_attempt_at, provider_status FROM amplification_posts WHERE id = ?",
            (transient_id,),
        ).fetchone()
        quota = conn.execute(
            "SELECT status, attempts, next_attempt_at, provider_status FROM amplification_posts WHERE id = ?",
            (quota_id,),
        ).fetchone()
    assert transient[0] == "queued"
    assert transient[1] == 1
    assert transient[2] is not None
    assert transient[3] == "RETRYING"
    assert quota[0] == "failed"
    assert quota[1] == 1
    assert quota[2] is None
    assert quota[3] == "ERROR"

    failed = amplifier.list_failed_posts()
    assert len(failed) == 1
    assert failed[0]["id"] == quota_id
    assert failed[0]["failure_kind"] == "quota"
    assert failed[0]["retryable"] is False


def test_failed_posts_api_lists_and_requeues_with_admin_csrf(monkeypatch, temp_db):
    from contextlib import contextmanager
    from threading import Thread
    import requests

    from guest_database_manager.web_interface import (
        DASHBOARD_PASSWORD_ENV_VAR,
        DASHBOARD_ROLE_ENV_VAR,
        DASHBOARD_SESSION_SECRET_ENV_VAR,
        DASHBOARD_USERNAME_ENV_VAR,
        GuestWebService,
        create_web_server,
    )

    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "retry-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "retry-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "API Guest", "episode_title": "API Episode"})
    with temp_db._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts, last_error, provider_status)
               VALUES (?, 'threads', ?, 'Retry API caption', 'api-retry-1', 'failed', 3,
                       'Bundle.social rejected the request (HTTP 403): Monthly post limit reached.', 'ERROR')""",
            (episode["id"], f"amplify_episode_{episode['id']}"),
        )
        post_id = int(cursor.lastrowid)
        conn.commit()

    @contextmanager
    def server():
        httpd = create_web_server(host="127.0.0.1", port=0, db_path=temp_db.db_path)
        thread = Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}"
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)

    with server() as base_url:
        anonymous = requests.get(f"{base_url}/api/amplification/failed", timeout=5)
        assert anonymous.status_code == 401
        session = requests.Session()
        login = session.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "retry-tester", "password": "local-password"},
            timeout=10,
        )
        assert login.status_code == 200
        listed = session.get(f"{base_url}/api/amplification/failed", timeout=5)
        assert listed.status_code == 200
        payload = listed.json()
        assert payload["count"] == 1
        assert payload["posts"][0]["failure_kind"] == "quota"
        csrf = {"X-CSRF-Token": session.cookies["dashboard_csrf"]}
        missing_csrf = session.post(f"{base_url}/api/amplification/retry", json={"post_ids": [post_id]}, timeout=5)
        assert missing_csrf.status_code in {400, 403}
        retried = session.post(
            f"{base_url}/api/amplification/retry",
            json={"post_ids": [post_id]},
            headers=csrf,
            timeout=5,
        )
        assert retried.status_code == 200
        assert retried.json()["counts"]["requeued"] == 1
        with temp_db._connect() as conn:
            row = conn.execute(
                "SELECT status, attempts FROM amplification_posts WHERE id = ?", (post_id,)
            ).fetchone()
        assert row[0] == "queued"
        assert row[1] == 0


def test_due_failed_deliveries_and_finish_delivery_tracking(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    amplifier = service.content_amplification
    episode = service.create_episode({"guest_name": "Delivery Guest", "episode_title": "Delivery Episode"})
    with temp_db._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status)
               VALUES (?, 'instagram', ?, 'Caption', 'delivery-post-1', 'sent')""",
            (episode["id"], f"amplify_episode_{episode['id']}"),
        )
        post_id = int(cursor.lastrowid)
        conn.commit()
    amplifier.record_post_deliveries(post_id, [
        {"account_id": 8, "platform": "instagram", "account_label": "@a", "provider": "instagram",
         "status": "posted", "provider_post_id": "ig-1", "error": ""},
        {"account_id": 23, "platform": "instagram", "account_label": "@b", "provider": "instagram",
         "status": "failed", "error": "Instagram could not be reached."},
    ])
    due = amplifier.due_failed_deliveries()
    assert len(due) == 1
    assert due[0]["account_id"] == 23
    assert due[0]["episode_id"] == episode["id"]
    assert due[0]["post_text"] == "Caption"
    amplifier.finish_post_delivery(
        int(due[0]["id"]),
        status="posted",
        attempts=1,
        provider_post_id="ig-2",
        provider_permalink="https://instagram.com/p/xyz",
    )
    assert amplifier.due_failed_deliveries() == []
    deliveries = {item["account_id"]: item for item in amplifier.list_post_deliveries(post_id)}
    assert deliveries[23]["status"] == "posted"
    assert deliveries[23]["provider_post_id"] == "ig-2"
    assert deliveries[23]["attempts"] == 1
    assert deliveries[8]["status"] == "posted"
    assert deliveries[8]["provider_post_id"] == "ig-1"


def test_recover_stale_sending_posts_requeues_and_fails_after_max_attempts(temp_db):
    from guest_database_manager.web_interface import GuestWebService
    from guest_database_manager.publish_reliability import MAX_PUBLISH_ATTEMPTS

    service = GuestWebService(temp_db.db_path)
    amplifier = service.content_amplification
    episode = service.create_episode({"guest_name": "Lease Guest", "episode_title": "Lease Episode"})
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts, next_attempt_at)
               VALUES (?, 'bluesky', ?, 'Caption', 'stale-one', 'sending', 0, '2000-01-01 00:00:00')""",
            (episode["id"], f"amplify_episode_{episode['id']}"),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts, next_attempt_at)
               VALUES (?, 'bluesky', ?, 'Caption', 'stale-max', 'sending', ?, '2000-01-01 00:00:00')""",
            (episode["id"], f"amplify_episode_{episode['id']}", MAX_PUBLISH_ATTEMPTS - 1),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, attempts, next_attempt_at)
               VALUES (?, 'bluesky', ?, 'Caption', 'active-lease', 'sending', 0, '2999-01-01 00:00:00')""",
            (episode["id"], f"amplify_episode_{episode['id']}"),
        )
        conn.commit()
    assert amplifier.recover_stale_sending_posts() == 2
    with temp_db._connect() as conn:
        rows = {
            row[0]: row[1:]
            for row in conn.execute(
                "SELECT idempotency_key, status, attempts, provider_status FROM amplification_posts"
            ).fetchall()
        }
    assert rows["stale-one"] == ("queued", 1, "RETRYING")
    assert rows["stale-max"][0] == "failed"
    assert rows["stale-max"][2] == "INTERRUPTED"
    assert rows["active-lease"][0] == "sending"


def test_blocked_posts_are_listed_with_guidance_and_kept_out_of_failed_retries(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({"guest_name": "Blocked Guest", "episode_title": "Blocked Episode"})
    with temp_db._connect() as conn:
        for platform, status_value, key in (
            ("linkedin", "HELD", "blocked-linkedin"),
            ("substack", "STEP_UP", "blocked-substack"),
        ):
            conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, idempotency_key, status,
                    provider_status, last_error)
                   VALUES (?, ?, ?, 'Caption', ?, 'queued', ?,
                           'Substack requires a fresh identity confirmation before publishing.')""",
                (episode["id"], platform, f"amplify_episode_{episode['id']}", key, status_value),
            )
        conn.commit()
    blocked = service.content_amplification.list_blocked_posts()
    by_platform = {row["platform"]: row for row in blocked}
    assert set(by_platform) == {"linkedin", "substack"}
    assert by_platform["linkedin"]["blocker_kind"] == "linkedin_api_access"
    assert "Buffer" in by_platform["linkedin"]["guidance"]
    assert "Company Page" in by_platform["linkedin"]["guidance"]
    assert by_platform["substack"]["blocker_kind"] == "identity_step_up"
    assert "sign back in" in by_platform["substack"]["guidance"].lower()
    assert "reconnect" in by_platform["substack"]["guidance"].lower()
    payload = service.amplification_failed_posts()
    assert payload["count"] == 0
    assert payload["blocked_count"] == 2
    assert service.content_amplification.list_failed_posts() == []
