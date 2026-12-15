import pytest

from guest_database_manager.social_providers import (
    GoogleOAuth,
    ProviderAppStore,
    YouTubePublisher,
    signed_state,
    verify_state,
)


class FakeResponse:
    def __init__(self, payload=None, status=200, headers=None):
        self._payload = payload or {}
        self.status_code = status
        self.ok = 200 <= status < 300
        self.headers = headers or {}

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "provider-test-signing-key-long-enough")


def test_state_round_trips_and_rejects_other_platforms():
    state = signed_state("youtube")

    assert verify_state(state, "youtube")
    assert not verify_state(state, "pinterest")
    assert not verify_state(state + "x", "youtube")


def test_provider_app_store_encrypts_the_secret(temp_db):
    store = ProviderAppStore(temp_db.db_path)
    store.save("pinterest", client_id="client-1", client_secret="super-secret")

    app = store.get("pinterest")

    assert app == {"client_id": "client-1", "client_secret": "super-secret"}
    assert store.configured("pinterest")
    with __import__("guest_database_manager.db_connection", fromlist=["connect_database"]).connect_database(temp_db.db_path) as conn:
        raw = conn.execute(
            "SELECT secret_ciphertext FROM social_provider_apps WHERE platform='pinterest'"
        ).fetchone()[0]
    assert "super-secret" not in raw


def test_google_authorize_url_requests_upload_scope():
    oauth = GoogleOAuth({"client_id": "cid", "client_secret": "secret"})

    url = oauth.authorize_url("https://example.com/cb", "state-1")

    assert "client_id=cid" in url
    assert "youtube.upload" in url
    assert "access_type=offline" in url
    assert "state=state-1" in url


def test_youtube_upload_uses_a_resumable_session(monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        calls.append(("post", url, kwargs))
        if "oauth2" in url:
            return FakeResponse({"access_token": "token"})
        return FakeResponse({}, headers={"Location": "https://upload.example/session"})

    def fake_put(url, **kwargs):
        calls.append(("put", url, kwargs))
        return FakeResponse({"id": "abc123"})

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.social_providers.requests.put", fake_put)

    publisher = YouTubePublisher(
        {"refresh_token": "refresh"},
        app={"client_id": "cid", "client_secret": "secret"},
    )

    result = publisher.upload(video=b"video-bytes", title="Title", description="Caption")

    assert result["provider_post_id"] == "abc123"
    assert result["provider_permalink"].endswith("/shorts/abc123")
    put_call = [call for call in calls if call[0] == "put"][0]
    assert put_call[1] == "https://upload.example/session"
    assert put_call[2]["data"] == b"video-bytes"


def test_youtube_channel_requires_a_channel(monkeypatch):
    monkeypatch.setattr(
        "guest_database_manager.social_providers.requests.post",
        lambda url, **kwargs: FakeResponse({"access_token": "token"}),
    )
    monkeypatch.setattr(
        "guest_database_manager.social_providers.requests.get",
        lambda url, **kwargs: FakeResponse({"items": []}),
    )
    publisher = YouTubePublisher(
        {"refresh_token": "refresh"},
        app={"client_id": "cid", "client_secret": "secret"},
    )

    with pytest.raises(Exception):
        publisher.channel()


def test_youtube_metrics_reads_video_statistics(monkeypatch):
    def fake_post(url, **kwargs):
        return FakeResponse({"access_token": "token"})

    def fake_get(url, **kwargs):
        assert "youtube/v3/videos" in url
        return FakeResponse({"items": [{"statistics": {"viewCount": "1200", "likeCount": "45", "commentCount": "7"}}]})

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)
    publisher = YouTubePublisher(
        {"refresh_token": "refresh"},
        app={"client_id": "cid", "client_secret": "secret"},
    )

    stats = publisher.metrics("abc123")

    assert stats == {"views": 1200, "likes": 45, "comments": 7}
