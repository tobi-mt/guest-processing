import pytest

from guest_database_manager.buffer_social import (
    BUFFER_FALLBACK_KEYS_ENV,
    BufferPublisher,
    BufferPublisherPool,
    buffer_fallback_credentials,
    buffer_social_client_from_provider_app,
)
from guest_database_manager.social_providers import PublisherError


class FakeBufferResponse:
    def __init__(self, payload=None, *, status=200, headers=None):
        self._payload = payload or {}
        self.status_code = status
        self.ok = 200 <= status < 300
        self.headers = headers or {}
        self.content = b"json"

    def json(self):
        return self._payload


def _token(kwargs):
    return str(kwargs["headers"]["Authorization"]).split()[-1]


def test_fallback_credentials_parse_labels_and_optional_organization(monkeypatch):
    monkeypatch.setenv(
        BUFFER_FALLBACK_KEYS_ENV,
        "MT=key-one, key-two ,YBD=key-three|org-three",
    )
    parsed = buffer_fallback_credentials()
    assert [(item["label"], item["api_key"], item["organization_id"]) for item in parsed] == [
        ("MT", "key-one", ""),
        ("fallback-2", "key-two", ""),
        ("YBD", "key-three", "org-three"),
    ]
    monkeypatch.setenv(BUFFER_FALLBACK_KEYS_ENV, "")
    assert buffer_fallback_credentials() == []
    assert isinstance(
        buffer_social_client_from_provider_app(
            {"client_id": "org-primary", "client_secret": "primary-key"}
        ),
        BufferPublisher,
    )
    monkeypatch.setenv(BUFFER_FALLBACK_KEYS_ENV, "MT=key-one")
    service = buffer_social_client_from_provider_app(
        {"client_id": "org-primary", "client_secret": "primary-key"}
    )
    assert isinstance(service, BufferPublisherPool)
    assert "primary-key" not in repr(service)
    assert "key-one" not in repr(service)


def test_buffer_pool_refuses_rate_limit_fallback_to_another_brand_x_account(monkeypatch):
    creates = []
    uploads = []
    channels = {
        "primary-key": [{
            "id": "ch-x", "name": "mirrortalkTO", "displayName": "mirrortalkTO",
            "service": "twitter", "type": "profile",
            "externalLink": "https://twitter.com/mirrortalkTO",
        }],
        "ybd-key": [{
            "id": "ch-ybd-x", "name": "YourBookDigest", "displayName": "YourBookDigest",
            "service": "twitter", "type": "profile",
            "externalLink": "https://twitter.com/YourBookDigest",
        }],
    }

    def fake_post(url, **kwargs):
        token = _token(kwargs)
        if url == "https://uploads.buffer.com/uploads":
            uploads.append(token)
            return FakeBufferResponse({"id": "asset-1", "status": "ready"}, status=201)
        assert url == "https://api.buffer.com"
        query = kwargs["json"]["query"]
        if "BufferOrganizations" in query:
            return FakeBufferResponse({"data": {"account": {"organizations": [
                {"id": "org-primary", "name": "My Organization"}
                if token == "primary-key" else {"id": "org-ybd", "name": "My organization"},
            ]}}})
        if "channels(input" in query:
            return FakeBufferResponse({"data": {"channels": channels[token]}})
        if "createPost" in query:
            creates.append(token)
            if token == "primary-key":
                return FakeBufferResponse(status=429, headers={"Retry-After": "3600"})
            return FakeBufferResponse({"data": {"createPost": {"post": {
                "id": "buffer-wrong", "dueAt": "2026-12-31T10:00:00.000Z",
            }}}})
        raise AssertionError(query)
    for feed in channels.values():
        feed[:] = [dict(channel) for channel in feed]

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    pool = BufferPublisherPool(
        {"organization_id": "org-primary", "api_key": "primary-key"},
        [{"label": "YBD", "api_key": "ybd-key"}],
    )
    with pytest.raises(PublisherError) as excinfo:
        pool.create_post("x", "Mirror Talk post", images=[b"png"])
    assert "rate limit" in str(excinfo.value)
    assert "no Mirror Talk x channel" in str(excinfo.value)
    assert creates == ["primary-key"]
    assert "ybd-key" not in uploads


