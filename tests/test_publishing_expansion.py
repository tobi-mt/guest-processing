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
            assert kwargs["headers"]["Content-Type"] == "application/offset+octet-stream"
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


def test_direct_publish_fans_out_to_all_connected_instagram_accounts(temp_db, monkeypatch):
    from guest_database_manager.social_providers import InstagramPublisher
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "multi-account-test-key")
    service = GuestWebService(temp_db.db_path)
    for label, ig_id, token in (
        ("@mirrortalk.podcast", "17841400001", "token-one"),
        ("@thereelconvos", "17841400002", "token-two"),
    ):
        service.social_accounts.save(
            platform="instagram", account_label=label, username=ig_id,
            credentials={"ig_user_id": ig_id, "page_id": "page", "page_token": token},
        )
    episode = service.create_episode({"guest_name": "Guest", "episode_title": "Episode"})
    episode_id = episode["id"] if isinstance(episode, dict) else int(episode)
    monkeypatch.setattr(
        service.content_amplification, "publish_slides",
        lambda *args, **kwargs: [{"index": 0, "alt_text": "Slide alt", "png": b"png"}],
    )
    monkeypatch.setattr(
        service.social_media, "signed_carousel_path",
        lambda *args, **kwargs: "/signed-slide.jpg",
    )
    calls = []

    def fake_publish(self, *, image_urls, caption, alt_texts=None):
        calls.append((self.ig_id, image_urls, caption))
        return {
            "provider": "instagram",
            "provider_post_id": f"media-{len(calls)}",
            "provider_permalink": f"https://instagram.com/p/test{len(calls)}/",
        }

    monkeypatch.setattr(InstagramPublisher, "publish_images", fake_publish)
    first_credentials = service._first_party_account_credentials("instagram")
    result = service._direct_social_publish(
        int(episode_id), "instagram", "Two-account caption", first_credentials, actor="tester"
    )
    assert len(calls) == 2
    assert len(result["deliveries"]) == 2
    assert {item["account_label"] for item in result["deliveries"]} == {
        "@mirrortalk.podcast", "@thereelconvos",
    }
    assert all(item["status"] == "posted" for item in result["deliveries"])
    assert result["provider_post_id"] == "media-1"


def test_direct_publish_fans_out_to_all_connected_youtube_channels(temp_db, monkeypatch):
    from guest_database_manager.social_providers import YouTubePublisher
    from guest_database_manager import web_interface
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "multi-youtube-test-key")
    service = GuestWebService(temp_db.db_path)
    service.provider_apps.save("youtube", client_id="google-client", client_secret="google-secret")
    for label, channel_id, refresh in (
        ("Mirror Talk: Soulful Conversations", "UCmain", "refresh-main"),
        ("Mirror Talk: Short Soulful Conversations Videos", "UCshorts", "refresh-shorts"),
    ):
        service.social_accounts.save(
            platform="youtube", account_label=label, username=channel_id,
            credentials={"refresh_token": refresh},
        )
    episode = service.create_episode({"guest_name": "Guest", "episode_title": "Video Episode"})
    episode_id = episode["id"] if isinstance(episode, dict) else int(episode)
    monkeypatch.setattr(
        service.content_amplification, "publish_slides",
        lambda *args, **kwargs: [
            {"index": 0, "alt_text": "One", "png": b"one"},
            {"index": 1, "alt_text": "Two", "png": b"two"},
        ],
    )
    render_calls = []
    video_sizes = []

    def fake_render_pack_short(slides, **kwargs):
        render_calls.append(len(slides))
        video_sizes.append(tuple(kwargs.get("size") or ()))
        return b"mp4-bytes"

    monkeypatch.setattr(
        web_interface, "render_pack_short", fake_render_pack_short
    )
    uploads = []

    def fake_upload(self, *, video, title, description, tags=None, privacy="public"):
        uploads.append((self.refresh_token, video, title))
        return {
            "provider": "youtube",
            "provider_post_id": f"vid-{len(uploads)}",
            "provider_permalink": f"https://youtube.com/shorts/vid-{len(uploads)}",
        }

    monkeypatch.setattr(YouTubePublisher, "upload", fake_upload)
    first_credentials = service._first_party_account_credentials("youtube")
    result = service._direct_social_publish(
        int(episode_id), "youtube", "Short description", first_credentials, actor="tester"
    )
    assert render_calls == [2]
    assert video_sizes == [(1080, 1920)]
    assert len(uploads) == 2
    assert {item[0] for item in uploads} == {"refresh-main", "refresh-shorts"}
    assert len(result["deliveries"]) == 2
    assert {item["account_label"] for item in result["deliveries"]} == {
        "Mirror Talk: Soulful Conversations",
        "Mirror Talk: Short Soulful Conversations Videos",
    }


