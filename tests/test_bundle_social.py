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

    with pytest.raises(BundleSocialError, match="requires a video"):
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
