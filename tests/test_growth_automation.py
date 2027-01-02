from contextlib import contextmanager
from threading import Thread
import sqlite3
import time

import requests

from guest_database_manager.content_amplification import ContentAmplification
from guest_database_manager.podcast_catalog import MetadataHygiene, PodcastCatalogManager
from guest_database_manager.web_interface import GuestWebService, create_web_server


@contextmanager
def running_server(db_path):
    server = create_web_server(host="127.0.0.1", port=0, db_path=db_path)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _episode(service, **overrides):
    payload = {
        "guest_name": "Garth Delikan",
        "guest_email": "garth@example.com",
        "episode_title": "When Success No Longer Feels Like You: Rebuilding Confidence After Betrayal",
        "published_title": "When Success No Longer Feels Like You: Rebuilding Confidence After Betrayal (with Garth Delikan)",
        "category": "Personal Development",
        "published_description": "A grounded conversation about rebuilding confidence after betrayal.",
        "release_date": "2026-12-15",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "show_notes_url": "https://example.com/episodes/garth",
    }
    payload.update(overrides)
    return service.create_episode(payload)


def test_owned_funnel_filters_bots_dedupes_clicks_and_records_signup(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    browser = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        session.headers["User-Agent"] = browser
        short = session.get(
            f"{base_url}/l/{episode['id']}/instagram", allow_redirects=False, timeout=10
        )
        assert short.status_code == 302
        assert "/r/amplify?" in short.headers["Location"]
        assert "landing=1" in short.headers["Location"]
        click = session.get(base_url + short.headers["Location"], allow_redirects=False, timeout=10)
        assert click.status_code == 302
        assert click.headers["Location"].startswith(f"/listen/{episode['id']}?")
        landing = session.get(base_url + click.headers["Location"], timeout=10)
        assert landing.status_code == 200
        assert "When Success No Longer Feels Like You" in landing.text
        assert "Subscribe by email" in landing.text
        assert "/api/newsletter/subscribe" in landing.text

        # A repeat click from the same browser is recorded but not counted as unique.
        repeat = session.get(base_url + short.headers["Location"], allow_redirects=False, timeout=10)
        assert repeat.status_code == 302
        signup = session.post(
            f"{base_url}/api/newsletter/subscribe",
            data={
                "email": "listener@example.com", "name": "Alex",
                "episode_id": episode["id"], "source": "listen-page",
            },
            allow_redirects=False,
            timeout=10,
        )
        assert signup.status_code == 302
        assert "subscribed=pending" in signup.headers["Location"]
        duplicate = session.post(
            f"{base_url}/api/newsletter/subscribe",
            json={"email": "listener@example.com", "episode_id": episode["id"]},
            timeout=10,
        )
        assert duplicate.status_code == 201
        assert duplicate.json()["status"] == "pending_confirmation"
        # Simulate the guest clicking the emailed confirmation link.
        pending = service.funnel.subscribe(
            email="listener@example.com", name="Alex", episode_id=episode["id"],
            source="listen-page", visitor_hash="listener-visitor",
        )
        confirmed = service.funnel.confirm_subscription(pending["confirmation_token"])
        assert confirmed["status"] == "confirmed" and confirmed["new"] is True

        follow = session.get(
            f"{base_url}/go",
            params={
                "event": "follow_click", "episode": episode["id"],
                "platform": "spotify", "target": "spotify_follow",
            },
            allow_redirects=False,
            timeout=10,
        )
        assert follow.status_code == 302
        assert follow.headers["Location"].startswith("https://open.spotify.com/show/")
        assert "utm_medium=follow" in follow.headers["Location"]

        bot_click = requests.get(
            f"{base_url}/r/amplify",
            params={"episode": episode["id"], "platform": "instagram"},
            headers={"User-Agent": "Googlebot/2.1 (+http://www.google.com/bot.html)"},
            allow_redirects=False,
            timeout=10,
        )
        assert bot_click.status_code == 302

    summary = service.funnel.summary()
    assert summary["events"]["click"]["unique_valid"] == 1
    assert summary["events"]["click"]["bots"] >= 1
    assert summary["events"]["click"]["duplicates"] >= 1
    assert summary["events"]["landing_view"]["unique_valid"] == 1
    assert summary["events"]["follow_click"]["unique_valid"] == 1
    assert summary["events"]["email_signup"]["unique_valid"] == 1
    assert summary["newsletter_subscribers"] == 1
    assert summary["conversion_rates_pct"]["landing_to_email_signup"] == 100.0
    performance = service.content_amplification.performance()
    assert performance["total_clicks"] == 1
    assert performance["bot_clicks_filtered"] >= 1
    assert performance["duplicate_clicks_filtered"] >= 1


def test_guest_share_kits_are_drafted_and_send_only_when_explicitly_approved(temp_db, monkeypatch):
    service = GuestWebService(temp_db.db_path)
    first = _episode(service)
    second = _episode(service, guest_name="Second Guest", guest_email="second@example.com", episode_title="Second Conversation")
    created = service.create_guest_share_kits([first["id"], second["id"]], actor="tester")
    assert created["count"] == 2
    kits = service.content_amplification.list_guest_share_kits()
    assert {kit["status"] for kit in kits} == {"draft"}
    first_kit = next(kit for kit in kits if kit["episode_id"] == first["id"])
    assert "/listen/" in first_kit["kit"]["listen_url"]
    assert "Short caption" in first_kit["email_body"]
    assert first_kit["kit"]["captions"]["instagram"]

    captured = []
    monkeypatch.setattr(
        service, "_build_email_manager",
        lambda: type("Manager", (), {"is_configured": lambda self: True})(),
    )
    monkeypatch.setattr(
        service, "_queue_approved_email",
        lambda **kwargs: captured.append(kwargs) or 777,
    )
    monkeypatch.setattr(service.database, "get_email_outbox_by_id", lambda outbox_id: {"id": outbox_id, "status": "queued"})
    result = service.send_guest_share_kit(first["id"], actor="tester")
    assert result["outbox_id"] == 777
    assert captured and captured[0]["email_type"] == "guest_share_kit"
    assert captured[0]["sent_to"] == "garth@example.com"
    statuses = {kit["episode_id"]: kit["status"] for kit in service.content_amplification.list_guest_share_kits()}
    assert statuses[first["id"]] == "approved"
    assert statuses[second["id"]] == "draft"


def test_bundle_quota_is_reserved_and_quota_errors_do_not_burn_retries(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_BUNDLE_RESERVED_PLATFORMS", "linkedin")
    monkeypatch.setenv("MIRROR_TALK_BUNDLE_MONTHLY_LIMIT", "20")
    amplifier = ContentAmplification(temp_db.db_path)
    assert amplifier.bundle_platform_allowed("linkedin")[0] is True
    allowed, reason = amplifier.bundle_platform_allowed("threads")
    assert allowed is False and "reserved" in reason
    status = amplifier.record_bundle_exhausted(
        "Bundle.social rejected the request (HTTP 403): {'message': 'Monthly post limit reached. Limit for this month is 20 posts.'}"
    )
    assert status["exhausted"] is True
    assert status["remaining"] == 0
    allowed, reason = amplifier.bundle_platform_allowed("linkedin")
    assert allowed is False and "limit reached" in reason.lower()

    # A quota error is terminal on the first attempt instead of retrying three times.
    monkeypatch.setenv("MIRROR_TALK_BUNDLE_RESERVED_PLATFORMS", "")
    monkeypatch.setenv("BUNDLE_SOCIAL_API_KEY", "key")
    monkeypatch.setenv("BUNDLE_SOCIAL_TEAM_ID", "team")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "instagram")
    # Remove the exhausted row so the run reaches the provider and observes the error.
    with temp_db._connect() as conn:
        conn.execute("DELETE FROM bundle_quota_usage")
        conn.commit()
    service = GuestWebService(temp_db.db_path)
    episode = _episode(service, guest_name="Quota Guest", episode_title="Quota Episode", release_date="2026-12-10")
    service.content_amplification.queue_auto_publish(
        [{
            "episode_id": episode["id"], "score": 95,
            "drafts": {"instagram": "Quota test caption"},
            "tracked_links": {"instagram": "https://example.com/quota?utm_source=instagram"},
        }],
        allowed_platforms=["instagram"], min_score=85, daily_limit=1,
    )

    def fake_create_post(self, platform, text, **kwargs):
        raise __import__("guest_database_manager.bundle_social", fromlist=["BundleSocialError"]).BundleSocialError(
            "Bundle.social rejected the request (HTTP 403): {'message': 'Monthly post limit reached. Limit for this month is 20 posts.'}"
        )

    monkeypatch.setattr("guest_database_manager.bundle_social.BundleSocialClient.create_post", fake_create_post)
    service.start_amplification_publish_worker(interval_seconds=60)
    try:
        for _ in range(100):
            rows = service.content_amplification.publish_status()["recent"]
            if rows and rows[0]["status"] == "failed":
                break
            time.sleep(0.05)
    finally:
        service.stop_amplification_publish_worker()
    row = service.content_amplification.publish_status()["recent"][0]
    assert row["status"] == "failed"
    assert row["attempts"] == 1
    assert row["provider_status"] == "QUOTA"
    assert service.content_amplification.bundle_quota_status()["exhausted"] is True


def test_pack_queue_assigns_copy_art_and_timing_arms(temp_db, monkeypatch):
    service = GuestWebService(temp_db.db_path)
    amplifier = service.content_amplification
    monkeypatch.delenv("MIRROR_TALK_SOCIAL_TIMING_EXPERIMENT_ENABLED", raising=False)
    first = _episode(service, guest_name="Arm One", episode_title="Arm Episode One")
    drafts = {platform: f"Draft {platform}" for platform in ("linkedin", "instagram", "facebook", "bluesky")}
    links = {platform: f"https://example.com/{platform}" for platform in drafts}
    queued = amplifier.queue_auto_publish(
        [{"episode_id": first["id"], "score": 95, "drafts": drafts, "tracked_links": links}],
        allowed_platforms=list(drafts), min_score=85, daily_limit=1,
    )
    assert queued["queued"] == 4
    with temp_db._connect() as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM amplification_posts WHERE episode_id = ?", (first["id"],)
        ).fetchall()]
    assert len(rows) == 4
    assert len({row["copy_arm"] for row in rows}) == 1
    assert rows[0]["copy_arm"] in {"editorial", "curiosity"}
    assert rows[0]["art_arm"] in {"framed", "immersive"}
    assert rows[0]["timing_arm"] == "immediate"
    assert rows[0]["cta_arm"] in {"listen_only", "subscribe_alerts"}
    assert all(row["experiment_arm"] for row in rows)
    assert all(row["scheduled_for"] is None for row in rows)
    assert len(amplifier.claim_due_posts(limit=4)) == 4

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TIMING_EXPERIMENT_ENABLED", "true")
    second = _episode(
        service, guest_name="Arm Two", guest_email="arm2@example.com",
        episode_title="Arm Episode Two", published_title="Arm Episode Two",
    )
    queued_timed = amplifier.queue_auto_publish(
        [{"episode_id": second["id"], "score": 94, "drafts": drafts, "tracked_links": links}],
        allowed_platforms=list(drafts), min_score=85, daily_limit=2,
    )
    assert queued_timed["queued"] == 4
    with temp_db._connect() as conn:
        conn.row_factory = sqlite3.Row
        timed_rows = [dict(row) for row in conn.execute(
            "SELECT * FROM amplification_posts WHERE episode_id = ?", (second["id"],)
        ).fetchall()]
    assert timed_rows[0]["timing_arm"] in {"evening", "morning"}
    assert all(row["scheduled_for"] for row in timed_rows)


