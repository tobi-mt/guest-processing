from contextlib import contextmanager
from threading import Thread

import requests

from guest_database_manager.web_interface import create_web_server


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


def test_amplification_redirect_records_click_and_preserves_utm(temp_db):
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Redirect Guest",
            "episode_title": "Redirect Episode",
            "show_notes_url": "https://example.com/episodes/redirect",
            "release_status": "released",
            "production_status": "released",
        }
    )
    with running_server(temp_db.db_path) as base_url:
        response = requests.get(
            f"{base_url}/r/amplify",
            params={"episode": episode_id, "platform": "linkedin", "campaign": "qa_verify"},
            allow_redirects=False,
            timeout=5,
        )

    assert response.status_code == 302
    location = response.headers["Location"]
    assert location.startswith("https://example.com/episodes/redirect")
    assert "utm_source=linkedin" in location
    assert "utm_campaign=qa_verify" in location
    with temp_db._connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM amplification_clicks WHERE episode_id = ? AND platform = 'linkedin'",
            (episode_id,),
        ).fetchone()[0]
    assert count == 1


def test_short_amplification_link_redirects_and_supports_every_social_platform(temp_db):
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Short Link Guest",
            "episode_title": "Short Link Episode",
            "show_notes_url": "https://example.com/episodes/short",
            "release_status": "released",
            "production_status": "released",
        }
    )
    with running_server(temp_db.db_path) as base_url:
        short = requests.get(
            f"{base_url}/l/{episode_id}/instagram",
            allow_redirects=False,
            timeout=5,
        )
        assert short.status_code == 302
        assert "/r/amplify?" in short.headers["Location"]
        assert "platform=instagram" in short.headers["Location"]

        for platform in (
            "linkedin", "instagram", "facebook", "threads", "bluesky", "x",
            "pinterest", "tumblr", "mastodon", "reddit", "medium", "substack",
            "flipboard", "telegram", "discord", "wordpress", "youtube",
        ):
            short_platform = requests.get(
                f"{base_url}/l/{episode_id}/{platform}",
                allow_redirects=False,
                timeout=5,
            )
            assert short_platform.status_code == 302, platform
            assert f"platform={platform}" in short_platform.headers["Location"], platform
            response = requests.get(
                f"{base_url}/r/amplify",
                params={"episode": episode_id, "platform": platform},
                allow_redirects=False,
                timeout=5,
            )
            assert response.status_code == 302, platform
            assert "utm_source=" + platform in response.headers["Location"]


def test_amplification_link_falls_back_to_the_listen_page_when_episode_has_no_url(temp_db):
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Fallback Guest",
            "episode_title": "Fallback Episode",
            "release_status": "released",
            "production_status": "released",
        }
    )
    with running_server(temp_db.db_path) as base_url:
        response = requests.get(
            f"{base_url}/r/amplify",
            params={"episode": episode_id, "platform": "linkedin"},
            allow_redirects=False,
            timeout=5,
        )
    assert response.status_code == 302
    assert response.headers["Location"].startswith("https://mirrortalkpodcast.com/listen/")


