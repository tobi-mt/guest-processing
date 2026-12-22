"""Pinterest and Tumblr OAuth, publishing, and draft integration coverage."""

from __future__ import annotations

import base64
import json
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from PIL import Image


class FakeResponse:
    def __init__(self, payload=None, status=200, headers=None):
        self._payload = payload if payload is not None else {}
        self.status_code = status
        self.ok = 200 <= status < 300
        self.headers = headers or {}

    def json(self):
        return self._payload


def _png() -> bytes:
    image = Image.new("RGB", (60, 90), (190, 80, 40))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_pinterest_oauth_and_publisher_pin_payload(monkeypatch):
    from guest_database_manager.social_providers import PinterestOAuth, PinterestPublisher

    calls = []

    def fake_post(url, **kwargs):
        calls.append(("post", url, kwargs))
        if url.endswith("/oauth/token"):
            assert kwargs["auth"] == ("client-1", "secret-1")
            if kwargs["data"].get("grant_type") == "refresh_token":
                return FakeResponse({"access_token": "new-token", "refresh_token": "new-refresh", "expires_in": 3600})
            return FakeResponse({"access_token": "pin-token", "refresh_token": "pin-refresh", "expires_in": 3600, "scope": "pins:write"})
        if url.endswith("/v5/pins"):
            return FakeResponse({"id": "pin-123"}, status=201)
        raise AssertionError(f"unexpected post {url}")

    def fake_get(url, **kwargs):
        calls.append(("get", url, kwargs))
        if url.endswith("/v5/user_account"):
            return FakeResponse({"id": "u-1", "username": "mirrortalk"})
        if url.endswith("/v5/boards"):
            return FakeResponse({"items": [
                {"id": "board-other", "name": "Other", "privacy": "PUBLIC"},
                {"id": "board-mt", "name": "Mirror Talk Podcast", "privacy": "PUBLIC"},
            ]})
        raise AssertionError(f"unexpected get {url}")

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)

    app = {"client_id": "client-1", "client_secret": "secret-1"}
    oauth = PinterestOAuth(app)
    authorize = oauth.authorize_url("https://example.com/callback", "state-1")
    scopes = parse_qs(urlsplit(authorize).query)["scope"][0]
    assert "boards:read" in scopes and "pins:write" in scopes
    assert oauth.exchange("code-1", "https://example.com/callback")["access_token"] == "pin-token"
    assert oauth.refresh("pin-refresh")["access_token"] == "new-token"

    publisher = PinterestPublisher({"access_token": "pin-token", "refresh_token": "pin-refresh"}, app=app)
    profile = publisher.verify()
    assert profile["username"] == "mirrortalk"
    assert profile["board_id"] == "board-mt"
    assert profile["board_name"] == "Mirror Talk Podcast"

    description = "A thoughtful Mirror Talk conversation " * 30
    result = publisher.publish_images(
        text=description,
        images=[_png(), _png()],
        alt_texts=["Cover artwork"],
        title="A Conversation Worth Saving",
        link_url="https://guest-processing-production.up.railway.app/l/909/pinterest",
    )
    assert result["provider"] == "pinterest"
    assert result["provider_post_id"] == "pin-123"
    assert result["provider_permalink"] == "https://www.pinterest.com/pin/pin-123/"
    pin_payload = next(call[2]["json"] for call in calls if call[0] == "post" and call[1].endswith("/v5/pins"))
    assert pin_payload["board_id"] == "board-mt"
    assert pin_payload["title"] == "A Conversation Worth Saving"
    assert len(pin_payload["description"]) <= 500
    assert pin_payload["link"].endswith("/l/909/pinterest")
    assert pin_payload["alt_text"] == "Cover artwork"
    assert pin_payload["media_source"]["source_type"] == "image_base64"
    assert pin_payload["media_source"]["content_type"] == "image/jpeg"
    decoded = base64.b64decode(pin_payload["media_source"]["data"])
    assert Image.open(BytesIO(decoded)).size == (60, 90)


def test_pinterest_refreshes_expired_token_and_persists_credentials(monkeypatch):
    from guest_database_manager.social_providers import PinterestPublisher

    saved = []
    calls = []

    def fake_post(url, **kwargs):
        calls.append(("post", url, kwargs))
        if url.endswith("/oauth/token"):
            assert kwargs["data"]["grant_type"] == "refresh_token"
            assert kwargs["data"]["refresh_token"] == "old-refresh"
            return FakeResponse({"access_token": "fresh", "refresh_token": "new-refresh", "expires_in": 3600})
        if url.endswith("/v5/pins"):
            assert kwargs["headers"]["Authorization"] == "Bearer fresh"
            return FakeResponse({"id": "pin-2"}, status=201)
        raise AssertionError(f"unexpected post {url}")

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    publisher = PinterestPublisher(
        {"access_token": "stale", "refresh_token": "old-refresh", "expires_at": 1, "board_id": "b1"},
        app={"client_id": "client-1", "client_secret": "secret-1"},
        save_credentials=saved.append,
    )
    result = publisher.publish_images(text="Caption", images=[_png()])
    assert result["provider_post_id"] == "pin-2"
    assert saved and saved[-1]["access_token"] == "fresh"
    assert saved[-1]["refresh_token"] == "new-refresh"