def test_cta_experiment_arm_applies_variant_and_attributes_email_signup(temp_db, monkeypatch):
    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    amplifier = service.content_amplification
    arm = amplifier.assign_experiment_arms(episode["id"])["cta_arm"]
    assert arm in {"listen_only", "subscribe_alerts"}
    other_arm = "subscribe_alerts" if arm == "listen_only" else "listen_only"

    with running_server(temp_db.db_path) as base_url:
        links = {
            platform: f"{base_url}/l/{episode['id']}/{platform}"
            for platform in ("linkedin", "x")
        }
        drafts = {platform: f"Base {platform}" for platform in links}
        cta_variants = {
            arm: {platform: f"{arm} variant {platform}" for platform in links},
            other_arm: {platform: f"{other_arm} variant {platform}" for platform in links},
        }
        queued = amplifier.queue_auto_publish(
            [{
                "episode_id": episode["id"], "score": 95,
                "drafts": drafts, "cta_variants": cta_variants, "tracked_links": links,
            }],
            allowed_platforms=list(links), min_score=85, daily_limit=1,
        )
        assert queued["queued"] == 2
        with temp_db._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = [dict(row) for row in conn.execute(
                "SELECT platform, text, tracked_link, cta_arm FROM amplification_posts WHERE episode_id=?",
                (episode["id"],),
            ).fetchall()]
        assert {row["cta_arm"] for row in rows} == {arm}
        assert all(arm in row["text"] for row in rows)
        assert all(f"cta_arm={arm}" in row["tracked_link"] for row in rows)

        browser = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"
        session = requests.Session()
        session.headers["User-Agent"] = browser
        short = session.get(
            f"{base_url}/l/{episode['id']}/linkedin",
            params={"cta_arm": "subscribe_alerts"},
            allow_redirects=False,
            timeout=10,
        )
        assert short.status_code == 302
        assert "cta_arm=subscribe_alerts" in short.headers["Location"]
        click = session.get(base_url + short.headers["Location"], allow_redirects=False, timeout=10)
        assert click.status_code == 302
        assert "cta_arm=subscribe_alerts" in click.headers["Location"]
        landing = session.get(base_url + click.headers["Location"], timeout=10)
        assert landing.status_code == 200
        assert 'name="cta_arm" value="subscribe_alerts"' in landing.text
        signup = session.post(
            f"{base_url}/api/newsletter/subscribe",
            data={
                "email": "cta-listener@example.com",
                "name": "CTA Listener",
                "episode_id": episode["id"],
                "source": "listen-page",
                "campaign": f"amplify_episode_{episode['id']}",
                "cta_arm": "subscribe_alerts",
            },
            allow_redirects=False,
            timeout=10,
        )
        assert signup.status_code == 302
        assert "subscribed=pending" in signup.headers["Location"]
        pending = service.funnel.subscribe(
            email="cta-listener@example.com", name="CTA Listener", episode_id=episode["id"],
            source="listen-page", campaign=f"amplify_episode_{episode['id']}",
            cta_arm="subscribe_alerts", platform="linkedin", visitor_hash="cta-visitor",
        )
        confirm = session.post(
            f"{base_url}/newsletter/confirm",
            data={"token": pending["confirmation_token"]},
            allow_redirects=False, timeout=10,
        )
        assert confirm.status_code == 302
        assert "subscribed=1" in confirm.headers["Location"]

    with temp_db._connect() as conn:
        conn.row_factory = sqlite3.Row
        signal = conn.execute(
            """SELECT metric, value, arm, meta_json FROM growth_signals
               WHERE entity_type='newsletter_signup' ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        funnel = conn.execute(
            """SELECT campaign, metadata_json FROM funnel_events
               WHERE event_type='email_signup' ORDER BY id DESC LIMIT 1"""
        ).fetchone()
    assert signal is not None
    assert signal["metric"] == "email_subscribers_gained"
    assert signal["value"] == 1.0
    assert signal["arm"] == "subscribe_alerts"
    assert '"cta_arm": "subscribe_alerts"' in signal["meta_json"]
    assert funnel["campaign"] == f"amplify_episode_{episode['id']}"
    assert '"cta_arm": "subscribe_alerts"' in funnel["metadata_json"]


def test_amplification_worker_holds_linkedin_when_disconnected(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "linkedin")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_DAILY_LIMIT", "1")
    monkeypatch.setenv("BUNDLE_SOCIAL_API_KEY", "key")
    monkeypatch.setenv("BUNDLE_SOCIAL_TEAM_ID", "team")
    monkeypatch.delenv("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", raising=False)
    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    service.content_amplification.queue_auto_publish(
        [{
            "episode_id": episode["id"], "score": 95,
            "drafts": {"linkedin": "Held LinkedIn draft"},
            "tracked_links": {"linkedin": "https://example.com/held?utm_source=linkedin"},
        }],
        allowed_platforms=["linkedin"], min_score=85, daily_limit=1,
    )
    service.start_amplification_publish_worker(interval_seconds=60)
    try:
        row = None
        for _ in range(80):
            with temp_db._connect() as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT status, provider_status, attempts, last_error, next_attempt_at FROM amplification_posts WHERE episode_id=?",
                    (episode["id"],),
                ).fetchone()
            if row and row["provider_status"] == "HELD":
                break
            time.sleep(0.05)
    finally:
        service.stop_amplification_publish_worker()
    assert row is not None
    assert row["status"] == "queued"
    assert row["provider_status"] == "HELD"
    assert row["attempts"] == 0
    assert row["last_error"].startswith("Holding LinkedIn")
    assert row["next_attempt_at"]
    assert service.content_amplification.release_holds("linkedin") == 1


def test_catalog_reconciliation_and_metadata_hygiene_repair_safe_gaps(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = _episode(
        service, guest_name="Garth Delikan", category="",
        episode_title="When Success No Longer Feels Like You: Rebuilding Confidence After Betrayal",
        published_title="",
    )
    with temp_db._connect() as conn:
        conn.execute("UPDATE episodes SET published_title='', category='' WHERE id=?", (episode["id"],))
        conn.executemany(
            """INSERT INTO rss_feed_items
               (feed_url, item_key, guid, title, normalized_title, published_at, link,
                enclosure_url, description, content_hash, first_seen_at, last_seen_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
            [
                (
                    "https://anchor.fm/s/test/podcast/rss", "key-garth", "guid-garth",
                    "When Success No Longer Feels Like You: Rebuilding Confidence After Betrayal (with Garth Delikan)",
                    "when success no longer feels like you rebuilding confidence after betrayal with garth delikan",
                    "2026-12-15T04:00:00Z", "https://example.com/episodes/garth-rss",
                    "https://example.com/audio/garth.mp3", "<p>Rebuilding confidence after betrayal.</p>", "hash-garth",
                ),
                (
                    "https://anchor.fm/s/test/podcast/rss", "key-old", "guid-old",
                    "Beginning of A New Chapter", "beginning of a new chapter",
                    "2020-06-12T04:00:00Z", "https://example.com/episodes/old-rss",
                    "https://example.com/audio/old.mp3", "<p>A first conversation about starting again.</p>", "hash-old",
                ),
            ],
        )
        conn.commit()
    manager = PodcastCatalogManager(temp_db.db_path)
    report = manager.report()
    assert report["rss_items"] == 2
    assert report["released_episodes"] == 1
    assert report["matched_existing_pending_link"] == 1
    assert report["rss_only_missing"] == 1

    applied = manager.reconcile(actor="tester")
    assert applied["linked_existing"] == 1
    assert applied["imported_from_rss"] == 1
    assert applied["error_count"] == 0
    after = manager.report()
    assert after["rss_only_missing"] == 0
    assert after["linked_auto"] == 2
    with temp_db._connect() as conn:
        conn.row_factory = sqlite3.Row
        imported = conn.execute(
            "SELECT * FROM episodes WHERE guest_name = 'Mirror Talk' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert imported is not None
    assert imported["published_title"] == "Beginning of A New Chapter"
    assert imported["release_status"] == "released"
    assert imported["public_episode_url"] == "https://example.com/episodes/old-rss"

    hygiene = MetadataHygiene(temp_db.db_path)
    hygiene_report = hygiene.report()
    assert hygiene_report["missing_category"] >= 1
    fixed = hygiene.apply_safe_fixes(actor="tester")
    assert fixed["fixed"] >= 1
    with temp_db._connect() as conn:
        row = conn.execute("SELECT category, published_title FROM episodes WHERE id=?", (episode["id"],)).fetchone()
    assert row[0] == "Personal Development"
    assert row[1].startswith("When Success No Longer Feels Like You")


def test_bundle_social_can_be_switched_off_for_direct_api_publishing(temp_db, monkeypatch):
    monkeypatch.setenv("BUNDLE_SOCIAL_API_KEY", "key")
    monkeypatch.setenv("BUNDLE_SOCIAL_TEAM_ID", "team")
    monkeypatch.setenv("MIRROR_TALK_BUNDLE_SOCIAL_ENABLED", "false")
    service = GuestWebService(temp_db.db_path)

    assert service._bundle_social_client() is None
    assert service.content_amplification.bundle_social_configured() is False
    status = service.amplification_publish_status()
    assert status["bundle_social"]["configured"] is False
    assert status["settings"]["bundle_social_configured"] is False


def test_auto_publish_worker_starts_for_direct_only_accounts_when_bundle_disabled(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "bluesky,instagram")
    monkeypatch.setenv("MIRROR_TALK_BUNDLE_SOCIAL_ENABLED", "false")
    monkeypatch.delenv("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", raising=False)
    service = GuestWebService(temp_db.db_path)
    service.start_amplification_publish_worker(interval_seconds=60)
    try:
        assert service._amplification_worker_thread is not None
        assert service._amplification_worker_thread.is_alive()
    finally:
        service.stop_amplification_publish_worker()


def test_amplification_worker_holds_substack_step_up_in_queue(temp_db, monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "substack-step-up-test-key")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "true")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "substack")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_DAILY_LIMIT", "1")
    monkeypatch.delenv("BUNDLE_SOCIAL_API_KEY", raising=False)
    monkeypatch.delenv("BUNDLE_SOCIAL_TEAM_ID", raising=False)
    monkeypatch.delenv("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", raising=False)
    service = GuestWebService(temp_db.db_path)
    service.social_accounts.save(
        platform="substack",
        account_label="Substack @mirrortalk",
        username="mirrortalk",
        credentials={"session_cookie": "substack.sid=test"},
    )
    episode = _episode(service)
    service.content_amplification.queue_auto_publish(
        [{
            "episode_id": episode["id"], "score": 95,
            "drafts": {"substack": "Held Substack draft"},
            "tracked_links": {"substack": "https://example.com/held?utm_source=substack"},
        }],
        allowed_platforms=["substack"], min_score=85, daily_limit=1,
    )

    def fail_step_up(*_args, **_kwargs):
        raise RuntimeError(
            "Substack requires a fresh identity confirmation before publishing; "
            "complete the authenticator check and try again."
        )

    monkeypatch.setattr(service, "_direct_social_publish", fail_step_up)
    service.start_amplification_publish_worker(interval_seconds=60)
    try:
        row = None
        for _ in range(80):
            with temp_db._connect() as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT id, status, provider_status, attempts, last_error, next_attempt_at "
                    "FROM amplification_posts WHERE episode_id=?",
                    (episode["id"],),
                ).fetchone()
            if row and row["provider_status"] == "STEP_UP":
                break
            time.sleep(0.05)
    finally:
        service.stop_amplification_publish_worker()
    assert row is not None
    assert row["status"] == "queued"
    assert row["provider_status"] == "STEP_UP"
    assert row["attempts"] == 0
    assert "identity confirmation" in row["last_error"]
    assert row["next_attempt_at"] is None
    # Generic reconnect release must not release a step-up hold.
    assert service.content_amplification.release_holds("substack") == 0
    assert service.content_amplification.claim_due_posts(limit=5) == []
    assert service.content_amplification.release_step_up_holds("substack") == 1
    with temp_db._connect() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT status, provider_status, last_error, next_attempt_at, scheduled_for "
            "FROM amplification_posts WHERE id=?",
            (int(row["id"]),),
        ).fetchone()
    assert row["status"] == "queued" and row["provider_status"] == ""
    assert row["last_error"] == "" and row["next_attempt_at"] is None
    assert row["scheduled_for"], "released step-up hold must be placed on a future slot"


