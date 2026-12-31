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


def test_instagram_publish_reel_surfaces_meta_error_detail(monkeypatch):
    import pytest

    from guest_database_manager import social_providers
    from guest_database_manager.social_providers import InstagramPublisher, PublisherError

    calls = []

    def fake_post(url, **kwargs):
        calls.append(url)
        if url.endswith("/media"):
            return FakeResponse({"id": "container-1"})
        if url.endswith("/media_publish"):
            return FakeResponse({
                "error": {
                    "message": "Media publish failed",
                    "error_user_msg": "This account cannot publish right now.",
                    "code": 9007,
                    "error_subcode": 2207052,
                }
            }, status=400)
        raise AssertionError(url)

    def fake_get(url, **kwargs):
        return FakeResponse({"status_code": "FINISHED"})

    monkeypatch.setattr(social_providers.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(social_providers.requests, "post", fake_post)
    monkeypatch.setattr(social_providers.requests, "get", fake_get)
    publisher = InstagramPublisher({"ig_user_id": "17841400001", "page_token": "token"})
    with pytest.raises(PublisherError) as excinfo:
        publisher.publish_reel(video_url="https://go.mirrortalkpodcast.com/media/clip.mp4", caption="Caption")
    message = str(excinfo.value)
    assert "HTTP 400" in message
    assert "Media publish failed" in message
    assert "code 9007/2207052" in message


def test_buffer_publisher_reads_and_normalizes_post_metrics(monkeypatch):
    from guest_database_manager.buffer_social import BufferPublisher

    def fake_post(url, **kwargs):
        assert url == "https://api.buffer.com"
        query = kwargs["json"]["query"]
        assert "BufferPostMetrics" in query
        return FakeResponse({"data": {"post": {
            "id": "buf-post-1",
            "metricsUpdatedAt": "2026-12-24T10:00:00Z",
            "metrics": [
                {"name": "Impressions", "type": "impressions", "unit": "count", "value": 120},
                {"name": "Likes", "type": "likes", "unit": "count", "value": 9},
                {"name": "Replies", "type": "comments", "unit": "count", "value": 2},
                {"name": "Reposts", "type": "shares", "unit": "count", "value": 3},
                {"name": "Video Views", "type": "views", "unit": "count", "value": 80},
            ],
        }}})

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    publisher = BufferPublisher({"organization_id": "org-1", "api_key": "buffer-key"})
    metrics = publisher.get_post_metrics("buf-post-1")
    assert metrics["impressions"] == 120
    assert metrics["likes"] == 9
    assert metrics["comments"] == 2
    assert metrics["shares"] == 3
    assert metrics["views"] == 80
    assert metrics["metrics_updated_at"] == "2026-12-24T10:00:00Z"


def test_metrics_refresh_collects_per_account_deliveries_and_all_providers(temp_db, monkeypatch):
    from guest_database_manager.db_connection import connect_database
    from guest_database_manager.social_providers import InstagramPublisher, LinkedInPublisher
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "metrics-delivery-key")
    monkeypatch.setenv("MIRROR_TALK_PUBLIC_URL", "https://go.mirrortalkpodcast.com")
    service = GuestWebService(temp_db.db_path)
    ig_main = service.social_accounts.save(
        platform="instagram", account_label="@mirrortalk.podcast", username="17841400001",
        credentials={"ig_user_id": "17841400001", "page_id": "page", "page_token": "token-1"},
    )
    ig_second = service.social_accounts.save(
        platform="instagram", account_label="@thereelconvos", username="17841400002",
        credentials={"ig_user_id": "17841400002", "page_id": "page", "page_token": "token-2"},
    )
    service.social_accounts.save(
        platform="linkedin", account_label="Mirror Talk Company Page", username="123",
        credentials={"access_token": "li-token", "author_urn": "urn:li:organization:123"},
    )
    episode = service.create_episode({
        "guest_name": "Metrics Guest", "episode_title": "Metrics Episode",
        "release_status": "released", "production_status": "released",
    })
    studio = service.social_studio
    studio.import_clips(
        [
            {"source_filename": f"MG - Clip {index}.mp4", "initials": "MG", "guest_name": "Metrics Guest",
             "episode_id": episode["id"], "topic": f"Metric {index}", "duration_seconds": 40,
             "bundle_upload_id": f"u_m_{index}"}
            for index in range(1, 4)
        ],
        actor="test",
    )
    clip_ids = [int(clip["id"]) for clip in studio.library()["clips"]]
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key,
                provider, provider_post_id, sent_at)
               VALUES (?, 'instagram', 'Instagram caption', '2026-12-23T09:00:00+00:00',
                       'posted', 'metrics-ig', 'instagram', 'ig-primary-media',
                       datetime('now', '-2 days'))""",
            (clip_ids[0],),
        )
        ig_post_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key,
                provider, provider_post_id, sent_at)
               VALUES (?, 'x', 'X clip caption', '2026-12-23T09:00:00+00:00',
                       'posted', 'metrics-x', 'buffer', 'buffer-x-post',
                       datetime('now', '-2 days'))""",
            (clip_ids[1],),
        )
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key,
                provider, provider_post_id, sent_at)
               VALUES (?, 'linkedin', 'LinkedIn clip caption', '2026-12-23T09:00:00+00:00',
                       'posted', 'metrics-li', 'linkedin', 'urn:li:share:9',
                       datetime('now', '-2 days'))""",
            (clip_ids[2],),
        )
        conn.commit()
    studio.record_post_deliveries(ig_post_id, [
        {"account_id": ig_main["id"], "platform": "instagram", "account_label": "@mirrortalk.podcast",
         "provider": "instagram", "provider_post_id": "media-main", "provider_permalink": "https://instagram.com/reel/main/",
         "status": "posted", "attempts": 1},
        {"account_id": ig_second["id"], "platform": "instagram", "account_label": "@thereelconvos",
         "provider": "instagram", "provider_post_id": "media-second", "provider_permalink": "https://instagram.com/reel/second/",
         "status": "posted", "attempts": 1},
    ])

    def fake_ig_metrics(self, media_id):
        if media_id == "media-main":
            return {"likes": 10, "comments": 2, "shares": 1, "views": 100, "saves": 3}
        return {"likes": 4, "comments": 0, "shares": 0, "views": 50, "saves": 1}

    class FakeBufferMetrics:
        def get_post_metrics(self, post_id):
            assert post_id == "buffer-x-post"
            return {"likes": 3, "comments": 1, "shares": 2, "views": 40}

    monkeypatch.setattr(InstagramPublisher, "metrics", fake_ig_metrics)
    monkeypatch.setattr(LinkedInPublisher, "metrics", lambda self, post_id: {"likes": 5, "comments": 1})
    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBufferMetrics())

    assert service._refresh_social_metrics() >= 3
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        ig_deliveries = conn.execute(
            """SELECT account_id, likes, comments, shares, views, score, error
               FROM social_clip_delivery_metrics
               WHERE clip_post_id=? ORDER BY account_id""",
            (ig_post_id,),
        ).fetchall()
        assert len(ig_deliveries) == 2
        assert {int(row["account_id"]) for row in ig_deliveries} == {int(ig_main["id"]), int(ig_second["id"])}
        ig_post = conn.execute(
            "SELECT metric_likes, metric_replies, metric_reposts, metric_score FROM social_clip_posts WHERE id=?",
            (ig_post_id,),
        ).fetchone()
        assert int(ig_post["metric_likes"]) == 14
        assert int(ig_post["metric_replies"]) == 2
        assert int(ig_post["metric_reposts"]) == 1
        assert float(ig_post["metric_score"]) > 0.2
        source_rows = conn.execute(
            """SELECT platform, provider, likes, comments, shares, views
               FROM social_clip_delivery_metrics
               WHERE clip_post_id != ? ORDER BY platform""",
            (ig_post_id,),
        ).fetchall()
        by_platform = {row["platform"]: row for row in source_rows}
        assert by_platform["x"]["provider"] == "buffer"
        assert int(by_platform["x"]["likes"]) == 3
        assert int(by_platform["x"]["views"]) == 40
        assert by_platform["linkedin"]["provider"] == "linkedin"
        assert int(by_platform["linkedin"]["likes"]) == 5


def test_short_video_rendering_is_cached_for_identical_slides(temp_db, monkeypatch):
    from guest_database_manager import web_interface
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    calls = []

    def fake_render(slides, *, size):
        calls.append((len(slides), tuple(size)))
        return b"fake-short-video-mp4"

    monkeypatch.setattr(web_interface, "render_pack_short", fake_render)
    slides = [{"png": b"slide-one"}, {"png": b"slide-two"}]
    first = service._render_platform_short_video(999, "tiktok", slides)
    second = service._render_platform_short_video(999, "tiktok", slides)
    assert first == second == b"fake-short-video-mp4"
    assert calls == [(2, (1080, 1920))]


def test_metrics_refresh_backs_off_failures_without_starving_other_posts(temp_db, monkeypatch):
    from guest_database_manager.db_connection import connect_database
    from guest_database_manager.social_providers import PublisherError
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Backoff Guest", "episode_title": "Backoff Episode",
        "release_status": "released", "production_status": "released",
    })
    studio = service.social_studio
    studio.import_clips(
        [{
            "source_filename": "BG - Clip.mp4", "initials": "BG", "guest_name": "Backoff Guest",
            "episode_id": episode["id"], "topic": "Backoff", "duration_seconds": 40,
            "bundle_upload_id": "u_backoff",
        }],
        actor="test",
    )
    clip_id = int(studio.library()["clips"][0]["id"])
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key,
                provider, provider_post_id, sent_at)
               VALUES (?, 'x', 'Caption', '2026-12-22T09:00:00+00:00', 'posted',
                       'backoff-x', 'buffer', 'buffer-post-1', datetime('now', '-2 days'))""",
            (clip_id,),
        )
        post_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.commit()

    class FakeBufferMetrics:
        def get_post_metrics(self, post_id):
            raise PublisherError("Buffer API rate limit reached; retry later.")

    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBufferMetrics())
    monkeypatch.setattr(service, "_fetch_clip_metrics", lambda *args, **kwargs: (_ for _ in ()).throw(
        PublisherError("Buffer API rate limit reached; retry later.")
    ))
    assert service._refresh_social_metrics() == 0
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        row = conn.execute(
            """SELECT metrics_at, metrics_attempted_at, metrics_retry_at, metrics_error
               FROM social_clip_posts WHERE id=?""",
            (post_id,),
        ).fetchone()
    assert row["metrics_at"] is None
    assert row["metrics_attempted_at"]
    assert "rate limit" in row["metrics_error"]
    assert row["metrics_retry_at"]
    assert all(int(post["id"]) != post_id for post in studio.posts_needing_metrics(limit=50))
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """UPDATE social_clip_posts
               SET metrics_retry_at=datetime('now', '-1 minute') WHERE id=?""",
            (post_id,),
        )
        conn.commit()
    assert any(int(post["id"]) == post_id for post in studio.posts_needing_metrics(limit=50))
    studio.record_metrics(post_id, likes=4, reposts=1, replies=0, score=0.8)
    with connect_database(temp_db.db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        row = conn.execute(
            """SELECT metrics_at, metrics_retry_at, metrics_error, metric_score
               FROM social_clip_posts WHERE id=?""",
            (post_id,),
        ).fetchone()
    assert row["metrics_at"] is not None
    assert row["metrics_retry_at"] is None
    assert row["metrics_error"] == ""


def test_buffer_channel_lookup_is_cached_to_protect_rate_limits(monkeypatch):
    from guest_database_manager.buffer_social import BufferPublisher

    calls = []

    def fake_post(url, **kwargs):
        calls.append(url)
        return FakeResponse({"data": {"channels": [
            {"id": "ch-x", "name": "Mirror Talk", "service": "twitter"},
            {"id": "ch-tiktok", "name": "Mirror Talk", "service": "tiktok"},
        ]}})

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    publisher = BufferPublisher({
        "organization_id": "org-1", "api_key": "buffer-key", "platforms": ["x", "tiktok"],
    })
    first = publisher.channel_platforms()
    second = publisher.channel_platforms()
    other_instance = BufferPublisher({
        "organization_id": "org-1", "api_key": "buffer-key", "platforms": ["x", "tiktok"],
    })
    third = other_instance.channel_platforms()
    assert set(first) == set(second) == set(third) == {"x", "tiktok"}
    assert first["x"]["id"] == "ch-x"
    assert len(calls) == 1


def test_buffer_links_linkedin_company_page_and_rejects_personal_profile(monkeypatch):
    import base64
    import pytest

    from guest_database_manager.buffer_social import BufferPublisher
    from guest_database_manager.social_providers import PublisherError

    channels = [
        {"id": "li-personal", "name": "Tobi Ojekunle", "service": "linkedin", "type": "profile"},
        {"id": "li-company", "name": "Mirror Talk Podcast", "service": "linkedin", "type": "page"},
    ]
    calls = []

    def fake_post(url, **kwargs):
        calls.append(url)
        if url == "https://uploads.buffer.com/uploads":
            metadata = kwargs["headers"]["Upload-Metadata"]
            assert base64.b64decode(metadata.split(",")[0].split(" ", 1)[1]).decode().endswith(".png")
            return FakeResponse({"id": "img-li-1", "status": "ready", "type": "image"}, status=201)
        if url == "https://api.buffer.com":
            query = kwargs["json"]["query"]
            if "channels(input" in query:
                return FakeResponse({"data": {"channels": channels}})
            if "createPost" in query:
                payload = kwargs["json"]["variables"]["input"]
                assert payload["channelId"] == "li-company"
                assert payload["assets"] == [{"image": {"id": "img-li-1"}}]
                return FakeResponse({"data": {"createPost": {"post": {
                    "id": "buffer-li-1", "text": payload["text"], "dueAt": payload["dueAt"],
                }}}})
        raise AssertionError(url)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    publisher = BufferPublisher({
        "organization_id": "org-1", "api_key": "buffer-key", "platforms": ["linkedin"],
    })
    mapped = publisher.channel_platforms()
    assert mapped["linkedin"]["id"] == "li-company"
    result = publisher.create_post("linkedin", "Company page post", images=[b"png-bytes"])
    assert result["provider"] == "buffer"
    assert result["provider_post_id"] == "buffer-li-1"

    monkeypatch.setattr(publisher, "channels", lambda: [channels[0]])
    assert publisher.channel_platforms() == {}
    with pytest.raises(PublisherError) as excinfo:
        publisher.create_post("linkedin", "Company page post", images=[b"png-bytes"])
    assert "Company Page" in str(excinfo.value)
    assert "personal" in str(excinfo.value).lower()


def test_linkedin_amplification_publishes_through_buffer_when_direct_api_unavailable(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "LinkedIn Guest",
        "episode_title": "A LinkedIn Company Page Episode",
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
    buffer_calls = []

    class FakeBuffer:
        platforms = ["tiktok", "x", "linkedin"]

        def channel_platforms(self):
            return {"linkedin": {"id": "chan-li", "name": "Mirror Talk Podcast", "type": "page"}}

        def create_post(self, platform, body, **kwargs):
            buffer_calls.append((platform, body, kwargs))
            return {
                "provider": "buffer",
                "provider_post_id": "buffer-li-post-1",
                "provider_permalink": "",
                "provider_status": "SCHEDULED",
                "due_at": "2026-12-26T14:28:00.000Z",
            }

    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBuffer())
    result = service.publish_amplification_draft(
        int(episode["id"]), "linkedin",
        "A grounded conversation about rebuilding after a hard season. Full conversation — link in comments.",
        actor="tester",
    )
    assert result["provider"] == "buffer"
    assert result["platform"] == "linkedin"
    assert len(buffer_calls) == 1
    platform, _body, kwargs = buffer_calls[0]
    assert platform == "linkedin"
    assert len(kwargs["images"]) == 5
    assert "videos" not in kwargs


def test_buffer_long_rate_limit_does_not_retry_or_hammer_api(monkeypatch):
    import pytest

    from guest_database_manager import buffer_social
    from guest_database_manager.buffer_social import BufferPublisher
    from guest_database_manager.social_providers import PublisherError

    calls = []

    class RateLimitedResponse(FakeResponse):
        def __init__(self, payload, *, status=429, headers=None):
            super().__init__(payload, status=status)
            self.headers = headers or {}

    def fake_post(url, **kwargs):
        calls.append(url)
        return RateLimitedResponse(
            {"errors": [{"message": "Too many requests"}]},
            status=429,
            headers={"Retry-After": "7950"},
        )

    monkeypatch.setattr(buffer_social.requests, "post", fake_post)
    buffer_social._BUFFER_RATE_LIMIT_UNTIL.clear()
    try:
        publisher = BufferPublisher({
            "organization_id": "org-1", "api_key": "rate-limited-key", "platforms": ["linkedin"],
        })
        with pytest.raises(PublisherError) as first:
            publisher.channel_platforms()
        assert "rate limit" in str(first.value).lower()
        assert len(calls) == 1
        with pytest.raises(PublisherError):
            publisher.channel_platforms()
        assert len(calls) == 1
    finally:
        buffer_social._BUFFER_RATE_LIMIT_UNTIL.clear()


def test_buffer_instagram_channel_matches_exact_user_id_and_posts_reel(monkeypatch):
    import base64
    import pytest

    from guest_database_manager.buffer_social import BufferPublisher
    from guest_database_manager.social_providers import PublisherError

    calls = []

    def fake_post(url, **kwargs):
        calls.append(url)
        if url == "https://uploads.buffer.com/uploads":
            metadata = kwargs["headers"]["Upload-Metadata"]
            decoded = {}
            for pair in metadata.split(","):
                key, value = pair.split(" ", 1)
                decoded[key] = base64.b64decode(value).decode("utf-8")
            assert decoded["filename"].endswith(".mp4")
            return FakeResponse({"id": "vid-ig-1", "status": "ready", "type": "video"}, status=201)
        if url == "https://api.buffer.com":
            query = kwargs["json"]["query"]
            if "channels(input" in query:
                return FakeResponse({"data": {"channels": [
                    {"id": "ig-other", "name": "thereelconvos", "service": "instagram",
                     "type": "business", "serviceId": "17841400002",
                     "externalLink": "https://instagram.com/thereelconvos"},
                    {"id": "ig-main", "name": "mirrortalk.podcast", "service": "instagram",
                     "type": "business", "serviceId": "17841400001",
                     "externalLink": "https://instagram.com/mirrortalk.podcast"},
                ]}})
            if "createPost" in query:
                payload = kwargs["json"]["variables"]["input"]
                assert payload["channelId"] == "ig-main"
                assert payload["assets"] == [{"video": {"id": "vid-ig-1"}}]
                assert payload["metadata"]["instagram"]["type"] == "reel"
                assert payload["metadata"]["instagram"]["shouldShareToFeed"] is True
                return FakeResponse({"data": {"createPost": {"post": {
                    "id": "buffer-ig-1", "text": payload["text"], "dueAt": payload["dueAt"],
                }}}})
        raise AssertionError(url)

    monkeypatch.setattr("guest_database_manager.buffer_social.requests.post", fake_post)
    publisher = BufferPublisher({
        "organization_id": "org-1", "api_key": "buffer-key", "platforms": ["instagram"],
    })
    result = publisher.create_post(
        "instagram", "Reel caption",
        videos=[b"vertical-mp4"],
        instagram_user_id="17841400001",
        instagram_username="mirrortalk.podcast",
    )
    assert result["provider_post_id"] == "buffer-ig-1"
    with pytest.raises(PublisherError) as excinfo:
        publisher.create_post(
            "instagram", "Wrong account",
            videos=[b"vertical-mp4"],
            instagram_user_id="17841499999",
            instagram_username="unknown",
        )
    assert "Connect @unknown" in str(excinfo.value)


def test_instagram_carousel_media_failure_retries_then_falls_back_to_single_image(temp_db, monkeypatch):
    import pytest

    from guest_database_manager.social_providers import PublisherError
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "ig-carousel-retry-key")
    service = GuestWebService(temp_db.db_path)
    slides = [
        {"index": 0, "alt_text": "Cover", "png": b"cover"},
        {"index": 1, "alt_text": "Point", "png": b"point"},
    ]
    attempts = []

    class FakePublisher:
        def publish_images(self, *, image_urls, caption, alt_texts=None):
            attempts.append(list(image_urls))
            if len(attempts) == 1:
                raise PublisherError(
                    "Instagram rejected carousel image 1 (HTTP 400): Only photo or video can be accepted as media type.; "
                    "Die Mediendatei konnte nicht von dieser URI abgerufen werden."
                )
            if len(attempts) == 2:
                raise PublisherError("Instagram rejected carousel image 1 (HTTP 400).")
            return {"provider": "instagram", "provider_post_id": "single-1", "provider_permalink": ""}

    generated = {"count": 0}

    def urls_factory():
        generated["count"] += 1
        return [f"https://go.mirrortalkpodcast.com/slide-{generated['count']}-{i}.jpg" for i in range(len(slides))]

    monkeypatch.setattr(service, "_buffer_social_client", lambda: None)
    result = service._publish_instagram_with_fallback(
        FakePublisher(),
        urls_factory=urls_factory,
        caption="Caption",
        alt_texts=["Cover", "Point"],
        slides=slides,
        target={"id": None, "credentials": {}},
    )
    assert result["provider_post_id"] == "single-1"
    assert len(attempts) == 3
    assert len(attempts[0]) == 2
    assert len(attempts[1]) == 2
    assert attempts[0] != attempts[1]
    assert len(attempts[2]) == 1
    assert generated["count"] == 3

    attempts.clear()
    class AlwaysFail:
        def publish_images(self, *, image_urls, caption, alt_texts=None):
            attempts.append(list(image_urls))
            raise PublisherError(f"Instagram rejected carousel image 1 (HTTP 400): {image_urls}")

    with pytest.raises(PublisherError) as excinfo:
        service._publish_instagram_with_fallback(
            AlwaysFail(),
            urls_factory=urls_factory,
            caption="Caption",
            alt_texts=["Cover", "Point"],
            slides=slides,
            target={"id": None, "credentials": {}},
        )
    message = str(excinfo.value)
    assert "Direct carousel failed" in message
    assert "Fresh-URL carousel retry failed" in message
    assert "Single-image fallback failed" in message
    assert len(attempts) == 3


