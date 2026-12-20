from cryptography.fernet import Fernet

from guest_database_manager.first_party_publisher import (
    BlueskyPublisher,
    SocialAccountStore,
    WordPressPublisher,
)


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.ok = 200 <= status < 300

    def json(self):
        return self._payload


def test_social_accounts_encrypt_credentials_and_hide_them_from_public(temp_db):
    store = SocialAccountStore(temp_db.db_path, encryption_key=Fernet.generate_key().decode())
    account = store.save(
        platform="bluesky",
        account_label="Mirror Talk Bluesky",
        username="mirrortalk.bsky.social",
        credentials={"identifier": "mirrortalk.bsky.social", "app_password": "secret"},
    )

    assert "credentials" not in account
    assert store.credentials(account["id"])["app_password"] == "secret"
    assert "secret" not in str(store.list())


def test_bluesky_publisher_creates_a_post(monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("createSession"):
            return FakeResponse({"accessJwt": "jwt", "did": "did:plc:test", "handle": "mirrortalk.bsky.social"})
        return FakeResponse({"uri": "at://did:plc:test/app.bsky.feed.post/3abc"})

    monkeypatch.setattr("guest_database_manager.first_party_publisher.requests.post", fake_post)
    publisher = BlueskyPublisher(
        {"identifier": "mirrortalk.bsky.social", "app_password": "app-pass"}
    )

    result = publisher.publish(
        text="A thoughtful conversation", title="Episode", link_url="https://example.com/episode"
    )

    assert result["provider"] == "bluesky"
    assert result["provider_permalink"].endswith("/post/3abc")
    create = calls[-1][1]["json"]
    assert create["record"]["text"] == "A thoughtful conversation"
    assert create["record"]["embed"]["external"]["uri"] == "https://example.com/episode"


def test_wordpress_publisher_publishes_a_post(monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse({"id": 123, "link": "https://mirrortalkpodcast.com/?p=123"})

    monkeypatch.setattr("guest_database_manager.first_party_publisher.requests.post", fake_post)
    publisher = WordPressPublisher(
        {"base_url": "https://mirrortalkpodcast.com", "username": "editor", "app_password": "app-pass"}
    )

    result = publisher.publish(text="Caption", title="Episode", link_url="https://example.com/listen")

    assert result["provider"] == "wordpress"
    assert result["provider_permalink"].endswith("?p=123")
    assert calls[0][1]["auth"] == ("editor", "app-pass")
    assert "Listen to the episode" in calls[0][1]["json"]["content"]


def test_bluesky_metrics_read_public_counts(monkeypatch):
    def fake_get(url, **kwargs):
        assert "getPosts" in url
        return FakeResponse({"posts": [{"likeCount": 12, "repostCount": 4, "replyCount": 3, "quoteCount": 1}]})

    monkeypatch.setattr("guest_database_manager.first_party_publisher.requests.get", fake_get)
    publisher = BlueskyPublisher({"identifier": "mirrortalk.bsky.social", "app_password": "app-pass"})

    counts = publisher.metrics("at://did:plc:test/app.bsky.feed.post/3abc")

    assert counts == {"likes": 12, "reposts": 4, "replies": 3, "quotes": 1, "views": 0}


def test_bluesky_publisher_posts_image_carousel_directly(monkeypatch):
    from io import BytesIO

    from PIL import Image

    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("createSession"):
            return FakeResponse({"accessJwt": "jwt", "did": "did:plc:test"})
        if url.endswith("uploadBlob"):
            return FakeResponse({"blob": {"$type": "blob", "ref": {"$link": "abc"}, "mimeType": "image/png", "size": 20}})
        return FakeResponse({"uri": "at://did:plc:test/app.bsky.feed.post/3img"})

    monkeypatch.setattr("guest_database_manager.first_party_publisher.requests.post", fake_post)
    publisher = BlueskyPublisher({"identifier": "mirrortalk.bsky.social", "app_password": "app-pass"})
    outputs = []
    for color in ("#c43d00", "#0d0b11", "#e9bd65"):
        buffer = BytesIO()
        Image.new("RGB", (20, 20), color).save(buffer, format="PNG")
        outputs.append(buffer.getvalue())
    result = publisher.publish_images(
        text="<p>Corrected carousel</p>", images=outputs, alt_texts=["Cover", "Idea", "CTA"]
    )
    assert result["provider"] == "bluesky"
    assert result["provider_permalink"].endswith("/post/3img")
    uploads = [item for item in calls if item[0].endswith("uploadBlob")]
    assert len(uploads) == 3
    create = calls[-1][1]["json"]["record"]
    assert create["text"] == "Corrected carousel"
    assert create["embed"]["$type"] == "app.bsky.embed.images"
    assert [image["alt"] for image in create["embed"]["images"]] == ["Cover", "Idea", "CTA"]


def test_social_account_store_accepts_meta_platforms(temp_db):
    store = SocialAccountStore(temp_db.db_path, encryption_key=Fernet.generate_key().decode())
    facebook = store.save(
        platform="facebook", account_label="Mirror Talk Podcast", username="361357070638383",
        credentials={"page_id": "361357070638383", "page_token": "page-token"},
    )
    instagram = store.save(
        platform="instagram", account_label="@mirrortalk.podcast", username="178414",
        credentials={"ig_user_id": "178414", "page_token": "page-token"},
    )
    assert facebook["platform"] == "facebook"
    assert instagram["platform"] == "instagram"
    assert store.credentials(facebook["id"])["page_token"] == "page-token"
    assert store.credentials(instagram["id"])["ig_user_id"] == "178414"
