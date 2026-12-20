from io import BytesIO

import pytest
from PIL import Image

from guest_database_manager.bundle_social import BundleSocialClient, BundleSocialError


def _png_bytes():
    output = BytesIO()
    Image.new("RGB", (20, 20), "#c43d00").save(output, format="PNG")
    return output.getvalue()


def test_bundle_social_creates_linkedin_post(monkeypatch):
    captured = {}

    class Response:
        ok = True
        status_code = 201

        def json(self):
            return {"id": "post_123", "status": "SCHEDULED"}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return Response()

    monkeypatch.setattr("guest_database_manager.bundle_social.requests.request", fake_request)
    client = BundleSocialClient("key", "team_123")

    result = client.create_post(
        "linkedin", "A thoughtful conversation.", reference_key="ref-1", title="Episode"
    )

    assert result["status"] == "scheduled"
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/post")
    assert captured["headers"]["x-api-key"] == "key"
    assert captured["json"]["teamId"] == "team_123"
    assert captured["json"]["socialAccountTypes"] == ["LINKEDIN"]
    assert captured["json"]["data"]["LINKEDIN"]["text"] == "A thoughtful conversation."
    assert captured["json"]["referenceKey"] == "ref-1"


def test_bundle_social_uploads_instagram_image(monkeypatch):
    captured = {"upload": None, "post": None}

    class UploadResponse:
        ok = True
        status_code = 201

        def json(self):
            return {"id": "upload_123"}

    class PostResponse:
        ok = True
        status_code = 201

        def json(self):
            return {"id": "post_456", "status": "SCHEDULED"}

    def fake_post(url, **kwargs):
        captured["upload"] = {"url": url, **kwargs}
        return UploadResponse()

    def fake_request(method, url, **kwargs):
        captured["post"] = {"method": method, "url": url, **kwargs}
        return PostResponse()

    monkeypatch.setattr("guest_database_manager.bundle_social.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.bundle_social.requests.request", fake_request)
    client = BundleSocialClient("key", "team_123")

    result = client.create_post(
        "instagram",
        "A visual conversation.",
        reference_key="ref-2",
        title="Episode",
        image_bytes=_png_bytes(),
    )

    assert result["status"] == "scheduled"
    assert captured["upload"]["url"].endswith("/upload/")
    assert captured["upload"]["files"]["file"][0] == "mirror-talk-quote-card.png"
    assert captured["post"]["json"]["data"]["INSTAGRAM"]["uploadIds"] == ["upload_123"]


def test_bundle_social_rejects_video_only_channels_without_video():
    client = BundleSocialClient("key", "team_123")

    with pytest.raises(BundleSocialError, match="requires a video"):
        client.create_post("youtube", "Text only", reference_key="ref-3", title="Episode")

    with pytest.raises(BundleSocialError, match="image carousel"):
        client.create_post("tiktok", "Text only", reference_key="ref-4", title="Episode")


def test_bundle_social_attaches_images_to_every_social_network(monkeypatch):
    from io import BytesIO

    from PIL import Image

    output = BytesIO()
    Image.new("RGB", (20, 20), "#0d0b11").save(output, format="PNG")
    payload = output.getvalue()
    captured = []

    class UploadResponse:
        ok = True
        status_code = 200

        def json(self):
            return {"id": "upload_1"}

    class PostResponse:
        ok = True
        status_code = 201

        def json(self):
            return {"id": "post_1", "status": "SCHEDULED"}

    monkeypatch.setattr(
        "guest_database_manager.bundle_social.requests.post",
        lambda *args, **kwargs: UploadResponse(),
    )

    def fake_request(method, url, **kwargs):
        captured.append(kwargs.get("json") or {})
        return PostResponse()

    monkeypatch.setattr("guest_database_manager.bundle_social.requests.request", fake_request)
    client = BundleSocialClient("key", "team_123")

    for platform in ("linkedin", "facebook", "threads", "bluesky", "x", "instagram"):
        client.create_post(platform, "Quality copy", reference_key=f"ref-{platform}", title="Episode", image_bytes=payload)

    for body in captured:
        network = body["socialAccountTypes"][0]
        assert body["data"][network]["uploadIds"] == ["upload_1"]


def test_bundle_video_payloads_match_each_network(monkeypatch):
    captured = []

    class Response:
        ok = True
        status_code = 201

        def json(self):
            return {"id": "post_1", "status": "SCHEDULED"}

    def fake_request(method, url, **kwargs):
        captured.append(kwargs.get("json") or {})
        return Response()

    monkeypatch.setattr("guest_database_manager.bundle_social.requests.request", fake_request)
    client = BundleSocialClient("key", "team_123")

    for platform in ("instagram", "youtube", "tiktok", "facebook", "threads", "linkedin", "bluesky"):
        client.create_video_post(
            platform, "Caption", upload_id="upload_1",
            reference_key=f"clip-{platform}", title="Topic",
        )

    by_network = {payload["socialAccountTypes"][0]: payload["data"] for payload in captured}
    assert by_network["INSTAGRAM"]["INSTAGRAM"]["type"] == "REEL"
    assert by_network["YOUTUBE"]["YOUTUBE"]["type"] == "SHORT"
    assert by_network["TIKTOK"]["TIKTOK"]["type"] == "VIDEO"
    assert by_network["TIKTOK"]["TIKTOK"]["privacy"] == "PUBLIC_TO_EVERYONE"
    for network in ("FACEBOOK", "THREADS", "LINKEDIN", "BLUESKY"):
        assert by_network[network][network]["uploadIds"] == ["upload_1"]