def test_direct_instagram_image_publish_falls_back_to_exact_buffer_channel(temp_db, monkeypatch):
    from guest_database_manager.social_providers import InstagramPublisher, PublisherError
    from guest_database_manager.web_interface import GuestWebService

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "ig-image-buffer-key")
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
        lambda *args, **kwargs: [{"index": 0, "alt_text": "Slide alt", "png": b"slide-png"}],
    )
    monkeypatch.setattr(
        service.social_media, "signed_carousel_path",
        lambda *args, **kwargs: "/signed-slide.jpg",
    )
    direct_calls = []

    def fake_publish_images(self, *, image_urls, caption, alt_texts=None):
        direct_calls.append(self.ig_id)
        if self.ig_id == "17841400001":
            raise PublisherError("Instagram rejected the publish (HTTP 400): code -1/2207085.")
        return {
            "provider": "instagram",
            "provider_post_id": "media-direct-2",
            "provider_permalink": "https://instagram.com/p/media-direct-2/",
        }

    buffer_calls = []

    class FakeBuffer:
        def create_post(self, platform, caption, **kwargs):
            buffer_calls.append({"platform": platform, "caption": caption, **kwargs})
            return {
                "provider": "buffer",
                "provider_post_id": "buffer-ig-image-1",
                "provider_permalink": "",
                "provider_status": "SCHEDULED",
                "due_at": "2026-12-25T16:50:00.000Z",
            }

    monkeypatch.setattr(InstagramPublisher, "publish_images", fake_publish_images)
    monkeypatch.setattr(service, "_buffer_social_client", lambda: FakeBuffer())
    credentials = service._first_party_account_credentials("instagram")
    result = service._direct_social_publish(
        int(episode_id), "instagram", "Caption", credentials, actor="tester"
    )
    assert sorted(direct_calls) == ["17841400001", "17841400002"]
    assert len(buffer_calls) == 1
    assert buffer_calls[0]["platform"] == "instagram"
    assert buffer_calls[0]["instagram_user_id"] == "17841400001"
    assert buffer_calls[0]["images"] == [b"slide-png"]
    deliveries = {item["account_label"]: item for item in result["deliveries"]}
    assert deliveries["@mirrortalk.podcast"]["provider"] == "buffer"
    assert deliveries["@mirrortalk.podcast"]["status"] == "posted"
    assert deliveries["@thereelconvos"]["provider"] == "instagram"