def test_direct_publish_uses_copy_headline_instead_of_raw_name_title(temp_db, monkeypatch):
    from guest_database_manager.social_providers import RedditPublisher
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "title-source-test-key")
    service = GuestWebService(temp_db.db_path)
    service.social_accounts.save(
        platform="reddit",
        account_label="Reddit u/Only-Podcast",
        username="Only-Podcast",
        credentials={"session_cookie": "reddit_session=test", "uh": "modhash"},
    )
    episode = service.create_episode({"guest_name": "Richard G. Riccardi", "episode_title": "Episode"})
    episode_id = episode["id"] if isinstance(episode, dict) else int(episode)
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE episodes SET published_title = ?, episode_title = ? WHERE id = ?",
            ("Richard Riccardi and Tobi Ojekunle", "Richard Riccardi and Tobi Ojekunle", int(episode_id)),
        )
        conn.commit()
    monkeypatch.setattr(
        service.content_amplification, "publish_slides",
        lambda *args, **kwargs: [{"index": 0, "alt_text": "Slide alt", "png": b"png"}],
    )
    calls = []

    def fake_publish(self, *, text, title="", link_url="", **kwargs):
        calls.append((title, text, link_url))
        return {
            "provider": "reddit",
            "provider_post_id": "r1",
            "provider_permalink": "https://www.reddit.com/r/u_Only-Podcast/comments/r1/",
        }

    monkeypatch.setattr(RedditPublisher, "publish_images", fake_publish)
    credentials = service._first_party_account_credentials("reddit")
    service._direct_social_publish(
        int(episode_id),
        "reddit",
        "What Visiting 33 Places of Worship Teaches Us About Faith\n\nBody copy.",
        credentials,
        actor="tester",
    )
    assert calls[0][0] == "What Visiting 33 Places of Worship Teaches Us About Faith"
    assert calls[0][1].startswith("What Visiting 33 Places of Worship")


def test_buffer_publisher_uploads_video_and_posts_to_x(monkeypatch):
    import base64

    from guest_database_manager.buffer_social import BufferPublisher

    def fake_post(url, **kwargs):
        if url == "https://uploads.buffer.com/uploads":
            metadata = kwargs["headers"]["Upload-Metadata"]
            decoded = {}
            for pair in metadata.split(","):
                key, value = pair.split(" ", 1)
                decoded[key] = base64.b64decode(value).decode("utf-8")
            assert decoded["filename"].endswith(".mp4")
            assert decoded["organizationId"] == "org-1"
            assert kwargs["headers"]["Upload-Length"] == str(len(kwargs["data"]))
            return FakeResponse({"id": "vid-1", "status": "ready", "type": "video"}, status=201)
        if url == "https://api.buffer.com":
            query = kwargs["json"]["query"]
            if "channels(input" in query:
                return FakeResponse({"data": {"channels": [
                    {"id": "chan-x", "name": "Mirror Talk X", "service": "twitter", "type": "profile"},
                ]}})
            if "createPost" in query:
                payload = kwargs["json"]["variables"]["input"]
                assert payload["channelId"] == "chan-x"
                assert payload["assets"] == [{"video": {"id": "vid-1"}}]
                assert payload["text"] == "Short X clip caption"
                return FakeResponse({"data": {"createPost": {"post": {
                    "id": "buffer-x-1", "text": payload["text"], "dueAt": payload["dueAt"],
                }}}})
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    publisher = BufferPublisher({"organization_id": "org-1", "api_key": "buffer-key"})
    result = publisher.create_post("x", "Short X clip caption", videos=[b"fake-mp4-bytes"])
    assert result["provider"] == "buffer"
    assert result["provider_post_id"] == "buffer-x-1"
    assert result["provider_status"] == "SCHEDULED"


