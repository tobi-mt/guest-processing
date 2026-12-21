"""Tests for Buffer, WordPress blog packs, and YouTube Short video rendering."""

import json
from io import BytesIO

from PIL import Image


class FakeResponse:
    def __init__(self, payload=None, status=200, headers=None):
        self._payload = payload if payload is not None else {}
        self.status_code = status
        self.ok = 200 <= status < 300
        self.headers = headers or {}
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload


def test_buffer_publisher_uploads_assets_and_schedules_tiktok_post(monkeypatch):
    from guest_database_manager.buffer_social import BufferPublisher

    calls = []
    uploaded_ids = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url == "https://uploads.buffer.com/uploads":
            assert kwargs["headers"]["Tus-Resumable"] == "1.0.0"
            assert kwargs["headers"]["Upload-Length"] == str(len(kwargs["data"]))
            metadata = kwargs["headers"]["Upload-Metadata"]
            assert "filename " in metadata and "organizationId " in metadata
            uploaded_ids.append(f"asset-{len(uploaded_ids) + 1}")
            return FakeResponse({"id": uploaded_ids[-1], "status": "ready"}, status=201)
        if url == "https://api.buffer.com":
            query = kwargs["json"]["query"]
            if "channels(input" in query:
                assert kwargs["json"]["variables"]["input"]["organizationId"] == "org-1"
                return FakeResponse({"data": {"channels": [
                    {"id": "chan-tiktok", "name": "Mirror Talk TikTok", "service": "tiktok", "type": "profile"},
                    {"id": "chan-x", "name": "Mirror Talk X", "service": "twitter", "type": "profile"},
                ]}})
            if "createPost" in query:
                payload = kwargs["json"]["variables"]["input"]
                assert payload["channelId"] == "chan-tiktok"
                assert payload["schedulingType"] == "automatic"
                assert payload["mode"] == "customScheduled"
                assert payload["text"].startswith("A thoughtful conversation")
                assert payload["assets"] == [{"image": {"id": uploaded_ids[0]}}, {"image": {"id": uploaded_ids[1]}}]
                return FakeResponse({"data": {"createPost": {"post": {
                    "id": "buffer-post-1", "text": payload["text"], "dueAt": payload["dueAt"],
                }}}})
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    publisher = BufferPublisher({"organization_id": "org-1", "api_key": "buffer-key"})
    verified = publisher.verify()
    assert verified["platforms"]["tiktok"]["channel_id"] == "chan-tiktok"
    assert verified["platforms"]["x"]["channel_id"] == "chan-x"

    result = publisher.create_post(
        "tiktok", "A thoughtful conversation from Mirror Talk.",
        images=[b"image-one", b"image-two"],
    )
    assert result["provider"] == "buffer"
    assert result["provider_post_id"] == "buffer-post-1"
    assert result["provider_status"] == "SCHEDULED"
    assert result["due_at"].endswith("Z")


def test_wordpress_gallery_publishes_uploaded_slides_with_alt_and_cta(monkeypatch):
    from guest_database_manager.first_party_publisher import WordPressPublisher

    calls = []
    media_counter = {"n": 0}

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/wp-json/wp/v2/media"):
            media_counter["n"] += 1
            assert "attachment; filename=" in kwargs["headers"]["Content-Disposition"]
            assert kwargs["data"].startswith(b"PNG")
            return FakeResponse({
                "id": 700 + media_counter["n"],
                "source_url": f"https://site.example/wp-content/uploads/slide-{media_counter['n']}.png",
            })
        if url.endswith("/wp-json/wp/v2/posts"):
            content = kwargs["json"]["content"]
            assert "mirror-talk-gallery" in content
            assert content.count("<figure") == 2
            assert 'alt="Slide alt 1"' in content
            assert "Listen to the full conversation" in content
            assert "https://podcast.example/l/909/wordpress" in content
            assert kwargs["json"]["status"] == "publish"
            return FakeResponse({"id": 501, "link": "https://site.example/mirror-talk-episode/"})
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr("guest_database_manager.first_party_publisher.requests.post", fake_post)
    publisher = WordPressPublisher({
        "base_url": "https://site.example",
        "username": "mirrortalk",
        "app_password": "app password",
    })
    result = publisher.publish_gallery(
        title="A Mirror Talk episode",
        body="First editorial paragraph.\n\nSecond editorial paragraph.",
        images=[b"PNG-one", b"PNG-two"],
        alt_texts=["Slide alt 1", "Slide alt 2"],
        link_url="https://podcast.example/l/909/wordpress",
    )
    assert result["provider"] == "wordpress"
    assert result["provider_post_id"] == "501"
    assert result["provider_permalink"] == "https://site.example/mirror-talk-episode/"
    assert result["media_ids"] == ["701", "702"]
    post_call = calls[-1][1]["json"]
    assert "First editorial paragraph." in post_call["content"]
    assert "Second editorial paragraph." in post_call["content"]


def test_render_pack_short_produces_mp4_with_audio():
    from guest_database_manager.social_video import render_pack_short

    slides = []
    for color in ((180, 70, 30), (40, 110, 160)):
        image = Image.new("RGB", (240, 300), color)
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        slides.append({"png": buffer.getvalue()})
    video = render_pack_short(
        slides, size=(180, 320), fps=5, seconds_per_slide=0.6, crossfade_seconds=0.2,
    )
    assert len(video) > 1500
    assert b"ftyp" in video[:64]
    assert b"moov" in video


def test_manual_publish_cancels_pending_automatic_row_for_same_platform(temp_db):
    from guest_database_manager.content_amplification import ContentAmplification

    with temp_db._connect() as conn:
        episode_id = conn.execute(
            "INSERT INTO episodes (guest_name, episode_title) VALUES ('Guest', 'Episode')"
        ).lastrowid
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status)
               VALUES (?, 'x', ?, 'Pending', 'pending-x', 'queued')""",
            (episode_id, f"amplify_episode_{episode_id}"),
        )
        conn.commit()
    amplifier = ContentAmplification(temp_db.db_path)
    amplifier.record_external_post(
        episode_id=int(episode_id), platform="x", text="Manual publish",
        idempotency_key="manual:x", provider="buffer", provider_status="SCHEDULED",
        provider_post_id="buf-1",
    )
    with temp_db._connect() as conn:
        rows = conn.execute(
            "SELECT status, provider, provider_post_id FROM amplification_posts WHERE episode_id = ? ORDER BY id",
            (episode_id,),
        ).fetchall()
    assert rows[0][0] == "cancelled"
    assert rows[1] == ("sent", "buffer", "buf-1")