def test_buffer_pool_uses_mirror_talk_instagram_fallback_key_and_exact_account(monkeypatch):
    creates = []
    uploads = []
    channels = {
        "primary-key": [{
            "id": "ch-x", "name": "mirrortalkTO", "service": "twitter", "type": "profile",
        }],
        "mt-key": [{
            "id": "ch-ig", "name": "mirrortalk.podcast", "service": "instagram",
            "type": "business", "serviceId": "17841406790820376",
            "externalLink": "https://instagram.com/mirrortalk.podcast",
        }],
    }

    def fake_post(url, **kwargs):
        token = _token(kwargs)
        if url == "https://uploads.buffer.com/uploads":
            uploads.append(token)
            return FakeBufferResponse({"id": "asset-ig", "status": "ready"}, status=201)
        assert url == "https://api.buffer.com"
        query = kwargs["json"]["query"]
        if "BufferOrganizations" in query:
            return FakeBufferResponse({"data": {"account": {"organizations": [
                {"id": "org-primary", "name": "My Organization"}
                if token == "primary-key" else {"id": "org-mt", "name": "My Organization"},
            ]}}})
        if "channels(input" in query:
            return FakeBufferResponse({"data": {"channels": channels[token]}})
        if "createPost" in query:
            creates.append((token, kwargs["json"]["variables"]["input"]))
            return FakeBufferResponse({"data": {"createPost": {"post": {
                "id": "buffer-ig-1", "dueAt": "2026-12-31T10:00:00.000Z",
            }}}})
        raise AssertionError(query)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    pool = BufferPublisherPool(
        {"organization_id": "org-primary", "api_key": "primary-key"},
        [{"label": "MT", "api_key": "mt-key"}],
    )
    result = pool.create_post(
        "instagram",
        "Mirror Talk caption",
        images=[b"png"],
        instagram_user_id="17841406790820376",
        instagram_username="@mirrortalk.podcast",
    )
    assert result["provider_post_id"] == "buffer-ig-1"
    assert result["buffer_key_label"] == "MT"
    assert uploads == ["mt-key"]
    assert creates == [("mt-key", creates[0][1])]
    assert creates[0][1]["channelId"] == "ch-ig"

    with pytest.raises(PublisherError) as excinfo:
        pool.create_post(
            "instagram",
            "Mirror Talk caption",
            images=[b"png"],
            instagram_username="@thereelconvos",
        )
    assert "no matching @thereelconvos" in str(excinfo.value)
    assert len(creates) == 1


def test_buffer_pool_channel_discovery_rejects_unrelated_fallback_brand(monkeypatch):
    channels = {
        "primary-key": [],
        "ybd-key": [{
            "id": "ch-ybd-x", "name": "YourBookDigest", "displayName": "YourBookDigest",
            "service": "twitter", "type": "profile",
        }],
    }

    def fake_post(url, **kwargs):
        token = _token(kwargs)
        query = kwargs["json"]["query"]
        if "BufferOrganizations" in query:
            return FakeBufferResponse({"data": {"account": {"organizations": [
                {"id": "org-primary", "name": "My Organization"},
            ]}}})
        if "channels(input" in query:
            if token == "primary-key":
                return FakeBufferResponse(status=429, headers={"Retry-After": "3600"})
            return FakeBufferResponse({"data": {"channels": channels[token]}})
        raise AssertionError(query)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    pool = BufferPublisherPool(
        {"organization_id": "org-primary", "api_key": "primary-key"},
        [{"label": "YBD", "api_key": "ybd-key"}],
    )
    with pytest.raises(PublisherError) as excinfo:
        pool.channel_platforms()
    assert "rate limit" in str(excinfo.value)
    assert "ch-ybd-x" not in str(excinfo.value)