def test_tumblr_oauth_and_npf_photo_post(monkeypatch):
    from guest_database_manager.social_providers import TumblrOAuth, TumblrPublisher

    calls = []

    def fake_post(url, **kwargs):
        calls.append(("post", url, kwargs))
        if url.endswith("/v2/oauth2/token"):
            if kwargs["data"].get("grant_type") == "refresh_token":
                return FakeResponse({"access_token": "tumblr-new", "refresh_token": "tumblr-refresh-2", "expires_in": 2520})
            return FakeResponse({"access_token": "tumblr-token", "refresh_token": "tumblr-refresh", "expires_in": 2520, "scope": "basic write offline_access"})
        if url.endswith("/v2/blog/mirrortalk/posts"):
            assert kwargs["headers"]["Authorization"] == "Bearer tumblr-token"
            return FakeResponse({"meta": {"status": 201, "msg": "Created"}, "response": {"id": "998877"}})
        raise AssertionError(f"unexpected post {url}")

    def fake_get(url, **kwargs):
        calls.append(("get", url, kwargs))
        if url.endswith("/v2/user/info"):
            assert kwargs["headers"]["Authorization"] == "Bearer tumblr-token"
            return FakeResponse({"meta": {"status": 200}, "response": {"user": {
                "name": "mirrortalk",
                "blogs": [
                    {"name": "sideblog", "title": "Side", "url": "https://sideblog.tumblr.com/", "primary": False},
                    {"name": "mirrortalk", "title": "Mirror Talk", "url": "https://mirrortalk.tumblr.com/", "primary": True},
                ],
            }}})
        raise AssertionError(f"unexpected get {url}")

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)

    oauth = TumblrOAuth({"client_id": "tumblr-id", "client_secret": "tumblr-secret"})
    authorize = oauth.authorize_url("https://example.com/cb", "state-1")
    assert "offline_access" in authorize and "response_type=code" in authorize
    tokens = oauth.exchange("code-1", "https://example.com/cb")
    assert tokens["access_token"] == "tumblr-token"
    assert oauth.refresh("tumblr-refresh")["access_token"] == "tumblr-new"

    publisher = TumblrPublisher(tokens, app={"client_id": "tumblr-id", "client_secret": "tumblr-secret"})
    profile = publisher.verify()
    assert profile["blog_identifier"] == "mirrortalk"
    assert profile["blog_url"] == "https://mirrortalk.tumblr.com/"

    result = publisher.publish_images(
        text="A thoughtful caption for Tumblr.\n\n#MirrorTalk",
        images=[_png(), _png()],
        alt_texts=["Cover", "Key idea"],
    )
    assert result["provider"] == "tumblr"
    assert result["provider_post_id"] == "998877"
    assert result["provider_permalink"] == "https://mirrortalk.tumblr.com/post/998877"
    post_call = next(call for call in calls if call[0] == "post" and call[1].endswith("/posts"))
    multipart = post_call[2]["files"]
    assert multipart[0][0] == "json"
    payload = json.loads(multipart[0][1][1])
    assert payload["state"] == "published"
    assert payload["content"][0] == {"type": "text", "text": "A thoughtful caption for Tumblr.\n\n#MirrorTalk"}
    assert payload["content"][1]["type"] == "image"
    assert payload["content"][1]["alt_text"] == "Cover"
    assert payload["content"][1]["media"][0]["identifier"] == "mirror-talk-image-1"
    assert payload["content"][1]["media"][0]["type"] == "image/png"
    assert payload["content"][1]["media"][0]["width"] == 60
    assert payload["content"][1]["media"][0]["height"] == 90
    assert [part[0] for part in multipart] == ["json", "mirror-talk-image-1", "mirror-talk-image-2"]
    assert multipart[1][1][2] == "image/png"


def test_tumblr_refreshes_expired_token_and_persists_credentials(monkeypatch):
    from guest_database_manager.social_providers import TumblrPublisher

    saved = []

    def fake_post(url, **kwargs):
        if url.endswith("/v2/oauth2/token"):
            return FakeResponse({"access_token": "fresh", "refresh_token": "next-refresh", "expires_in": 2520})
        if url.endswith("/posts"):
            assert kwargs["headers"]["Authorization"] == "Bearer fresh"
            return FakeResponse({"meta": {"status": 201}, "response": {"id": "42"}})
        raise AssertionError(f"unexpected post {url}")

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    publisher = TumblrPublisher(
        {
            "access_token": "stale", "refresh_token": "old-refresh", "expires_at": 1,
            "blog_identifier": "mirrortalk", "blog_url": "https://mirrortalk.tumblr.com/",
        },
        app={"client_id": "id", "client_secret": "secret"},
        save_credentials=saved.append,
    )
    result = publisher.publish_images(text="Caption", images=[_png()])
    assert result["provider_post_id"] == "42"
    assert saved and saved[-1]["access_token"] == "fresh"


