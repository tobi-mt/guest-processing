import io
import os
import time

import pytest

from guest_database_manager.social_media import (
    SocialMediaStore,
    parse_range,
)
from guest_database_manager.first_party_publisher import PublisherError


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_SOCIAL_TOKEN_KEY", "test-signing-key-with-enough-length")


def test_store_writes_the_uploaded_bytes(tmp_path):
    store = SocialMediaStore(tmp_path / "db.sqlite", directory=tmp_path / "media")

    written = store.store(7, io.BytesIO(b"clip-bytes"))

    assert written == 10
    assert store.exists(7)
    assert store.path_for(7).read_bytes() == b"clip-bytes"
    assert store.staged_clip_ids() == [7]


def test_store_replaces_previous_upload_and_rejects_empty_files(tmp_path):
    store = SocialMediaStore(tmp_path / "db.sqlite", directory=tmp_path / "media")
    store.store(3, io.BytesIO(b"old"))

    store.store(3, io.BytesIO(b"new"))

    assert store.path_for(3).read_bytes() == b"new"
    with pytest.raises(PublisherError):
        store.store(3, io.BytesIO(b""))


def test_signed_path_round_trips_and_rejects_tampering(tmp_path):
    store = SocialMediaStore(tmp_path / "db.sqlite", directory=tmp_path / "media")
    path = store.signed_path(12, ttl_seconds=300)
    _, clip, expires, token, filename = path.strip("/").split("/")

    assert store.verify(clip, expires, token, filename)
    assert not store.verify(clip, expires, token + "x", filename)
    assert not store.verify(clip, str(int(expires) - 10_000), token, filename)


def test_expired_links_are_rejected(tmp_path, monkeypatch):
    store = SocialMediaStore(tmp_path / "db.sqlite", directory=tmp_path / "media")
    monkeypatch.setattr(time, "time", lambda: 1_000_000)
    path = store.signed_path(12, ttl_seconds=60)
    _, clip, expires, token, filename = path.strip("/").split("/")

    monkeypatch.setattr(time, "time", lambda: 1_000_000 + 3600)

    assert not store.verify(clip, expires, token, filename)


def test_cleanup_removes_stale_but_keeps_recent_clips(tmp_path):
    store = SocialMediaStore(tmp_path / "db.sqlite", directory=tmp_path / "media")
    store.store(1, io.BytesIO(b"a"))
    store.store(2, io.BytesIO(b"b"))
    old = time.time() - 72 * 3600
    os.utime(store.path_for(1), (old, old))

    removed = store.cleanup(older_than_hours=48)

    assert removed == 1
    assert not store.exists(1)
    assert store.exists(2)


@pytest.mark.parametrize(
    ("header", "size", "expected"),
    [
        ("bytes=0-99", 1000, (0, 99)),
        ("bytes=100-", 1000, (100, 999)),
        ("bytes=-50", 1000, (950, 999)),
        ("bytes=0-5000", 1000, (0, 999)),
        ("", 1000, None),
        ("bytes=abc-def", 1000, None),
        ("bytes=1000-", 1000, None),
        ("items=0-10", 1000, None),
    ],
)
def test_parse_range(header, size, expected):
    assert parse_range(header, size) == expected


def test_store_reads_only_the_declared_content_length(tmp_path):
    store = SocialMediaStore(tmp_path / "db.sqlite", directory=tmp_path / "media")

    written = store.store(5, io.BytesIO(b"abcdefgh"), expected_bytes=4)

    assert written == 4
    assert store.path_for(5).read_bytes() == b"abcd"


def test_store_rejects_truncated_uploads(tmp_path):
    store = SocialMediaStore(tmp_path / "db.sqlite", directory=tmp_path / "media")

    with pytest.raises(PublisherError):
        store.store(6, io.BytesIO(b"abc"), expected_bytes=10)
    assert not store.exists(6)


def test_carousel_slide_bytes_renders_one_slide_and_reuses_disk_cache(temp_db, monkeypatch, tmp_path):
    from guest_database_manager.content_amplification import ContentAmplification
    from guest_database_manager import content_amplification as module

    monkeypatch.setenv("MIRROR_TALK_SOCIAL_MEDIA_DIR", str(tmp_path / "media"))
    episode_id, _ = temp_db.upsert_episode({
        "guest_name": "Fast Slide Guest",
        "episode_title": "Fast slide rendering",
        "release_status": "released",
        "production_status": "released",
    })
    amplifier = ContentAmplification(temp_db.db_path)
    calls = []

    def fake_render(copy, platform, index):
        calls.append((platform, int(index)))
        from io import BytesIO
        from PIL import Image
        output = BytesIO()
        Image.new("RGB", (40, 50), (10, 20, 30)).save(output, format="PNG")
        return {"index": int(index), "total": 3, "kind": "point", "label": "", "alt_text": "", "png": output.getvalue()}

    monkeypatch.setattr(module, "render_carousel_slide_png", fake_render)
    first = amplifier.carousel_slide_bytes(episode_id, "instagram", 1, jpeg=True)
    second = amplifier.carousel_slide_bytes(episode_id, "instagram", 1, jpeg=True)

    assert first[:2] == b"\xff\xd8"
    assert second == first
    assert calls == [("instagram", 1)]


def test_post_scoped_media_round_trips(tmp_path):
    store = SocialMediaStore(tmp_path / "db.sqlite", directory=tmp_path / "media")

    written = store.store_post(21, io.BytesIO(b"trimmed"), expected_bytes=7)

    assert written == 7
    assert store.post_exists(21)
    path = store.signed_post_path(21, ttl_seconds=300)
    _, kind, post, expires, token, filename = path.strip("/").split("/")
    assert kind == "post"
    assert store.verify_post(post, expires, token, filename)
    assert not store.verify_post(post, expires, token + "x", filename)

    store.delete_post(21)
    assert not store.post_exists(21)