def test_buffer_pool_rate_limited_primary_falls_back_to_second_mirror_talk_key(monkeypatch):
    creates = []
    uploads = []
    channels = {
        "primary-key": [{
            "id": "ch-x", "name": "mirrortalkTO", "service": "twitter", "type": "profile",
            "displayName": "mirrortalkTO",
        }],
        "linkedin-key": [{
            "id": "ch-x-fallback", "name": "mirrortalkTO", "service": "twitter",
            "type": "profile", "displayName": "mirrortalkTO",
        }],
    }

    def fake_post(url, **kwargs):
        token = _token(kwargs)
        if url == "https://uploads.buffer.com/uploads":
            uploads.append(token)
            return FakeBufferResponse({"id": "asset-x", "status": "ready"}, status=201)
        assert url == "https://api.buffer.com"
        query = kwargs["json"]["query"]
        if "channels(input" in query:
            return FakeBufferResponse({"data": {"channels": channels[token]}})
        if "createPost" in query:
            creates.append((token, kwargs["json"]["variables"]["input"]["channelId"]))
            if token == "primary-key":
                return FakeBufferResponse(status=429, headers={"Retry-After": "3600"})
            return FakeBufferResponse({"data": {"createPost": {"post": {
                "id": "buffer-x-fallback", "dueAt": "2026-12-31T10:00:00.000Z",
            }}}})
        raise AssertionError(query)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    pool = BufferPublisherPool(
        {"organization_id": "org-primary", "api_key": "primary-key"},
        [{"label": "YBD_LINKEDIN", "api_key": "linkedin-key", "organization_id": "org-primary"}],
    )
    result = pool.create_post("x", "Mirror Talk X post", images=[b"png"])
    assert result["provider_post_id"] == "buffer-x-fallback"
    assert result["buffer_key_label"] == "YBD_LINKEDIN"
    assert uploads == ["primary-key", "linkedin-key"]
    assert creates == [
        ("primary-key", "ch-x"),
        ("linkedin-key", "ch-x-fallback"),
    ]


def test_buffer_pool_publishes_pinterest_pin_with_metadata_from_mirror_talk_channel(monkeypatch):
    creates = []

    def fake_post(url, **kwargs):
        token = _token(kwargs)
        if url == "https://uploads.buffer.com/uploads":
            return FakeBufferResponse({"id": "asset-pin", "status": "ready"}, status=201)
        assert url == "https://api.buffer.com"
        query = kwargs["json"]["query"]
        if "channels(input" in query:
            channels = [] if token == "primary-key" else [{
                "id": "ch-pin", "name": "valtoybob", "displayName": "valtoybob",
                "service": "pinterest", "type": "business", "serviceId": "valtoybob",
                "externalLink": "https://www.pinterest.com/valtoybob",
            }]
            return FakeBufferResponse({"data": {"channels": channels}})
        if "channel(input" in query:
            return FakeBufferResponse({"data": {"channel": {
                "id": "ch-pin", "metadata": {"boards": [
                    {"serviceId": "board-other", "name": "Reflections"},
                    {"serviceId": "board-mirror-talk", "name": "Mirror Talk"},
                ]},
            }}})
        if "createPost" in query:
            creates.append(kwargs["json"]["variables"]["input"])
            return FakeBufferResponse({"data": {"createPost": {"post": {
                "id": "buffer-pin-1", "dueAt": "2027-01-01T12:00:00.000Z",
            }}}})
        raise AssertionError(query)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    pool = BufferPublisherPool(
        {"organization_id": "org-primary", "api_key": "primary-key"},
        [{"label": "YBD_SITE", "api_key": "site-key", "organization_id": "org-site"}],
    )
    assert "pinterest" in pool.channel_platforms()
    result = pool.create_post(
        "pinterest", "Mirror Talk pin caption", images=[b"pin-image"],
        title="A Mirror Talk episode", link_url="https://go.mirrortalkpodcast.com/l/1/pinterest",
    )
    assert result["provider_post_id"] == "buffer-pin-1"
    assert result["buffer_key_label"] == "YBD_SITE"
    assert creates[0]["channelId"] == "ch-pin"
    assert creates[0]["metadata"] == {"pinterest": {
        "title": "A Mirror Talk episode",
        "url": "https://go.mirrortalkpodcast.com/l/1/pinterest",
        "boardServiceId": "board-mirror-talk",
    }}