def test_bundle_social_posts_multi_image_carousel_and_strips_markup(monkeypatch):
    uploads = []
    posts = []

    class UploadResponse:
        ok = True
        status_code = 200

        def __init__(self, upload_id):
            self.upload_id = upload_id

        def json(self):
            return {"id": self.upload_id}

    class PostResponse:
        ok = True
        status_code = 201

        def json(self):
            return {"id": "post_carousel", "status": "SCHEDULED"}

    def fake_post(url, **kwargs):
        uploads.append(kwargs["files"]["file"])
        return UploadResponse(f"upload_{len(uploads)}")

    def fake_request(method, url, **kwargs):
        posts.append(kwargs.get("json") or {})
        return PostResponse()

    monkeypatch.setattr("guest_database_manager.bundle_social.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.bundle_social.requests.request", fake_request)
    client = BundleSocialClient("key", "team_123")
    images = [_png_bytes(), _png_bytes(), _png_bytes(), _png_bytes(), _png_bytes()]
    client.create_post(
        "instagram",
        "<p>First line</p><p>Second &amp; clean</p>",
        reference_key="ref-carousel",
        title="<b>Episode</b>",
        images=images,
    )
    assert [item[0] for item in uploads] == [
        "mirror-talk-quote-card.png",
        "mirror-talk-carousel-02.png",
        "mirror-talk-carousel-03.png",
        "mirror-talk-carousel-04.png",
        "mirror-talk-carousel-05.png",
    ]
    data = posts[0]["data"]["INSTAGRAM"]
    assert data["type"] == "POST"
    assert [item["uploadId"] for item in data["carouselItems"]] == [
        "upload_1", "upload_2", "upload_3", "upload_4", "upload_5"
    ]
    assert data["uploadIds"] == ["upload_1", "upload_2", "upload_3", "upload_4", "upload_5"]
    assert data["text"] == "First line\n\nSecond & clean"
    assert posts[0]["title"] == "Episode"

    uploads.clear()
    posts.clear()
    client.create_post(
        "x", "<p>Short update</p>", reference_key="ref-x", title="Episode", images=images,
    )
    assert len(uploads) == 4
    assert posts[0]["data"]["TWITTER"]["uploadIds"] == ["upload_1", "upload_2", "upload_3", "upload_4"]

    uploads.clear()
    posts.clear()
    client.create_post(
        "linkedin", "LinkedIn update", reference_key="ref-li", title="Episode",
        images=images, alt_texts=["Slide one", "Slide two", "Slide three", "Slide four", "Slide five"],
    )
    assert len(uploads) == 1
    linkedin = posts[0]["data"]["LINKEDIN"]
    assert linkedin["uploadIds"] == ["upload_1"]

    uploads.clear()
    posts.clear()
    client.create_post(
        "instagram", "Instagram carousel", reference_key="ref-ig-alt", title="Episode",
        images=images[:3], alt_texts=["Cover slide", "Second slide", "Third slide"],
    )
    carousel = posts[0]["data"]["INSTAGRAM"]["carouselItems"]
    assert carousel == [
        {"uploadId": "upload_1", "altText": "Cover slide"},
        {"uploadId": "upload_2", "altText": "Second slide"},
        {"uploadId": "upload_3", "altText": "Third slide"},
    ]


def test_bundle_social_posts_tiktok_image_carousel(monkeypatch):
    uploads = []
    posts = []

    class UploadResponse:
        ok = True
        status_code = 200

        def json(self):
            return {"id": f"upload_{len(uploads)}"}

    class PostResponse:
        ok = True
        status_code = 201

        def json(self):
            return {"id": "post_tt", "status": "SCHEDULED"}

    def fake_post(url, **kwargs):
        uploads.append(kwargs["files"]["file"])
        return UploadResponse()

    def fake_request(method, url, **kwargs):
        posts.append(kwargs.get("json") or {})
        return PostResponse()

    monkeypatch.setattr("guest_database_manager.bundle_social.requests.post", fake_post)
    monkeypatch.setattr("guest_database_manager.bundle_social.requests.request", fake_request)
    client = BundleSocialClient("key", "team_123")
    images = [_png_bytes(), _png_bytes(), _png_bytes()]
    client.create_post(
        "tiktok", "<p>TikTok caption</p>", reference_key="ref-tt", title="<b>Episode title</b>",
        images=images, alt_texts=["Cover", "Slide 2", "Slide 3"],
    )
    data = posts[0]["data"]["TIKTOK"]
    assert data["type"] == "IMAGE"
    assert data["privacy"] == "PUBLIC_TO_EVERYONE"
    assert data["text"] == "TikTok caption"
    assert data["title"] == "Episode title"
    assert data["uploadIds"] == ["upload_1", "upload_2", "upload_3"]
    assert data["photoCoverIndex"] == 0
    assert all(item[0].endswith(".jpg") for item in uploads)
    assert all(item[1][:2] == b"\xff\xd8" and item[2] == "image/jpeg" for item in uploads)