def test_amplification_refresh_public_links_rewrites_only_pending_captions(temp_db):
    from guest_database_manager.content_amplification import ContentAmplification

    with temp_db._connect() as conn:
        episode_id = conn.execute(
            "INSERT INTO episodes (guest_name, episode_title) VALUES ('Guest', 'Episode')"
        ).lastrowid
        old = f"https://guest-processing-production.up.railway.app/l/{episode_id}/pinterest"
        for platform, status, key in (
            ("pinterest", "queued", "links-queued"),
            ("threads", "failed", "links-failed"),
            ("facebook", "sent", "links-sent"),
        ):
            conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, idempotency_key, status)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (episode_id, platform, f"amplify_episode_{episode_id}", f"Listen: {old}", key, status),
            )
        conn.commit()

    amplifier = ContentAmplification(temp_db.db_path)
    assert amplifier.refresh_public_links("https://go.mirrortalkpodcast.com/") == 2
    new = f"https://go.mirrortalkpodcast.com/l/{episode_id}/pinterest"
    with temp_db._connect() as conn:
        rows = {
            str(row[0]): str(row[1])
            for row in conn.execute(
                "SELECT platform, text FROM amplification_posts WHERE episode_id=?",
                (episode_id,),
            ).fetchall()
        }
    assert rows["pinterest"] == f"Listen: {new}"
    assert rows["threads"] == f"Listen: {new}"
    assert old in rows["facebook"]
    assert amplifier.refresh_public_links("https://go.mirrortalkpodcast.com/") == 0


