"""HTTP-level authentication, authorization, CSRF, and header regression tests."""

from __future__ import annotations

from contextlib import contextmanager
import base64
import hashlib
import hmac
import json
from threading import Thread
import time
from unittest.mock import patch

import requests

from guest_database_manager.podcast_analytics_connectors import COLLECTOR_TOKEN_ENV
from guest_database_manager.web_interface import (
    DASHBOARD_PASSWORD_ENV_VAR,
    DASHBOARD_ROLE_ENV_VAR,
    DASHBOARD_SESSION_SECRET_ENV_VAR,
    DASHBOARD_USERNAME_ENV_VAR,
    DASHBOARD_USERS_ENV_VAR,
    DEPLOYMENT_ENV_VAR,
    GuestWebService,
    PUBLIC_URL_ENV_VAR,
    GuestThreadingHTTPServer,
    create_web_server,
)


def test_web_server_accept_backlog_supports_browser_api_bursts():
    assert GuestThreadingHTTPServer.request_queue_size >= 128
    assert GuestThreadingHTTPServer.daemon_threads is True


def test_production_refuses_weak_auth_configuration(monkeypatch, temp_db):
    monkeypatch.setenv(DEPLOYMENT_ENV_VAR, "production")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "too-short")
    monkeypatch.setenv(PUBLIC_URL_ENV_VAR, "https://app.example.com")
    try:
        create_web_server(host="127.0.0.1", port=0, db_path=temp_db.db_path)
    except RuntimeError as exc:
        assert "at least 32 characters" in str(exc)
    else:
        raise AssertionError("production accepted a weak session secret")


def test_production_refuses_non_https_public_origin(monkeypatch, temp_db):
    monkeypatch.setenv(DEPLOYMENT_ENV_VAR, "production")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "x" * 40)
    monkeypatch.setenv(PUBLIC_URL_ENV_VAR, "http://app.example.com")
    try:
        create_web_server(host="127.0.0.1", port=0, db_path=temp_db.db_path)
    except RuntimeError as exc:
        assert "HTTPS origin" in str(exc)
    else:
        raise AssertionError("production accepted a non-HTTPS public origin")


@contextmanager
def running_server(db_path):
    # Avoid environment DNS delays from HTTPServer's cosmetic server-name lookup.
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


def configure_auth(monkeypatch, *, role="admin"):
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "producer")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "correct horse")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "integration-signing-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, role)


def login(session, base_url):
    return session.post(
        f"{base_url}/api/dashboard/login",
        json={"username": "producer", "password": "correct horse"},
        timeout=5,
    )