def test_provider_app_env_fallbacks_for_pinterest_and_tumblr(monkeypatch, temp_db):
    from guest_database_manager.social_providers import ProviderAppStore

    monkeypatch.setenv("MIRROR_TALK_PINTEREST_CLIENT_ID", "pin-id")
    monkeypatch.setenv("MIRROR_TALK_PINTEREST_CLIENT_SECRET", "pin-secret")
    monkeypatch.setenv("TUMBLR_CONSUMER_KEY", "tumblr-id")
    monkeypatch.setenv("TUMBLR_CONSUMER_SECRET", "tumblr-secret")
    store = ProviderAppStore(temp_db.db_path)
    assert store.get("pinterest") == {"client_id": "pin-id", "client_secret": "pin-secret"}
    assert store.get("tumblr") == {"client_id": "tumblr-id", "client_secret": "tumblr-secret"}
    assert store.configured("pinterest") and store.configured("tumblr")


def test_pinterest_and_tumblr_drafts_and_media_are_ready(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Pinterest Guest",
        "episode_title": "A Conversation Worth Saving",
        "category": "Healing",
        "published_description": "A grounded conversation about rebuilding after a hard season.",
        "release_status": "released",
        "production_status": "released",
    })
    links = {
        platform: f"https://example.com/r/amplify?episode={episode['id']}&platform={platform}"
        for platform in ("pinterest", "tumblr", "instagram", "x")
    }
    drafts = service.content_amplification._drafts(
        {"id": episode["id"], "published_description": "A grounded conversation about rebuilding after a hard season."},
        {"summary": "A grounded conversation about rebuilding after a hard season."},
        title="A Conversation Worth Saving",
        guest_name="Pinterest Guest",
        category="Healing",
        activity=None,
        median_activity=0.0,
        links=links,
    )
    assert drafts["pinterest"] and len(drafts["pinterest"]) <= 500
    assert "/l/" in drafts["pinterest"] and "/l/" in drafts["tumblr"]
    assert drafts["tumblr"]
    slides = service.content_amplification.publish_slides(episode["id"], "pinterest")
    assert len(slides) == 1
    assert Image.open(BytesIO(slides[0]["png"])).size == (1000, 1500)
    tumblr_slides = service.content_amplification.publish_slides(episode["id"], "tumblr")
    assert len(tumblr_slides) == 5
    assert Image.open(BytesIO(tumblr_slides[0]["png"])).size == (1080, 1350)


def test_direct_publish_dispatches_pinterest_and_tumblr_and_tracks_posts(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "pinterest-tumblr-test-signing-key")
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Dispatch Guest",
        "episode_title": "Dispatch Episode",
        "category": "Healing",
        "published_description": "A grounded conversation about rebuilding after a hard season.",
        "release_status": "released",
        "production_status": "released",
    })
    for platform in ("pinterest", "tumblr"):
        service.social_accounts.save(
            platform=platform,
            account_label=f"Mirror Talk {platform}",
            username=f"mirrortalk-{platform}",
            credentials={"access_token": "token", "refresh_token": "refresh"},
        )
    monkeypatch.setattr(
        service.content_amplification,
        "publish_slides",
        lambda episode_id, platform, experiment=None: [{"png": b"image-bytes", "alt_text": "Cover"}],
    )
    monkeypatch.setattr(
        "guest_database_manager.web_interface.PinterestPublisher.publish_images",
        lambda self, **kwargs: {
            "provider": "pinterest",
            "provider_post_id": f"pin-{episode['id']}",
            "provider_permalink": f"https://www.pinterest.com/pin/pin-{episode['id']}/",
        },
    )
    monkeypatch.setattr(
        "guest_database_manager.web_interface.TumblrPublisher.publish_images",
        lambda self, **kwargs: {
            "provider": "tumblr",
            "provider_post_id": f"tumblr-{episode['id']}",
            "provider_permalink": f"https://mirrortalk.tumblr.com/post/tumblr-{episode['id']}",
        },
    )
    for platform in ("pinterest", "tumblr"):
        result = service.publish_amplification_draft(episode["id"], platform, "Caption text", actor="tester")
        assert result["status"] == "posted"
        assert result["provider"] == platform
    with temp_db._connect() as conn:
        rows = conn.execute(
            "SELECT platform, status FROM amplification_posts WHERE episode_id=?",
            (episode["id"],),
        ).fetchall()
    assert {(row[0], row[1]) for row in rows} == {
        ("pinterest", "sent"), ("tumblr", "sent"),
    }