def test_buffer_pool_primary_success_does_not_call_fallback_keys(monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        token = _token(kwargs)
        calls.append((token, url))
        if url == "https://uploads.buffer.com/uploads":
            return FakeBufferResponse({"id": "asset-li", "status": "ready"}, status=201)
        assert url == "https://api.buffer.com"
        query = kwargs["json"]["query"]
        assert token == "primary-key"
        if "BufferOrganizations" in query:
            return FakeBufferResponse({"data": {"account": {"organizations": [
                {"id": "org-primary", "name": "My Organization"},
            ]}}})
        if "channels(input" in query:
            return FakeBufferResponse({"data": {"channels": [{
                "id": "ch-li", "name": "mirror-talk-podcast", "service": "linkedin", "type": "page",
                "displayName": "Mirror Talk: Soulful Conversations",
            }]}})
        if "createPost" in query:
            return FakeBufferResponse({"data": {"createPost": {"post": {
                "id": "buffer-li-1", "dueAt": "2026-12-31T10:00:00.000Z",
            }}}})
        raise AssertionError(query)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    pool = BufferPublisherPool(
        {"organization_id": "org-primary", "api_key": "primary-key"},
        [{"label": "MT", "api_key": "mt-key"}],
    )
    result = pool.create_post("linkedin", "Mirror Talk LinkedIn post", images=[b"png"])
    assert result["provider_post_id"] == "buffer-li-1"
    assert result["buffer_key_label"] == "primary"
    assert {token for token, _url in calls} == {"primary-key"}


def test_buffer_pool_metrics_routes_to_channel_owner_only(monkeypatch):
    metric_tokens = []
    channels = {
        "primary-key": [],
        "mt-key": [{
            "id": "ch-ig", "name": "mirrortalk.podcast", "service": "instagram",
            "type": "business", "serviceId": "17841406790820376",
            "externalLink": "https://www.instagram.com/mirrortalk.podcast",
        }],
    }

    def fake_post(url, **kwargs):
        token = _token(kwargs)
        assert url == "https://api.buffer.com"
        query = kwargs["json"]["query"]
        if "channels(input" in query:
            return FakeBufferResponse({"data": {"channels": channels[token]}})
        if "BufferPostMetrics" in query:
            metric_tokens.append(token)
            return FakeBufferResponse({"data": {"post": {
                "id": "buf-1", "metricsUpdatedAt": "2027-01-01T00:00:00Z",
                "metrics": [{"name": "Likes", "type": "like", "value": 12}],
            }}})
        raise AssertionError(query)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    pool = BufferPublisherPool(
        {"organization_id": "org-primary", "api_key": "primary-key"},
        [{"label": "MT", "api_key": "mt-key", "organization_id": "org-mt"}],
    )
    metrics = pool.get_post_metrics(
        "buf-1", platform="instagram", account_label="@mirrortalk.podcast",
    )
    assert metrics["likes"] == 12
    assert metric_tokens == ["mt-key"]


def test_buffer_pool_publishes_substack_post_with_mirror_talk_channel(monkeypatch):
    creates = []
    uploads = []

    def fake_post(url, **kwargs):
        token = _token(kwargs)
        if url == "https://uploads.buffer.com/uploads":
            uploads.append(token)
            return FakeBufferResponse({"id": "asset-substack", "status": "ready"}, status=201)
        assert url == "https://api.buffer.com"
        query = kwargs["json"]["query"]
        if "channels(input" in query:
            channels = [] if token == "primary-key" else [{
                "id": "ch-substack", "name": "Mirror Talk Publication",
                "displayName": "Mirror Talk: Soulful Conversations",
                "service": "substack", "type": "publication",
                "externalLink": "https://mirrortalk.substack.com",
            }]
            return FakeBufferResponse({"data": {"channels": channels}})
        if "createPost" in query:
            creates.append(kwargs["json"]["variables"]["input"])
            return FakeBufferResponse({"data": {"createPost": {"post": {
                "id": "buffer-substack-1", "dueAt": "2027-01-04T14:00:00.000Z",
            }}}})
        raise AssertionError(query)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    pool = BufferPublisherPool(
        {"organization_id": "org-primary", "api_key": "primary-key"},
        [{"label": "SUBSTACK", "api_key": "substack-key", "organization_id": "org-substack"}],
    )
    assert "substack" in pool.channel_platforms()
    long_text = "Mirror Talk issue opening. " * 120
    result = pool.create_post(
        "substack", long_text, images=[b"cover-art"],
        scheduled_for="2027-01-04T14:00:00Z",
    )
    assert result["provider_post_id"] == "buffer-substack-1"
    assert result["buffer_key_label"] == "SUBSTACK"
    assert uploads == ["substack-key"]
    assert creates[0]["channelId"] == "ch-substack"
    assert creates[0]["text"] == long_text[:10000].rstrip()
    assert len(creates[0]["text"]) > 2200