def test_login_issues_signed_session_and_security_headers(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        response = login(session, base_url)

        assert response.status_code == 200
        assert session.cookies.get("dashboard_session")
        assert session.cookies.get("dashboard_csrf")
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_listen_page_sends_a_single_content_security_policy_header(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {"guest_name": "Jordan", "guest_email": "jordan@example.com", "episode_title": "Purpose",
         "release_status": "released", "release_date": "2026-01-01"}
    )
    with running_server(temp_db.db_path) as base_url:
        response = requests.get(f"{base_url}/listen/{episode['id']}", timeout=5)

    assert response.status_code == 200
    policies = response.raw.headers.getlist("Content-Security-Policy")
    assert len(policies) == 1
    assert "default-src 'none'" in policies[0]


def test_newsletter_dashboard_and_prefetch_safe_unsubscribe_http(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    service = GuestWebService(temp_db.db_path)
    service.newsletter.import_wordpress_csv(
        "Email,Name,Email subscription\nreader@example.com,Reader,Subscribed\n",
        actor="tester",
    )
    with temp_db._connect() as conn:
        token = conn.execute(
            "SELECT unsubscribe_token FROM newsletter_subscribers WHERE normalized_email = 'reader@example.com'"
        ).fetchone()[0]
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        page = session.get(f"{base_url}/newsletter", timeout=5)
        assert page.status_code == 200
        assert "Newsletter" in page.text
        assert "Newsletter analytics" in page.text
        dashboard = session.get(f"{base_url}/api/newsletter/dashboard", timeout=5)
        assert dashboard.status_code == 200
        assert dashboard.json()["summary"]["subscribers_active"] == 1
        assert dashboard.json()["analytics"]["audience"]["active_subscribers"] == 1
        assert dashboard.json()["analytics"]["campaigns"]["delivery_rate_pct"] is None

        # Email scanners prefetch links with GET; that must not unsubscribe anyone.
        preview = requests.get(
            f"{base_url}/newsletter/unsubscribe?token={token}", timeout=5
        )
        assert preview.status_code == 200
        assert "Confirm that you want to stop newsletter emails" in preview.text
        with temp_db._connect() as conn:
            assert conn.execute(
                "SELECT status FROM newsletter_subscribers WHERE normalized_email = 'reader@example.com'"
            ).fetchone()[0] == "subscribed"

        sent = requests.post(
            f"{base_url}/newsletter/unsubscribe",
            data={"token": token}, timeout=5,
        )
        assert sent.status_code == 200
        assert "You have been unsubscribed" in sent.text
    with temp_db._connect() as conn:
        assert conn.execute(
            "SELECT status FROM newsletter_subscribers WHERE normalized_email = 'reader@example.com'"
        ).fetchone()[0] == "unsubscribed"


def test_newsletter_tracking_and_resend_webhook_http(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    service.newsletter.import_wordpress_csv(
        "Email,Name,Email subscription\nreader@example.com,Reader,Subscribed\n",
        actor="tester",
    )
    with temp_db._connect() as conn:
        subscriber_id = conn.execute(
            "SELECT id FROM newsletter_subscribers WHERE normalized_email='reader@example.com'"
        ).fetchone()[0]
        cursor = conn.execute(
            "INSERT INTO newsletter_campaigns (subject, body_text, status) VALUES ('Tracked', 'Body', 'sent')"
        )
        campaign_id = int(cursor.lastrowid)
        cursor = conn.execute(
            """INSERT INTO newsletter_campaign_recipients
               (campaign_id, subscriber_id, email, normalized_email, name, status)
               VALUES (?, ?, 'reader@example.com', 'reader@example.com', 'Reader', 'sent')""",
            (campaign_id, subscriber_id),
        )
        recipient_id = int(cursor.lastrowid)
        conn.commit()
    click_url = service.newsletter.tracking_url(
        "click", campaign_id, recipient_id, "https://example.com/episode?utm_source=newsletter"
    )
    open_url = service.newsletter.tracking_url("open", campaign_id, recipient_id)
    secret_bytes = b"webhook-secret"
    webhook_secret = "whsec_" + base64.b64encode(secret_bytes).decode()
    monkeypatch.setenv("MIRROR_TALK_RESEND_WEBHOOK_SECRET", webhook_secret)
    payload = json.dumps({
        "type": "email.bounced",
        "created_at": "2026-12-21T12:00:00Z",
        "data": {"email_id": "resend-http-bounce-1", "to": ["reader@example.com"]},
    }, separators=(",", ":")).encode()
    timestamp = int(time.time())
    message_id = "msg_bounce_http_1"
    signature = base64.b64encode(hmac.new(
        secret_bytes, f"{message_id}.{timestamp}.".encode() + payload, hashlib.sha256
    ).digest()).decode()
    headers = {
        "svix-id": message_id,
        "svix-timestamp": str(timestamp),
        "svix-signature": f"v1,{signature}",
        "Content-Type": "application/json",
    }
    browser = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"
    with running_server(temp_db.db_path) as base_url:
        local_click_url = click_url.replace(
            "https://go.mirrortalkpodcast.com", base_url
        )
        local_open_url = open_url.replace(
            "https://go.mirrortalkpodcast.com", base_url
        )
        click = requests.get(
            local_click_url, headers={"User-Agent": browser}, allow_redirects=False, timeout=5
        )
        assert click.status_code == 302
        assert click.headers["Location"] == "https://example.com/episode?utm_source=newsletter"
        pixel = requests.get(local_open_url, headers={"User-Agent": browser}, timeout=5)
        assert pixel.status_code == 200
        assert pixel.headers["Content-Type"] == "image/gif"
        bad = requests.get(local_click_url.replace("&s=", "&s=bad"), allow_redirects=False, timeout=5)
        assert bad.status_code == 400
        webhook = requests.post(
            f"{base_url}/api/webhooks/resend", data=payload, headers=headers, timeout=5
        )
        assert webhook.status_code == 200
        assert webhook.json()["newsletter_suppressed"] == 1
    assert service.newsletter.summary()["subscribers_active"] == 0
    assert service.newsletter.summary()["suppression_reasons"]["resend_bounced"] == 1
    analytics = service.newsletter.analytics()
    assert analytics["campaigns"]["engagement"]["unique_clicks"] == 1
    assert analytics["campaigns"]["engagement"]["unique_opens"] == 1
    assert analytics["tracking"]["resend_webhook_configured"] is True


def test_backup_failure_does_not_expose_internal_exception(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    secret_detail = "database path /private/production.db"

    def fail_backup(_service):
        raise RuntimeError(secret_detail)

    monkeypatch.setattr(GuestWebService, "export_system_backup", fail_backup)
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        response = session.post(
            f"{base_url}/api/system/backup",
            json={},
            headers={"X-CSRF-Token": session.cookies["dashboard_csrf"]},
            timeout=5,
        )

        assert response.status_code == 500
        assert response.json() == {
            "error": "Backup generation failed. Please try again or contact an administrator."
        }
        assert secret_detail not in response.text


def test_login_rejects_scheme_relative_redirect(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        response = session.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "producer", "password": "correct horse", "next": "//evil.example/path"},
            timeout=5,
        )
        assert response.status_code == 200
        assert response.json()["redirect_to"] == "/dashboard"


def test_public_recovery_is_rate_limited(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    with running_server(temp_db.db_path) as base_url:
        statuses = [
            requests.post(
                f"{base_url}/api/account-recovery",
                json={"token": "invalid", "password": "Strong unrelated pass 42"}, timeout=5,
            ).status_code
            for _ in range(7)
        ]
        assert statuses[:6] == [400] * 6
        assert statuses[6] == 429


def test_health_and_readiness_are_public_and_truthful(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    with running_server(temp_db.db_path) as base_url:
        health = requests.get(f"{base_url}/healthz", timeout=5)
        readiness = requests.get(f"{base_url}/readyz", timeout=5)

        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert readiness.status_code == 200
        assert readiness.json()["status"] == "ready"


def test_podcast_release_readiness_is_admin_only_and_fails_closed(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    with running_server(temp_db.db_path) as base_url:
        unauthorized = requests.get(
            f"{base_url}/api/podcast-reach/release-readiness", timeout=5
        )
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        authorized = session.get(
            f"{base_url}/api/podcast-reach/release-readiness", timeout=5
        )

        assert unauthorized.status_code == 401
        assert authorized.status_code == 200
        assert authorized.json()["status"] == "not_ready"
        assert authorized.json()["blocker_count"] > 0


def test_podcast_reach_refresh_is_admin_only_and_returns_safe_source_states(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    monkeypatch.setattr(
        GuestWebService,
        "refresh_podcast_reach",
        lambda _service, *, actor: {
            "public_distribution": {"status": "completed"},
            "youtube": {"status": "needs_setup"},
            "openpodcast": {"status": "not_configured"},
            "local_collectors": {"configured": False},
            "actor": actor,
        },
    )
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        response = session.post(
            f"{base_url}/api/podcast-reach/refresh",
            json={},
            headers={"X-CSRF-Token": session.cookies["dashboard_csrf"]},
            timeout=5,
        )

        assert response.status_code == 200
        assert response.json()["public_distribution"]["status"] == "completed"
        assert response.json()["youtube"]["status"] == "needs_setup"


def test_cookie_authenticated_write_requires_matching_csrf(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200

        rejected = session.post(
            f"{base_url}/api/guests",
            json={"full_name": "Protected Guest", "email": "protected@example.com"},
            timeout=5,
        )
        assert rejected.status_code == 403


def test_duplicate_review_http_requires_login_admin_and_csrf(monkeypatch, temp_db, tmp_path):
    calls = []
    monkeypatch.setattr(
        GuestWebService, "preview_action_queue_duplicates",
        lambda _service: {"episode_actions": 0, "candidates": []},
    )
    def approve(_service, payload, *, actor):
        calls.append((payload, actor))
        return {"episode_id": payload["episode_id"]}

    monkeypatch.setattr(GuestWebService, "archive_action_queue_duplicate", approve)
    configure_auth(monkeypatch, role="operator")
    with running_server(str(tmp_path / "admin.db")) as base_url:
        url = f"{base_url}/api/action-queue/duplicate-review"
        assert requests.get(url, timeout=5).status_code == 401
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        assert session.get(url, timeout=5).json()["candidates"] == []
        assert session.post(url, json={"episode_id": 1},
                            headers={"X-CSRF-Token": session.cookies["dashboard_csrf"]},
                            timeout=5).status_code == 403
    configure_auth(monkeypatch, role="admin")
    with running_server(temp_db.db_path) as base_url:
        url = f"{base_url}/api/action-queue/duplicate-review"
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        assert session.post(url, json={"episode_id": 1}, timeout=5).status_code == 403
        assert session.post(url, json={"episode_id": 1},
                            headers={"X-CSRF-Token": session.cookies["dashboard_csrf"]},
                            timeout=5).status_code == 200
    assert calls == [({"episode_id": 1}, "producer")]


def test_growth_intelligence_api_requires_auth_csrf_and_is_idempotent(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    episode_id, _ = temp_db.upsert_episode({"guest_name": "Growth API Guest", "episode_title": "Healing Trauma"})
    observation = {
        "episode_id": episode_id,
        "provider": "youtube",
        "metric_name": "organic_reach",
        "metric_value": 900,
        "traffic_scope": "organic",
        "period_start": "2026-09-01",
        "period_end": "2026-09-07",
        "source_reference": "youtube-export.csv",
    }
    with running_server(temp_db.db_path) as base_url:
        assert requests.get(f"{base_url}/api/growth-intelligence", timeout=5).status_code == 401
        assert requests.get(f"{base_url}/api/exceptions", timeout=5).status_code == 401
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        assert session.post(
            f"{base_url}/api/growth-intelligence/preview",
            json={"csv_text": "metric,value,start,end\norganic_reach,900,2026-09-01,2026-09-07"},
            timeout=5,
        ).status_code == 403
        assert session.post(f"{base_url}/api/growth-intelligence/observations", json={"observations": [observation]}, timeout=5).status_code == 403
        csrf = {"X-CSRF-Token": session.cookies["dashboard_csrf"]}
        preview = session.post(
            f"{base_url}/api/growth-intelligence/preview",
            json={
                "csv_text": "episode_id,metric,value,start,end\n"
                f"{episode_id},organic_reach,900,2026-09-01,2026-09-07",
                "provider": "youtube",
                "source_reference": "youtube-export.csv",
            },
            headers=csrf,
            timeout=5,
        )
        imported = session.post(f"{base_url}/api/growth-intelligence/observations", json={"observations": [observation]}, headers=csrf, timeout=5)
        duplicate = session.post(f"{base_url}/api/growth-intelligence/observations", json={"observations": [observation]}, headers=csrf, timeout=5)
        dashboard = session.get(f"{base_url}/api/growth-intelligence", timeout=5)

        assert preview.status_code == 200
        assert preview.json()["summary"]["ready"] == 1
        assert imported.status_code == 201
        assert imported.json()["inserted"] == 1
        assert duplicate.json()["duplicates"] == 1
        assert dashboard.json()["reach"]["organic"] == 900
        exceptions = session.get(f"{base_url}/api/exceptions", timeout=5)
        assert exceptions.status_code == 200
        assert "items" in exceptions.json()

        accepted = session.post(
            f"{base_url}/api/guests",
            json={"full_name": "Protected Guest", "email": "protected@example.com"},
            headers={"X-CSRF-Token": session.cookies["dashboard_csrf"]},
            timeout=5,
        )
        assert accepted.status_code == 201


def test_local_collector_endpoint_uses_scoped_bearer_not_dashboard_cookie(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    token = "local-collector-token-with-at-least-thirty-two-characters"
    monkeypatch.setenv(COLLECTOR_TOKEN_ENV, token)
    with running_server(temp_db.db_path) as base_url:
        rejected_registration = requests.post(
            f"{base_url}/api/analytics-connectors/local/register",
            json={"provider": "spotify"}, headers={"Authorization": "Bearer wrong"}, timeout=5,
        )
        registered = requests.post(
            f"{base_url}/api/analytics-connectors/local/register",
            json={"provider": "spotify"},
            headers={"Authorization": f"Bearer {token}"}, timeout=5,
        )
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        csrf = {"X-CSRF-Token": session.cookies["dashboard_csrf"]}
        configured = session.post(
            f"{base_url}/api/analytics-connectors/local/configure",
            json={"provider": "spotify", "enabled": True}, headers=csrf, timeout=5,
        )
        assert configured.status_code == 200
        payload = {
            "provider": "spotify",
            "source_reference": "spotify-overview.csv",
            "csv_text": (
                "Date,Plays & downloads,Plays (on Spotify),Downloads (everywhere else),Audience,"
                "Audience (on Spotify),Audience (everywhere else)\n9/24/2026,12,9,3,4,2,2"
            ),
        }
        rejected = requests.post(
            f"{base_url}/api/analytics-connectors/local/ingest",
            json=payload, headers={"Authorization": "Bearer wrong"}, timeout=5,
        )
        accepted = requests.post(
            f"{base_url}/api/analytics-connectors/local/ingest",
            json=payload, headers={"Authorization": f"Bearer {token}"}, timeout=5,
        )

        assert rejected_registration.status_code == 400
        assert registered.status_code == 201
        assert registered.json()["status"] == "waiting"
        assert rejected.status_code == 400
        assert accepted.status_code == 201
        assert accepted.json()["inserted"] == 3


def test_operator_can_reject_scheduling_recommendation_with_audited_reason(monkeypatch, temp_db):
    configure_auth(monkeypatch, role="operator")
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "HTTP Feedback Guest",
            "episode_title": "HTTP Feedback Episode",
            "production_status": "ready",
            "promotion_status": "ready",
        }
    )
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        response = session.post(
            f"{base_url}/api/episodes/{episode_id}/recommendation-feedback",
            json={
                "action": "rejected",
                "reason": "Too similar to a recent episode",
                "idempotency_key": "http-reject-1",
            },
            headers={"X-CSRF-Token": session.cookies["dashboard_csrf"]},
            timeout=5,
        )

        assert response.status_code == 200
        assert response.json()["state"] == "rejected"
        planning = session.get(f"{base_url}/api/planning", timeout=5).json()
        assert episode_id not in {item["id"] for item in planning["recommendations"]}
        assert episode_id in {item["id"] for item in planning["rejected_recommendations"]}
        event = temp_db.list_audit_events("episode", episode_id)[0]
        assert event["event_type"] == "recommendation_rejected"
        assert event["actor"] == "producer"


def test_learning_routes_enforce_operator_and_admin_boundaries(monkeypatch, temp_db):
    configure_auth(monkeypatch, role="operator")
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        csrf = {"X-CSRF-Token": session.cookies["dashboard_csrf"]}

        assert session.get(f"{base_url}/api/recommendation-learning", timeout=5).status_code == 200
        evaluation = session.post(
            f"{base_url}/api/recommendation-learning/evaluate", json={}, headers=csrf, timeout=5
        )
        forbidden = session.post(
            f"{base_url}/api/recommendation-learning/settings",
            json={"automation_enabled": False, "kill_switch": True}, headers=csrf, timeout=5,
        )

        assert evaluation.status_code == 200
        assert evaluation.json()["status"] == "insufficient_data"
        assert forbidden.status_code == 403


def test_admin_can_update_bounded_learning_safety_settings(monkeypatch, temp_db):
    configure_auth(monkeypatch, role="admin")
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200
        response = session.post(
            f"{base_url}/api/recommendation-learning/settings",
            json={
                "automation_enabled": False,
                "kill_switch": True,
                "min_samples": 40,
                "min_uplift": 0.05,
                "max_weight_change": 0.2,
            },
            headers={"X-CSRF-Token": session.cookies["dashboard_csrf"]}, timeout=5,
        )

        assert response.status_code == 200
        assert response.json()["min_samples"] == 40
        assert response.json()["kill_switch"] == 1


def test_versioned_assets_cache_but_private_api_does_not(monkeypatch, temp_db):
    configure_auth(monkeypatch)
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200

        asset = session.get(f"{base_url}/static/app.js?v=contract-test", timeout=5)
        private_api = session.get(f"{base_url}/api/guests?skip_enrichment=true", timeout=5)

        assert asset.status_code == 200
        assert "immutable" in asset.headers["Cache-Control"]
        assert private_api.status_code == 200
        assert "no-store" in private_api.headers["Cache-Control"]


def test_newsletter_cron_trigger_requires_secret_and_respects_autopilot(monkeypatch, temp_db):
    monkeypatch.delenv("MIRROR_TALK_NEWSLETTER_CRON_SECRET", raising=False)
    with running_server(temp_db.db_path) as base_url:
        unconfigured = requests.post(
            f"{base_url}/api/newsletter/automation/cron", timeout=5,
        )
        assert unconfigured.status_code == 503

        monkeypatch.setenv("MIRROR_TALK_NEWSLETTER_CRON_SECRET", "cron-secret-value")
        missing = requests.post(f"{base_url}/api/newsletter/automation/cron", timeout=5)
        wrong = requests.post(
            f"{base_url}/api/newsletter/automation/cron",
            headers={"X-Newsletter-Cron-Secret": "wrong-secret"}, timeout=5,
        )
        valid = requests.post(
            f"{base_url}/api/newsletter/automation/cron",
            headers={"X-Newsletter-Cron-Secret": "cron-secret-value"}, timeout=5,
        )

        assert missing.status_code == 401
        assert wrong.status_code == 401
        assert valid.status_code == 200
        assert valid.json()["status"] == "disabled"


def test_legacy_public_domain_redirects_browser_links_and_preserves_health_and_apis(monkeypatch, temp_db):
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.com")
    with running_server(temp_db.db_path) as base_url:
        legacy = {"Host": "guest-processing-production.up.railway.app"}

        link = requests.get(
            f"{base_url}/l/123/newsletter?utm_source=old-email",
            headers=legacy, allow_redirects=False, timeout=5,
        )
        unsubscribe = requests.get(
            f"{base_url}/newsletter/unsubscribe?token=legacy-token",
            headers=legacy, allow_redirects=False, timeout=5,
        )
        static_head = requests.head(
            f"{base_url}/static/mirror-talk-logo.png",
            headers=legacy, allow_redirects=False, timeout=5,
        )
        health = requests.get(
            f"{base_url}/healthz", headers=legacy, allow_redirects=False, timeout=5,
        )
        tracking = requests.get(
            f"{base_url}/api/newsletter/track/open?c=1&r=1&s=bad",
            headers=legacy, allow_redirects=False, timeout=5,
        )
        one_click = requests.post(
            f"{base_url}/newsletter/unsubscribe",
            data={"token": "bad", "List-Unsubscribe": "One-Click"},
            headers=legacy, allow_redirects=False, timeout=5,
        )
        canonical = requests.get(
            f"{base_url}/healthz",
            headers={"Host": "go.mirrortalkpodcast.com"},
            allow_redirects=False, timeout=5,
        )

        assert link.status_code == 301
        assert link.headers["Location"] == "https://go.mirrortalkpodcast.com/l/123/newsletter?utm_source=old-email"
        assert unsubscribe.status_code == 301
        assert unsubscribe.headers["Location"].startswith(
            "https://go.mirrortalkpodcast.com/newsletter/unsubscribe?token="
        )
        assert static_head.status_code == 301
        assert static_head.headers["Location"] == "https://go.mirrortalkpodcast.com/static/mirror-talk-logo.png"
        assert health.status_code == 200
        assert tracking.status_code != 301
        assert one_click.status_code != 301
        assert canonical.status_code == 200


def test_static_assets_and_healthz_support_head(monkeypatch, temp_db):
    with running_server(temp_db.db_path) as base_url:
        head = requests.head(f"{base_url}/static/mirror-talk-logo.png", timeout=5)
        get = requests.get(f"{base_url}/static/mirror-talk-logo.png", timeout=5)
        missing_head = requests.head(f"{base_url}/static/does-not-exist.png", timeout=5)
        health_head = requests.head(f"{base_url}/healthz", timeout=5)

        assert head.status_code == 200
        assert head.headers["Content-Type"] == "image/png"
        assert int(head.headers["Content-Length"]) == len(get.content) > 0
        assert head.content == b""
        assert missing_head.status_code == 404
        assert missing_head.content == b""
        assert health_head.status_code == 200
        assert int(health_head.headers["Content-Length"]) > 0
        assert health_head.content == b""


def test_viewer_session_cannot_write(monkeypatch, temp_db):
    configure_auth(monkeypatch, role="viewer")
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert login(session, base_url).status_code == 200

        response = session.post(
            f"{base_url}/api/guests",
            json={"full_name": "Blocked Guest"},
            headers={"X-CSRF-Token": session.cookies["dashboard_csrf"]},
            timeout=5,
        )
        assert response.status_code == 403
        assert "permissions" in response.json()["error"].lower()


def test_multi_user_roles_are_resolved_per_identity(monkeypatch, temp_db):
    monkeypatch.delenv(DASHBOARD_USERNAME_ENV_VAR, raising=False)
    monkeypatch.delenv(DASHBOARD_PASSWORD_ENV_VAR, raising=False)
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "integration-signing-secret")
    monkeypatch.setenv(
        DASHBOARD_USERS_ENV_VAR,
        json.dumps(
            {
                "assistant": {"password": "read only", "role": "viewer"},
                "producer": {"password": "can operate", "role": "operator"},
            }
        ),
    )
    with running_server(temp_db.db_path) as base_url:
        viewer = requests.Session()
        operator = requests.Session()
        assert viewer.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "assistant", "password": "read only"},
            timeout=5,
        ).status_code == 200
        assert operator.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "producer", "password": "can operate"},
            timeout=5,
        ).status_code == 200

        viewer_write = viewer.post(
            f"{base_url}/api/guests",
            json={"full_name": "Viewer Blocked"},
            headers={"X-CSRF-Token": viewer.cookies["dashboard_csrf"]},
            timeout=5,
        )
        operator_write = operator.post(
            f"{base_url}/api/guests",
            json={"full_name": "Assigned Guest", "owner": "producer"},
            headers={"X-CSRF-Token": operator.cookies["dashboard_csrf"]},
            timeout=5,
        )

        assert viewer_write.status_code == 403
        assert operator_write.status_code == 201


def test_super_admin_can_create_suspend_and_recover_accounts(monkeypatch, temp_db):
    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "mt_admin")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "legacy admin password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "integration-signing-secret")
    with running_server(temp_db.db_path) as base_url:
        admin = requests.Session()
        assert admin.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "mt_admin", "password": "legacy admin password"}, timeout=5,
        ).status_code == 200
        assert admin.get(f"{base_url}/api/dashboard/session", timeout=5).json()["role"] == "super_admin"
        csrf = {"X-CSRF-Token": admin.cookies["dashboard_csrf"]}

        created = admin.post(
            f"{base_url}/api/accounts",
            json={"username": "new-producer", "email": "producer@example.com", "role": "operator"},
            headers=csrf, timeout=5,
        )
        assert created.status_code == 201
        account_id = created.json()["account"]["id"]
        token = created.json()["invitation_url"].split("token=", 1)[1]

        reset = requests.post(
            f"{base_url}/api/account-recovery", json={"token": token, "password": "Recovered pass 84"}, timeout=5,
        )
        assert reset.status_code == 200
        member = requests.Session()
        assert member.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "new-producer", "password": "Recovered pass 84"}, timeout=5,
        ).status_code == 200

        member_csrf = {"X-CSRF-Token": member.cookies["dashboard_csrf"]}
        changed = member.post(
            f"{base_url}/api/account/password",
            json={"current_password": "Recovered pass 84", "new_password": "Stronger private pass 126"},
            headers=member_csrf, timeout=5,
        )
        assert changed.status_code == 200
        assert member.get(f"{base_url}/api/dashboard/session", timeout=5).status_code == 401
        member = requests.Session()
        assert member.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "new-producer", "password": "Stronger private pass 126"}, timeout=5,
        ).status_code == 200

        suspended = admin.post(
            f"{base_url}/api/accounts/{account_id}", json={"is_active": False}, headers=csrf, timeout=5,
        )
        assert suspended.status_code == 200
        assert member.get(f"{base_url}/api/dashboard/session", timeout=5).status_code == 401