def test_buffer_publisher_downloads_video_from_public_url(monkeypatch):
    from guest_database_manager import buffer_social
    from guest_database_manager.buffer_social import BufferPublisher

    monkeypatch.setattr(buffer_social.time, "sleep", lambda _seconds: None)

    def fake_post(url, **kwargs):
        if url == "https://uploads.buffer.com/uploads/url":
            assert kwargs["json"]["url"] == "https://go.mirrortalkpodcast.com/media/clip.mp4"
            assert kwargs["json"]["metadata"]["filename"].endswith(".mp4")
            assert kwargs["headers"]["Prefer"] == "wait=30"
            return FakeResponse({"id": "vid-url", "status": "processing"}, status=202)
        if url == "https://api.buffer.com":
            query = kwargs["json"]["query"]
            if "assets(input" in query:
                assert kwargs["json"]["variables"]["input"]["ids"] == ["vid-url"]
                return FakeResponse({"data": {"assets": {"edges": [
                    {"node": {"id": "vid-url", "status": "ready"}},
                ]}}})
            if "channels(input" in query:
                return FakeResponse({"data": {"channels": [
                    {"id": "chan-x", "name": "Mirror Talk X", "service": "twitter", "type": "profile"},
                ]}})
            if "createPost" in query:
                payload = kwargs["json"]["variables"]["input"]
                assert payload["assets"] == [{"video": {"id": "vid-url"}}]
                return FakeResponse({"data": {"createPost": {"post": {
                    "id": "buffer-x-2", "text": payload["text"], "dueAt": payload["dueAt"],
                }}}})
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    publisher = BufferPublisher({"organization_id": "org-1", "api_key": "buffer-key"})
    result = publisher.create_post(
        "x", "Short X clip caption", video_urls=["https://go.mirrortalkpodcast.com/media/clip.mp4"]
    )
    assert result["provider_post_id"] == "buffer-x-2"


def test_tiktok_amplification_posts_the_animated_short_video(temp_db, monkeypatch):
    from guest_database_manager import web_interface
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "TikTok Guest",
        "episode_title": "A Vertical Short Episode",
        "category": "Healing",
        "published_description": "A grounded conversation about rebuilding after a hard season.",
        "release_status": "released",
        "production_status": "released",
    })
    monkeypatch.setattr(
        service.content_amplification,
        "publish_slides",
        lambda *args, **kwargs: [
            {"index": index, "alt_text": f"Slide {index}", "png": b"png-bytes"}
            for index in range(5)
        ],
    )
    render_calls = []

    def fake_render_short(slides, *, size=(1080, 1920), **kwargs):
        render_calls.append((len(slides), tuple(size)))
        return b"fake-tiktok-short-mp4"

    monkeypatch.setattr(web_interface, "render_pack_short", fake_render_short)
    buffer_calls = []

    class FakeBuffer:
        def channel_platforms(self):
            return {"tiktok": {"id": "chan-tiktok", "name": "Mirror Talk TikTok"}}

        def create_post(self, platform, body, **kwargs):
            buffer_calls.append((platform, body, kwargs))
            return {
                "provider": "buffer",
                "provider_post_id": "buffer-tiktok-video-1",
                "provider_permalink": "",
                "provider_status": "SCHEDULED",
                "due_at": "2026-12-23T16:00:00.000Z",
            }

    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBuffer())
    result = service.publish_amplification_draft(
        int(episode["id"]), "tiktok",
        "A grounded conversation about rebuilding after a hard season. Full conversation — link in bio.",
        actor="tester",
    )
    assert result["provider"] == "buffer"
    assert render_calls == [(5, (1080, 1920))]
    assert len(buffer_calls) == 1
    platform, body, kwargs = buffer_calls[0]
    assert platform == "tiktok"
    assert kwargs["videos"] == [b"fake-tiktok-short-mp4"]
    assert "images" not in kwargs
    assert "link in bio" in body.lower()
