import pytest

from guest_database_manager.social_providers import (
    FacebookPublisher,
    GoogleOAuth,
    InstagramPublisher,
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


def test_facebook_publisher_posts_multi_image_carousel(monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/photos"):
            return FakeResponse({"id": f"photo_{sum(1 for c in calls if c[0].endswith('/photos'))}"})
        return FakeResponse({"id": "361357070638383_999"})

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    publisher = FacebookPublisher({"page_id": "361357070638383", "page_token": "page-token"})
    result = publisher.publish_images(
        images=[b"img1", b"img2", b"img3"],
        caption="<p>Corrected carousel caption</p>",
        alt_texts=["Cover", "Idea", "CTA"],
    )
    photos = [call for call in calls if call[0].endswith("/photos")]
    feed = [call for call in calls if call[0].endswith("/feed")][0]
    assert len(photos) == 3
    assert all(call[1]["data"]["published"] == "false" for call in photos)
    assert feed[1]["data"]["message"] == "Corrected carousel caption"
    assert feed[1]["data"]["attached_media[0]"] == '{"media_fbid": "photo_1"}'
    assert feed[1]["data"]["attached_media[2]"] == '{"media_fbid": "photo_3"}'
    assert result["provider"] == "facebook"
    assert result["provider_post_id"] == "361357070638383_999"
    assert result["provider_permalink"] == "https://www.facebook.com/361357070638383_999"


def test_facebook_publisher_posts_single_image(monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse({"id": "photo_1", "post_id": "361357070638383_777"})

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    publisher = FacebookPublisher({"page_id": "361357070638383", "page_token": "page-token"})
    result = publisher.publish_images(images=[b"cover"], caption="<p>Single cover</p>")
    assert len(calls) == 1
    assert calls[0][1]["data"]["message"] == "Single cover"
    assert result["provider_permalink"] == "https://www.facebook.com/361357070638383_777"


def test_instagram_publisher_posts_image_carousel(monkeypatch):
    calls = []
    counter = {"n": 0}

    def fake_post(url, **kwargs):
        calls.append(("post", url, kwargs))
        if url.endswith("/media"):
            counter["n"] += 1
            return FakeResponse({"id": f"container_{counter['n']}"})
        if url.endswith("/media_publish"):
            return FakeResponse({"id": "180999"})
        return FakeResponse({})

    def fake_get(url, **kwargs):
        calls.append(("get", url, kwargs))
        if url.endswith("/180999"):
            return FakeResponse({"permalink": "https://www.instagram.com/p/TEST123/"})
        return FakeResponse({"status_code": "FINISHED"})

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)
    monkeypatch.setattr("guest_database_manager.social_providers.time.sleep", lambda *_: None)
    publisher = InstagramPublisher({"ig_user_id": "178414", "page_token": "ig-token"})
    result = publisher.publish_images(
        image_urls=["https://example.com/1.png", "https://example.com/2.png", "https://example.com/3.png"],
        caption="<p>Carousel caption</p>",
    )
    media_calls = [call[2]["data"] for call in calls if call[0] == "post" and call[1].endswith("/media")]
    child_calls = [data for data in media_calls if data.get("is_carousel_item") == "true"]
    parent_calls = [data for data in media_calls if data.get("media_type") == "CAROUSEL"]
    assert len(child_calls) == 3
    assert len(parent_calls) == 1
    assert parent_calls[0]["children"] == "container_1,container_2,container_3"
    assert parent_calls[0]["caption"] == "Carousel caption"
    publish_call = [call[2]["data"] for call in calls if call[0] == "post" and call[1].endswith("/media_publish")][0]
    assert publish_call["creation_id"] == "container_4"
    assert result["provider"] == "instagram"
    assert result["provider_post_id"] == "180999"
    assert result["provider_permalink"] == "https://www.instagram.com/p/TEST123/"


def test_facebook_and_instagram_read_first_party_metrics(monkeypatch):
    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("/361357") and params.get("fields", "").startswith("name"):
            return FakeResponse({"name": "Mirror Talk Podcast", "followers_count": 2100})
        if url.endswith("/361357_9"):
            return FakeResponse({
                "likes": {"summary": {"total_count": 20}},
                "comments": {"summary": {"total_count": 4}},
                "shares": {"count": 2},
            })
        if url.endswith("/361357_9/insights"):
            return FakeResponse({"data": [
                {"name": "post_media_view", "values": [{"value": 900}]},
                {"name": "post_total_media_view_unique", "values": [{"value": 700}]},
            ]})
        if url.endswith("/178414") and params.get("fields", "").startswith("username"):
            return FakeResponse({"username": "mirrortalk.podcast", "followers_count": 4321, "follows_count": 12, "media_count": 88})
        if url.endswith("/ig-1"):
            return FakeResponse({"like_count": 9, "comments_count": 1, "media_type": "IMAGE"})
        if url.endswith("/ig-1/insights"):
            return FakeResponse({"data": [
                {"name": "impressions", "values": [{"value": 500}]},
                {"name": "reach", "values": [{"value": 450}]},
                {"name": "saved", "values": [{"value": 3}]},
            ]})
        raise AssertionError(f"unexpected url {url} params={params}")

    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)
    facebook = FacebookPublisher({"page_id": "361357", "page_token": "token"})
    assert facebook.account_metrics()["followers"] == 2100
    assert facebook.metrics("361357_9")["impressions"] == 900
    assert facebook.metrics("361357_9")["impressions_unique"] == 700

    instagram = InstagramPublisher({"ig_user_id": "178414", "page_token": "token"})
    account = instagram.account_metrics()
    assert account["followers"] == 4321 and account["posts"] == 88
    media = instagram.metrics("ig-1")
    assert media["likes"] == 9
    assert media["impressions"] == 500
    assert media["saves"] == 3


def test_threads_oauth_publish_carousel_video_and_metrics(monkeypatch):
    from guest_database_manager.social_providers import ThreadsOAuth, ThreadsPublisher

    calls = []

    def fake_post(url, **kwargs):
        calls.append(("post", url, kwargs))
        if url == "https://graph.threads.net/oauth/access_token":
            return FakeResponse({"access_token": "short", "user_id": "99"})
        if url.endswith("/threads"):
            data = kwargs.get("data", {})
            if data.get("is_carousel_item") == "true":
                return FakeResponse({"id": f"child_{sum(1 for c in calls if c[0] == 'post' and c[1].endswith('/threads'))}"})
            if data.get("media_type") == "CAROUSEL":
                return FakeResponse({"id": "parent_1"})
            return FakeResponse({"id": "container_1"})
        if url.endswith("/threads_publish"):
            return FakeResponse({"id": "post_1"})
        raise AssertionError(f"unexpected post {url}")

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(("get", url, params or {}))
        if url.endswith("/access_token"):
            return FakeResponse({"access_token": "long"})
        if url.endswith("/post_1"):
            return FakeResponse({"permalink": "https://www.threads.net/@mirrortalk/post/post_1"})
        if any(url.endswith("/" + key) for key in ("child_1", "child_2", "parent_1", "container_1")):
            return FakeResponse({"status": "FINISHED"})
        if url.endswith("/99/threads_insights"):
            return FakeResponse({"data": [
                {"name": "followers_count", "total_value": {"value": 345}},
                {"name": "views", "values": [{"value": 900}]},
            ]})
        if url.endswith("/post_1/insights"):
            return FakeResponse({"data": [
                {"name": "views", "values": [{"value": 120}]},
                {"name": "likes", "values": [{"value": 9}]},
                {"name": "replies", "values": [{"value": 2}]},
                {"name": "reposts", "values": [{"value": 3}]},
                {"name": "quotes", "values": [{"value": 1}]},
            ]})
        if url.endswith("/me"):
            return FakeResponse({"id": "99", "username": "mirrortalk"})
        raise AssertionError(f"unexpected get {url} {params}")

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)
    monkeypatch.setattr("guest_database_manager.social_providers.time.sleep", lambda *_: None)

    app = {"client_id": "cid", "client_secret": "secret"}
    oauth = ThreadsOAuth(app)
    assert "threads_content_publish" in oauth.authorize_url("https://example.com/cb", "state")
    tokens = oauth.exchange("code", "https://example.com/cb")
    assert tokens["user_id"] == "99"
    assert oauth.long_lived_token("short") == "long"
    publisher = ThreadsPublisher({"access_token": "long", "user_id": "99", "username": "mirrortalk"})
    assert publisher.verify()["username"] == "mirrortalk"
    result = publisher.publish_images(
        image_urls=["https://example.com/1.jpg", "https://example.com/2.jpg"],
        caption="Thread caption", alt_texts=["one", "two"],
    )
    assert result["provider"] == "threads"
    assert result["provider_post_id"] == "post_1"
    assert result["provider_permalink"].endswith("/post/post_1")
    assert publisher.metrics("post_1") == {"views": 120, "likes": 9, "comments": 2, "shares": 4}
    assert publisher.account_metrics()["followers"] == 345


