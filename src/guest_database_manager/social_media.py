"""Transient media hosting for first-party social publishing.

The platforms fetch clips from a signed, expiring URL instead of requiring paid
object storage. Files live on the application volume only while a post is due
and are removed afterwards.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import time
from pathlib import Path
from typing import BinaryIO, Optional

from guest_database_manager.first_party_publisher import (
    ANALYTICS_TOKEN_KEY_ENV,
    SOCIAL_TOKEN_KEY_ENV,
    PublisherError,
)

MEDIA_DIR_ENV = "MIRROR_TALK_SOCIAL_MEDIA_DIR"
DEFAULT_TTL_SECONDS = 6 * 60 * 60
MAX_CLIP_BYTES = 200 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024


def _secret() -> str:
    for name in (SOCIAL_TOKEN_KEY_ENV, ANALYTICS_TOKEN_KEY_ENV, "MIRROR_TALK_DASHBOARD_SESSION_SECRET"):
        value = str(os.environ.get(name, "")).strip()
        if len(value) >= 16:
            return value
    raise PublisherError("A media signing key is not configured.")


class SocialMediaStore:
    """Store a clip temporarily and hand platforms a signed download URL."""

    def __init__(self, db_path: str | Path, *, directory: str | Path | None = None):
        base = Path(directory or os.environ.get(MEDIA_DIR_ENV, "") or Path(db_path).parent / "social_media")
        self.root = Path(base)

    def _clip_id(self, clip_id: int) -> str:
        value = str(int(clip_id))
        if not value.isdigit():
            raise PublisherError("Invalid clip id.")
        return value

    def path_for(self, clip_id: int) -> Path:
        return self.root / f"{self._clip_id(clip_id)}.mp4"

    def exists(self, clip_id: int) -> bool:
        path = self.path_for(clip_id)
        return path.is_file() and path.stat().st_size > 0

    def store(self, clip_id: int, stream: BinaryIO, *, expected_bytes: int = 0) -> int:
        """Stream an upload to disk, replacing any previous copy for the clip."""
        if expected_bytes > MAX_CLIP_BYTES:
            raise PublisherError("That clip is larger than the 200 MB staging limit.")
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.path_for(clip_id)
        temporary = target.with_suffix(".part")
        written = 0
        remaining = expected_bytes if expected_bytes > 0 else MAX_CLIP_BYTES
        try:
            with temporary.open("wb") as handle:
                while remaining > 0:
                    chunk = stream.read(min(CHUNK_BYTES, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    written += len(chunk)
                    handle.write(chunk)
            if written == 0:
                raise PublisherError("The uploaded clip was empty.")
            if expected_bytes > 0 and written != expected_bytes:
                raise PublisherError("The upload ended before the whole clip arrived.")
            temporary.replace(target)
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)
        return written

    def delete(self, clip_id: int) -> None:
        self.path_for(clip_id).unlink(missing_ok=True)

    # ------------------------------------------------------------ per-post media
    def post_path_for(self, post_id: int) -> Path:
        return self.root / f"post_{int(post_id)}.mp4"

    def post_exists(self, post_id: int) -> bool:
        path = self.post_path_for(post_id)
        return path.is_file() and path.stat().st_size > 0

    def store_post(self, post_id: int, stream: BinaryIO, *, expected_bytes: int = 0) -> int:
        """Store a trimmed cut that belongs to one scheduled post."""
        if expected_bytes > MAX_CLIP_BYTES:
            raise PublisherError("That clip is larger than the 200 MB staging limit.")
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.post_path_for(post_id)
        temporary = target.with_suffix(".part")
        written = 0
        remaining = expected_bytes if expected_bytes > 0 else MAX_CLIP_BYTES
        try:
            with temporary.open("wb") as handle:
                while remaining > 0:
                    chunk = stream.read(min(CHUNK_BYTES, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    written += len(chunk)
                    handle.write(chunk)
            if written == 0:
                raise PublisherError("The uploaded clip was empty.")
            if expected_bytes > 0 and written != expected_bytes:
                raise PublisherError("The upload ended before the whole clip arrived.")
            temporary.replace(target)
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)
        return written

    def delete_post(self, post_id: int) -> None:
        self.post_path_for(post_id).unlink(missing_ok=True)

    def signed_post_path(self, post_id: int, *, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> str:
        post = str(int(post_id))
        filename = f"mirror-talk-post-{post}.mp4"
        expires = int(time.time()) + max(60, int(ttl_seconds))
        token = hmac.new(
            _secret().encode(), f"post:{post}:{expires}:{filename}".encode(), hashlib.sha256
        ).hexdigest()[:40]
        return f"/media/post/{post}/{expires}/{token}/{filename}"

    def verify_post(self, post_id: str, expires: str, token: str, filename: str) -> bool:
        try:
            expires_at = int(expires)
        except (TypeError, ValueError):
            return False
        if expires_at < int(time.time()):
            return False
        expected = hmac.new(
            _secret().encode(), f"post:{post_id}:{expires_at}:{filename}".encode(), hashlib.sha256
        ).hexdigest()[:40]
        return hmac.compare_digest(expected, str(token))

    def signed_path(self, clip_id: int, *, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> str:
        """Return a URL path other services can fetch without credentials."""
        clip = self._clip_id(clip_id)
        filename = f"mirror-talk-{clip}.mp4"
        expires = int(time.time()) + max(60, int(ttl_seconds))
        token = hmac.new(
            _secret().encode(), f"{clip}:{expires}:{filename}".encode(), hashlib.sha256
        ).hexdigest()[:40]
        return f"/media/{clip}/{expires}/{token}/{filename}"

    def verify(self, clip_id: str, expires: str, token: str, filename: str) -> bool:
        try:
            expires_at = int(expires)
        except (TypeError, ValueError):
            return False
        if expires_at < int(time.time()):
            return False
        if str(clip_id) != str(int(clip_id)):
            return False
        expected = hmac.new(
            _secret().encode(), f"{clip_id}:{expires_at}:{filename}".encode(), hashlib.sha256
        ).hexdigest()[:40]
        return hmac.compare_digest(expected, str(token))

    # ------------------------------------------------------- signed carousel art
    @staticmethod
    def _carousel_platform(platform: str) -> str:
        key = "".join(ch for ch in str(platform or "instagram").lower() if ch.isalnum())
        return key or "instagram"

    def signed_carousel_path(
        self,
        episode_id: int,
        platform: str,
        index: int,
        *,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        jpeg: bool = False,
    ) -> str:
        """Signed public URL for one generated carousel slide (no stored file)."""
        episode = str(int(episode_id))
        slide = str(int(index))
        platform_key = self._carousel_platform(platform)
        extension = "jpg" if jpeg else "png"
        filename = f"mirror-talk-{platform_key}-{episode}-{int(index) + 1}.{extension}"
        expires = int(time.time()) + max(60, int(ttl_seconds))
        token = hmac.new(
            _secret().encode(),
            f"carousel:{episode}:{platform_key}:{slide}:{expires}:{filename}".encode(),
            hashlib.sha256,
        ).hexdigest()[:40]
        return f"/media/carousel/{episode}/{platform_key}/{slide}/{expires}/{token}/{filename}"

    def verify_carousel(
        self, episode_id: str, platform: str, index: str, expires: str, token: str, filename: str
    ) -> bool:
        try:
            expires_at = int(expires)
            slide = str(int(index))
            episode = str(int(episode_id))
        except (TypeError, ValueError):
            return False
        if expires_at < int(time.time()):
            return False
        platform_key = self._carousel_platform(platform)
        expected = hmac.new(
            _secret().encode(),
            f"carousel:{episode}:{platform_key}:{slide}:{expires_at}:{filename}".encode(),
            hashlib.sha256,
        ).hexdigest()[:40]
        return hmac.compare_digest(expected, str(token))

    def cleanup(self, *, older_than_hours: int = 48) -> int:
        """Remove staged clips that were never published."""
        if not self.root.is_dir():
            return 0
        cutoff = time.time() - older_than_hours * 3600
        removed = 0
        for path in self.root.glob("*.mp4"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        return removed

    def staged_clip_ids(self) -> list[int]:
        if not self.root.is_dir():
            return []
        result = []
        for path in self.root.glob("*.mp4"):
            if path.stem.isdigit():
                result.append(int(path.stem))
        return sorted(result)


def parse_range(header: str, size: int) -> Optional[tuple[int, int]]:
    """Parse a single HTTP byte range; returns inclusive (start, end)."""
    value = str(header or "").strip()
    if not value.startswith("bytes=") or "," in value:
        return None
    spec = value[6:].strip()
    if "-" not in spec:
        return None
    start_text, _, end_text = spec.partition("-")
    try:
        if start_text:
            start = int(start_text)
            end = int(end_text) if end_text else size - 1
        else:
            length = int(end_text)
            if length <= 0:
                return None
            start = max(0, size - length)
            end = size - 1
    except ValueError:
        return None
    if start < 0 or start >= size:
        return None
    return start, min(end, size - 1)


def copy_bytes(path: Path, destination: BinaryIO) -> None:
    with path.open("rb") as source:
        shutil.copyfileobj(source, destination, CHUNK_BYTES)