def test_amplification_carousel_endpoints_and_signed_media_links(monkeypatch, temp_db):
    from io import BytesIO

    from PIL import Image

    from guest_database_manager.web_interface import (
        DASHBOARD_PASSWORD_ENV_VAR,
        DASHBOARD_ROLE_ENV_VAR,
        DASHBOARD_SESSION_SECRET_ENV_VAR,
        DASHBOARD_USERNAME_ENV_VAR,
        GuestWebService,
    )

    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "carousel-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "carousel-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "carousel-signing-secret")

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Carousel Guest",
            "episode_title": "A Carousel Episode",
            "category": "Healing",
            "show_notes_url": "https://example.com/episodes/carousel",
            "release_status": "released",
            "production_status": "released",
        }
    )
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        login = session.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "carousel-tester", "password": "local-password"},
            timeout=10,
        )
        assert login.status_code == 200
        manifest = session.get(
            f"{base_url}/api/amplification/{episode['id']}/carousel?platform=instagram",
            timeout=10,
        )
        assert manifest.status_code == 200
        payload = manifest.json()
        assert payload["slide_count"] == 5
        assert payload["slides"][0]["kind"] == "cover"
        assert payload["slides"][0]["image_path"].endswith("/carousel/0.png?platform=instagram")

        slide_response = session.get(f"{base_url}{payload['slides'][2]['image_path']}", timeout=30)
        assert slide_response.status_code == 200
        assert slide_response.headers["Content-Type"].startswith("image/png")
        assert Image.open(BytesIO(slide_response.content)).size == (1080, 1350)

        missing = session.get(
            f"{base_url}/api/amplification/{episode['id']}/carousel/9.png?platform=instagram",
            timeout=10,
        )
        assert missing.status_code == 404

        signed = service.social_media.signed_carousel_path(episode["id"], "mastodon", 1)
        public = requests.get(f"{base_url}{signed}", timeout=30)
        assert public.status_code == 200
        assert public.headers["Content-Type"].startswith("image/png")
        assert Image.open(BytesIO(public.content)).size == (1200, 675)

        tampered = signed.replace("/1/", "/2/", 1)
        rejected = requests.get(f"{base_url}{tampered}", timeout=10)
        assert rejected.status_code == 403

        signed_jpeg = service.social_media.signed_carousel_path(episode["id"], "instagram", 0, jpeg=True)
        assert signed_jpeg.endswith(".jpg")
        jpeg_response = requests.get(f"{base_url}{signed_jpeg}", timeout=30)
        assert jpeg_response.status_code == 200
        assert jpeg_response.headers["Content-Type"].startswith("image/jpeg")
        assert jpeg_response.content[:2] == b"\xff\xd8"
        assert Image.open(BytesIO(jpeg_response.content)).size == (1080, 1350)

        head_response = requests.head(f"{base_url}{signed_jpeg}", timeout=10)
        assert head_response.status_code == 200
        assert head_response.headers["Content-Type"].startswith("image/jpeg")
        assert int(head_response.headers["Content-Length"]) == len(jpeg_response.content)
        assert head_response.content == b""

        anonymous = requests.get(
            f"{base_url}/api/amplification/{episode['id']}/carousel?platform=instagram",
            timeout=10,
        )
        assert anonymous.status_code == 401


def test_pipeline_health_endpoint_reports_workers_and_publish_queue(monkeypatch, temp_db):
    from guest_database_manager.web_interface import (
        DASHBOARD_PASSWORD_ENV_VAR,
        DASHBOARD_ROLE_ENV_VAR,
        DASHBOARD_SESSION_SECRET_ENV_VAR,
        DASHBOARD_USERNAME_ENV_VAR,
    )

    monkeypatch.setenv(DASHBOARD_USERNAME_ENV_VAR, "health-tester")
    monkeypatch.setenv(DASHBOARD_PASSWORD_ENV_VAR, "local-password")
    monkeypatch.setenv(DASHBOARD_SESSION_SECRET_ENV_VAR, "health-test-secret")
    monkeypatch.setenv(DASHBOARD_ROLE_ENV_VAR, "admin")
    with running_server(temp_db.db_path) as base_url:
        session = requests.Session()
        assert session.post(
            f"{base_url}/api/dashboard/login",
            json={"username": "health-tester", "password": "local-password"},
            timeout=10,
        ).status_code == 200
        response = session.get(f"{base_url}/api/system/pipelines/health", timeout=10)
        assert response.status_code == 200
        payload = response.json()
        assert "workers" in payload
        assert "amplification_publisher" in payload["workers"]
        assert "social_studio_publisher" in payload["workers"]
        assert "settings" in payload["amplification"]
        assert "today" in payload["amplification"]["queue"]
        anonymous = requests.get(f"{base_url}/api/system/pipelines/health", timeout=10)
        assert anonymous.status_code == 401