def test_linkedin_oauth_publish_and_metrics(monkeypatch):
    from guest_database_manager.social_providers import LinkedInOAuth, LinkedInPublisher

    monkeypatch.setenv("MIRROR_TALK_LINKEDIN_ORGANIZATION_URN", "urn:li:organization:77756357")
    posts = []
    uploads = []

    def fake_post(url, **kwargs):
        if "oauthToken" in url or url.endswith("/accessToken"):
            return FakeResponse({"access_token": "li-token", "expires_in": 3600})
        if url.endswith("/rest/images?action=initializeUpload"):
            assert kwargs["headers"]["LinkedIn-Version"] == "202611"
            assert kwargs["json"]["initializeUploadRequest"]["owner"] == "urn:li:organization:77756357"
            uploads.append(url)
            n = len(uploads)
            return FakeResponse({"value": {
                "image": f"urn:li:image:{n}",
                "uploadUrl": f"https://upload.linkedin.example/{n}",
            }})
        if url.endswith("/rest/posts"):
            posts.append(kwargs["json"])
            return FakeResponse({}, status=201, headers={"x-restli-id": "urn:li:share:777"})
        raise AssertionError(f"unexpected post {url}")

    def fake_put(url, **kwargs):
        return FakeResponse({})

    def fake_get(url, params=None, headers=None, timeout=None):
        if "/socialActions/" in url:
            return FakeResponse({"likesSummary": {"totalLikes": 14}, "commentsSummary": {"totalFirstLevelComments": 2}})
        raise AssertionError(f"unexpected get {url}")

    monkeypatch.setattr("guest_database_manager.social_providers.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.social_providers.requests.put", fake_put)
    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)

    oauth = LinkedInOAuth({"client_id": "cid", "client_secret": "secret"})
    auth_url = oauth.authorize_url("https://example.com/cb", "state")
    assert "w_organization_social" in auth_url
    assert "rw_organization_admin" in auth_url
    assert "openid" not in auth_url and "profile" not in auth_url
    assert "w_member_social" not in auth_url
    assert oauth.exchange("code", "https://example.com/cb")["access_token"] == "li-token"
    publisher = LinkedInPublisher({"access_token": "li-token"})
    profile = publisher.verify()
    assert profile["author_urn"] == "urn:li:organization:77756357"
    assert profile["name"] == "Mirror Talk: Soulful Conversations"
    publisher = LinkedInPublisher({"access_token": "li-token", "author_urn": profile["author_urn"]})
    result = publisher.publish_images(images=[b"image-bytes"], caption="LinkedIn caption", alt_texts=["Cover"])
    assert result["provider"] == "linkedin"
    assert result["provider_post_id"] == "urn:li:share:777"
    assert posts[-1]["content"] == {"media": {"id": "urn:li:image:1", "altText": "Cover"}}
    assert posts[-1]["commentary"] == "LinkedIn caption"
    multi = publisher.publish_images(
        images=[b"image-one", b"image-two"],
        caption="Carousel caption",
        alt_texts=["Slide one", "Slide two"],
    )
    assert multi["provider_post_id"] == "urn:li:share:777"
    assert posts[-1]["content"] == {"multiImage": {"images": [
        {"id": "urn:li:image:2", "altText": "Slide one"},
        {"id": "urn:li:image:3", "altText": "Slide two"},
    ]}}
    assert publisher.metrics("urn:li:share:777") == {"likes": 14, "comments": 2}