def test_canonical_spotify_episode_url_follows_redirect_chain(monkeypatch):
    from guest_database_manager import social_funnel

    calls = []

    class FakeResponse:
        url = "https://open.spotify.com/episode/5wgPVuUrfuQKhgjYf6WVGs?si=abc"

        def close(self):
            calls.append("closed")

    def fake_get(url, **kwargs):
        calls.append(url)
        assert kwargs["allow_redirects"] is True
        assert kwargs["stream"] is True
        return FakeResponse()

    monkeypatch.setattr(social_funnel.requests, "get", fake_get)
    source = "https://podcasters.spotify.com/pod/show/mirrortalk/episodes/Test-e3pce35"
    assert social_funnel.canonical_spotify_episode_url(source) == (
        "https://open.spotify.com/episode/5wgPVuUrfuQKhgjYf6WVGs"
    )
    assert calls == [source, "closed"]
    assert social_funnel.canonical_spotify_episode_url("https://example.com/episode") == ""


def test_listen_page_embeds_webplayer_and_redirects_directly_to_spotify(temp_db, monkeypatch):
    from guest_database_manager import content_amplification

    canonical = "https://open.spotify.com/episode/5wgPVuUrfuQKhgjYf6WVGs"
    monkeypatch.setattr(
        content_amplification,
        "canonical_spotify_episode_url",
        lambda url, **kwargs: canonical if "podcasters.spotify.com" in str(url) else "",
    )
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Cristine Hull",
        "episode_title": "Spiritual Awakening, Surrender & Ego Management (with Cristine Hull)",
        "category": "Spiritual Growth",
        "release_status": "released",
        "production_status": "released",
        "show_notes_url": "https://mirrortalkpodcast.com/spiritual-awakening/",
    })
    legacy = "https://podcasters.spotify.com/pod/show/mirrortalk/episodes/Test-e3pce35"
    audio = "https://anchor.fm/s/261b1464/podcast/play/126285349/episode.mp3"
    with temp_db._connect() as conn:
        conn.execute(
            """UPDATE episodes
               SET public_episode_url=?, audio_enclosure_url=?, rss_duration_seconds=?,
                   rss_artwork_url=?, published_description=?
               WHERE id=?""",
            (legacy, audio, 2550, "https://example.com/art.jpg",
             "A grounded conversation about surrender, ego and rebuilding an honest life.", episode["id"]),
        )
        conn.commit()
    browser = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        session.headers["User-Agent"] = browser
        landing = session.get(f"{base_url}/listen/{episode['id']}", timeout=10)
        assert landing.status_code == 200
        html = landing.text
        assert '<audio' in html and "data-episode-audio" in html
        assert audio in html
        assert "data-play-episode" in html
        assert "/static/listen.js?v=" in html
        assert "Listen on Spotify" in html
        assert "Listen to this episode" in html
        csp = landing.headers["Content-Security-Policy"]
        assert "default-src 'none'" in csp
        assert "script-src 'self'" in csp
        assert "media-src https:" in csp

        inline_track = session.get(
            f"{base_url}/go",
            params={
                "event": "listen_click", "episode": episode["id"],
                "platform": "landing", "target": "player", "respond": "json",
            },
            timeout=10,
        )
        assert inline_track.status_code == 200
        assert inline_track.json() == {"ok": True}

        spotify = session.get(
            f"{base_url}/go",
            params={
                "event": "listen_click", "episode": episode["id"],
                "platform": "landing", "target": "spotify",
            },
            allow_redirects=False,
            timeout=10,
        )
        assert spotify.status_code == 302
        assert spotify.headers["Location"].startswith(canonical)
        assert "utm_source=landing" in spotify.headers["Location"]

        direct = session.get(
            f"{base_url}/r/amplify",
            params={"episode": episode["id"], "platform": "linkedin", "campaign": "qa"},
            allow_redirects=False,
            timeout=10,
        )
        assert direct.status_code == 302
        assert direct.headers["Location"].startswith(canonical)
        assert "utm_source=linkedin" in direct.headers["Location"]
    with temp_db._connect() as conn:
        stored = conn.execute(
            "SELECT public_episode_url FROM episodes WHERE id=?", (episode["id"],)
        ).fetchone()[0]
    assert stored == canonical