def test_linkedin_publisher_refuses_personal_profile_and_can_discover_single_page(monkeypatch):
    from guest_database_manager.social_providers import LinkedInPublisher

    monkeypatch.delenv("MIRROR_TALK_LINKEDIN_ORGANIZATION_URN", raising=False)
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, params))
        if url.endswith("/userinfo"):
            raise AssertionError("Community Management OAuth must not depend on OpenID userinfo")
        if url.endswith("/rest/organizationAcls"):
            assert params["q"] == "roleAssignee"
            assert params["role"] == "ADMINISTRATOR"
            assert params["state"] == "APPROVED"
            return FakeResponse({"elements": [{
                "state": "APPROVED", "role": "ADMINISTRATOR",
                "organizationTarget": "urn:li:organization:77756357",
            }]})
        if url.endswith("/rest/organizations/77756357"):
            return FakeResponse({"localizedName": "Mirror Talk: Soulful Conversations", "vanityName": "mirror-talk"})
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("guest_database_manager.social_providers.requests.get", fake_get)
    profile = LinkedInPublisher({"access_token": "token"}).verify()
    assert profile["organization_urn"] == "urn:li:organization:77756357"
    assert profile["name"] == "Mirror Talk: Soulful Conversations"
    with pytest.raises(Exception, match="limited to the connected Mirror Talk Company Page"):
        LinkedInPublisher({"access_token": "token"}).publish_images(
            images=[b"image"], caption="Personal post should be refused"
        )