def test_listen_page_uses_rss_cover_audio_fallback_and_share_metadata(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Richard G. Riccardi",
        "episode_title": "When “They” Become “We”: Faith, Belonging & 33 Places of Worship (with Richard G. Riccardi)",
        "category": "Faith",
        "release_status": "released",
        "production_status": "released",
    })
    canonical = "https://open.spotify.com/episode/5eELRFVURCjmwJ6WQQKKPI"
    artwork = "https://example.com/rss-cover.jpg"
    audio = "https://anchor.fm/s/261b1464/podcast/play/127618409/episode.mp3"
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE episodes SET public_episode_url=? WHERE id=?",
            (canonical, episode["id"]),
        )
        conn.execute(
            """INSERT INTO rss_feed_items
               (feed_url, item_key, guid, title, normalized_title, published_at, link,
                enclosure_url, artwork_url, duration_seconds, description, content_hash,
                first_seen_at, last_seen_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
            (
                "https://anchor.fm/s/test/podcast/rss", "fallback-key", "fallback-guid",
                "When “They” Become “We”: Faith, Belonging & 33 Places of Worship",
                "when they become we faith belonging 33 places of worship",
                "2026-10-20T03:00:00Z", canonical, audio, artwork, 3082,
                "A journey through 33 places of worship and what belonging really means.",
                "fallback-hash",
            ),
        )
        conn.commit()
    browser = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"
    with running_server(temp_db.db_path) as base_url:
        response = requests.get(
            f"{base_url}/listen/{episode['id']}",
            headers={"User-Agent": browser},
            timeout=10,
        )
    assert response.status_code == 200
    html = response.text
    assert f'<img class="cover" src="{artwork}"' in html
    assert f'<audio class="native-audio" data-episode-audio controls preload="metadata" src="{audio}"' in html
    assert '<link rel="stylesheet" href="/static/listen.css?v=' in html
    assert '<meta property="og:image" content="https://example.com/rss-cover.jpg">' in html
    assert '<meta name="twitter:card" content="summary_large_image">' in html
    assert '<meta property="og:title"' in html
    assert '<link rel="canonical" href="' in html and f"/listen/{episode['id']}" in html
    assert "data-player-toggle" in html and "data-player-seek" in html
    assert 'data-skip="-15"' in html and 'data-speed' in html
    assert "data-copy-url" in html
    assert "https://twitter.com/intent/tweet?" in html
    assert "https://www.facebook.com/sharer/sharer.php?" in html
    assert "https://www.linkedin.com/sharing/share-offsite/?" in html
    assert "https://wa.me/?" in html
    assert "mailto:?" in html
    assert "A journey through 33 places of worship" in html
    assert "with Richard G. Riccardi" in html
    csp = response.headers["Content-Security-Policy"]
    assert "style-src 'self' 'unsafe-inline'" in csp


def test_listen_page_tracks_player_plays_share_clicks_and_subscribe_intent(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = _episode(service)
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE episodes SET audio_enclosure_url=? WHERE id=?",
            ("https://anchor.fm/s/test/podcast/play/1/episode.mp3", episode["id"]),
        )
        conn.commit()
    browser = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        session.headers["User-Agent"] = browser
        landing = session.get(f"{base_url}/listen/{episode['id']}", timeout=10)
        html = landing.text
        assert "data-play-track=" in html
        assert "event=player_play" in html
        assert "event=share_click" in html
        assert "data-subscribe-track=" in html
        assert "event=subscribe_click" in html
        for event, target in (
            ("player_play", "player"),
            ("share_click", "copy_link"),
            ("share_click", "share_x"),
            ("subscribe_click", "listen_form"),
        ):
            response = session.get(
                f"{base_url}/go",
                params={
                    "event": event, "episode": episode["id"], "platform": "landing",
                    "target": target, "respond": "json",
                },
                timeout=10,
            )
            assert response.status_code == 200
            assert response.json() == {"ok": True}
    summary = service.funnel.summary()
    assert summary["events"]["player_play"]["unique_valid"] == 1
    assert summary["events"]["share_click"]["unique_valid"] == 2
    assert summary["events"]["subscribe_click"]["unique_valid"] == 1
    assert "landing_to_player_play" in summary["conversion_rates_pct"]
    assert "landing_to_share_click" in summary["conversion_rates_pct"]
