"""First-party social publisher: encrypted accounts and direct platform adapters.

Phase A starts with Bluesky and WordPress. Video publishing for every platform
uses the same interface; media storage is added before enabling clip video.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timezone
from html import escape as html_escape
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from cryptography.fernet import Fernet, InvalidToken

from guest_database_manager.db_connection import connect_database
from guest_database_manager.social_text import clean_post_text, plain_line

SOCIAL_TOKEN_KEY_ENV = "MIRROR_TALK_SOCIAL_TOKEN_KEY"
ANALYTICS_TOKEN_KEY_ENV = "MIRROR_TALK_ANALYTICS_TOKEN_ENCRYPTION_KEY"
BLUESKY_BASE = "https://bsky.social/xrpc"
SUPPORTED_PLATFORMS = (
    "bluesky", "wordpress", "youtube", "tumblr", "pinterest", "facebook", "instagram",
    "threads", "linkedin", "mastodon", "reddit", "telegram", "discord", "medium",
    "substack", "flipboard",
)


class PublisherError(RuntimeError):
    """A first-party account or publish request could not be completed."""


def _text(value: Any) -> str:
    return str(value or "").strip()


class SocialAccountStore:
    """Encrypted per-account credentials, with no one-account-per-platform limit."""

    def __init__(self, db_path: str | Path, *, encryption_key: str = ""):
        self.db_path = str(db_path)
        self._encryption_key = (
            encryption_key
            or _text(__import__("os").environ.get(SOCIAL_TOKEN_KEY_ENV))
            or _text(__import__("os").environ.get(ANALYTICS_TOKEN_KEY_ENV))
        )

    def _cipher(self) -> Fernet:
        secret = self._encryption_key.strip()
        if len(secret) < 16:
            raise PublisherError("A social token encryption key is not configured.")
        # The shared secret is arbitrary text, so derive a valid Fernet key from it.
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
        return Fernet(key)

    def save(
        self,
        *,
        platform: str,
        account_label: str,
        username: str,
        credentials: Dict[str, Any],
        scopes: str = "",
    ) -> Dict[str, Any]:
        platform = _text(platform).lower()
        if platform not in SUPPORTED_PLATFORMS:
            raise PublisherError("Unsupported first-party platform.")
        account_label = _text(account_label)
        if not account_label:
            raise PublisherError("An account label is required.")
        ciphertext = self._cipher().encrypt(
            __import__("json").dumps(credentials, separators=(",", ":")).encode()
        ).decode()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            conn.execute(
                """INSERT INTO social_accounts
                   (platform, account_label, username, credentials_ciphertext, scopes,
                    status, last_error, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'connected', '', CURRENT_TIMESTAMP)
                   ON CONFLICT(platform, account_label) DO UPDATE SET
                     username=excluded.username,
                     credentials_ciphertext=excluded.credentials_ciphertext,
                     scopes=excluded.scopes,
                     status='connected',
                     last_error='',
                     updated_at=CURRENT_TIMESTAMP""",
                (
                    platform,
                    account_label[:120],
                    _text(username)[:200],
                    ciphertext,
                    _text(scopes)[:300],
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM social_accounts WHERE platform=? AND account_label=?",
                (platform, account_label[:120]),
            ).fetchone()
        return self._public(dict(row))

    def list(self) -> list[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                "SELECT * FROM social_accounts ORDER BY platform, account_label"
            ).fetchall()
        return [self._public(dict(row)) for row in rows]

    def get(self, account_id: int) -> Optional[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            row = conn.execute("SELECT * FROM social_accounts WHERE id=?", (int(account_id),)).fetchone()
        return dict(row) if row else None

    def credentials(self, account_id: int) -> Dict[str, Any]:
        row = self.get(account_id)
        if not row:
            raise PublisherError("Account not found.")
        try:
            payload = self._cipher().decrypt(str(row["credentials_ciphertext"]).encode()).decode()
        except (InvalidToken, ValueError) as exc:
            raise PublisherError("Stored credentials cannot be decrypted; reconnect the account.") from exc
        import json

        data = json.loads(payload)
        if not isinstance(data, dict):
            raise PublisherError("Stored credentials are invalid; reconnect the account.")
        return data

    def update_credentials(self, account_id: int, credentials: Dict[str, Any]) -> None:
        """Persist refreshed OAuth tokens without changing the account label."""
        if not isinstance(credentials, dict):
            raise PublisherError("Stored credentials are invalid; reconnect the account.")
        ciphertext = self._cipher().encrypt(
            __import__("json").dumps(credentials, separators=(",", ":")).encode()
        ).decode()
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_accounts
                   SET credentials_ciphertext=?, status='connected', last_error='',
                       updated_at=CURRENT_TIMESTAMP
                   WHERE id=?""",
                (ciphertext, int(account_id)),
            )
            conn.commit()

    def delete(self, account_id: int) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute("DELETE FROM social_accounts WHERE id=?", (int(account_id),))
            conn.commit()

    def mark_error(self, account_id: int, *, error: str, reauth: bool = False) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute(
                "UPDATE social_accounts SET status=?, last_error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                ("needs_reauth" if reauth else "error", _text(error)[:500], int(account_id)),
            )
            conn.commit()

    @staticmethod
    def _public(row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": int(row["id"]),
            "platform": row["platform"],
            "account_label": row["account_label"],
            "username": row["username"],
            "scopes": row["scopes"],
            "status": row["status"],
            "last_error": row["last_error"],
            "updated_at": row["updated_at"],
        }


class BlueskyPublisher:
    """Bluesky text/link publisher using an app password."""

    platform = "bluesky"

    def __init__(self, credentials: Dict[str, Any]):
        self.identifier = _text(credentials.get("identifier"))
        self.app_password = _text(credentials.get("app_password"))
        if not self.identifier or not self.app_password:
            raise PublisherError("Bluesky requires an identifier and an app password.")

    def _session(self) -> Dict[str, Any]:
        try:
            response = requests.post(
                f"{BLUESKY_BASE}/com.atproto.server.createSession",
                json={"identifier": self.identifier, "password": self.app_password},
                timeout=20,
            )
        except requests.RequestException as exc:
            raise PublisherError("Bluesky could not be reached.") from exc
        if not response.ok:
            raise PublisherError(f"Bluesky sign-in failed (HTTP {response.status_code}).")
        return response.json()

    def verify(self) -> Dict[str, Any]:
        session = self._session()
        return {"username": _text(session.get("handle")), "did": _text(session.get("did"))}

    def publish(self, *, text: str, title: str = "", link_url: str = "") -> Dict[str, Any]:
        body = plain_line(text)
        if not body:
            raise PublisherError("A caption is required.")
        session = self._session()
        token = _text(session.get("accessJwt"))
        did = _text(session.get("did"))
        record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": body[:300],
            "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        if link_url:
            record["embed"] = {
                "$type": "app.bsky.embed.external",
                "external": {
                    "uri": link_url,
                    "title": (title or "Mirror Talk")[:120],
                    "description": body[:300],
                },
            }
        try:
            response = requests.post(
                f"{BLUESKY_BASE}/com.atproto.repo.createRecord",
                headers={"Authorization": f"Bearer {token}"},
                json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
                timeout=20,
            )
        except requests.RequestException as exc:
            raise PublisherError("Bluesky could not publish the post.") from exc
        if not response.ok:
            raise PublisherError(f"Bluesky rejected the post (HTTP {response.status_code}).")
        payload = response.json()
        uri = _text(payload.get("uri"))
        rkey = uri.rsplit("/", 1)[-1] if uri else ""
        return {
            "provider": "bluesky",
            "provider_post_id": uri,
            "provider_permalink": f"https://bsky.app/profile/{self.identifier}/post/{rkey}" if rkey else "",
        }


    def publish_video(self, *, text: str, video: bytes, alt: str = "") -> Dict[str, Any]:
        """Publish a short clip with the Bluesky video embed."""
        body = plain_line(text)
        if not body:
            raise PublisherError("A caption is required.")
        if not video:
            raise PublisherError("The clip file is empty.")
        if len(video) > 100 * 1024 * 1024:
            raise PublisherError("Bluesky accepts videos up to 100 MB.")
        session = self._session()
        token = _text(session.get("accessJwt"))
        did = _text(session.get("did"))
        try:
            upload = requests.post(
                f"{BLUESKY_BASE}/com.atproto.repo.uploadBlob",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"},
                data=video,
                timeout=180,
            )
        except requests.RequestException as exc:
            raise PublisherError("Bluesky could not accept the video.") from exc
        if not upload.ok:
            raise PublisherError(f"Bluesky rejected the video (HTTP {upload.status_code}).")
        blob = (upload.json() or {}).get("blob")
        if not blob:
            raise PublisherError("Bluesky did not return a video reference.")
        record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": body[:300],
            "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "embed": {"$type": "app.bsky.embed.video", "video": blob},
        }
        if alt:
            record["embed"]["alt"] = alt[:1000]
        try:
            response = requests.post(
                f"{BLUESKY_BASE}/com.atproto.repo.createRecord",
                headers={"Authorization": f"Bearer {token}"},
                json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Bluesky could not publish the clip.") from exc
        if not response.ok:
            raise PublisherError(f"Bluesky rejected the clip (HTTP {response.status_code}).")
        payload = response.json()
        uri = _text(payload.get("uri"))
        rkey = uri.rsplit("/", 1)[-1] if uri else ""
        return {
            "provider": "bluesky",
            "provider_post_id": uri,
            "provider_permalink": f"https://bsky.app/profile/{self.identifier}/post/{rkey}" if rkey else "",
        }


    def publish_images(
        self,
        *,
        text: str,
        images: list[bytes],
        alt_texts: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        """Publish a free, direct Bluesky post with up to four images (no Bundle needed)."""
        body = plain_line(text)
        if not body:
            raise PublisherError("A caption is required.")
        media = [bytes(item) for item in (images or []) if item][:4]
        if not media:
            raise PublisherError("Bluesky image publishing requires at least one image.")
        session = self._session()
        token = _text(session.get("accessJwt"))
        did = _text(session.get("did"))
        embedded: list[Dict[str, Any]] = []
        for index, payload in enumerate(media):
            content = payload
            content_type = "image/png"
            if len(content) > 950_000:
                try:
                    from PIL import Image

                    image = Image.open(BytesIO(content)).convert("RGB")
                    output = BytesIO()
                    image.save(output, format="JPEG", quality=90, optimize=True)
                    content = output.getvalue()
                    content_type = "image/jpeg"
                except Exception as exc:
                    raise PublisherError("A Bluesky image could not be prepared.") from exc
            try:
                upload = requests.post(
                    f"{BLUESKY_BASE}/com.atproto.repo.uploadBlob",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": content_type},
                    data=content,
                    timeout=120,
                )
            except requests.RequestException as exc:
                raise PublisherError("Bluesky could not accept the image.") from exc
            if not upload.ok:
                raise PublisherError(f"Bluesky rejected image {index + 1} (HTTP {upload.status_code}).")
            try:
                blob = (upload.json() or {}).get("blob")
            except ValueError:
                blob = None
            if not blob:
                raise PublisherError("Bluesky did not return an image reference.")
            alt = plain_line(alt_texts[index] if alt_texts and index < len(alt_texts) else "")[:1000]
            embedded.append({"alt": alt, "image": blob})
        record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": body[:300],
            "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "embed": {"$type": "app.bsky.embed.images", "images": embedded},
        }
        try:
            response = requests.post(
                f"{BLUESKY_BASE}/com.atproto.repo.createRecord",
                headers={"Authorization": f"Bearer {token}"},
                json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Bluesky could not publish the image post.") from exc
        if not response.ok:
            raise PublisherError(f"Bluesky rejected the post (HTTP {response.status_code}).")
        payload = response.json()
        uri = _text(payload.get("uri"))
        rkey = uri.rsplit("/", 1)[-1] if uri else ""
        return {
            "provider": "bluesky",
            "provider_post_id": uri,
            "provider_permalink": f"https://bsky.app/profile/{self.identifier}/post/{rkey}" if rkey else "",
        }

    def metrics(self, uri: str) -> Dict[str, Any]:
        """Read public engagement counts for a post."""
        target = _text(uri)
        if not target:
            raise PublisherError("A post reference is required.")
        try:
            response = requests.get(
                "https://public.api.bsky.app/xrpc/app.bsky.feed.getPosts",
                params={"uris": target},
                timeout=20,
            )
        except requests.RequestException as exc:
            raise PublisherError("Bluesky metrics could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"Bluesky metrics failed (HTTP {response.status_code}).")
        posts = (response.json() or {}).get("posts") or []
        if not posts:
            raise PublisherError("Bluesky did not return that post.")
        post = posts[0]
        return {
            "likes": int(post.get("likeCount") or 0),
            "reposts": int(post.get("repostCount") or 0),
            "replies": int(post.get("replyCount") or 0),
            "quotes": int(post.get("quoteCount") or 0),
            "views": int(post.get("viewCount") or 0),
        }


class WordPressPublisher:
    """WordPress REST publisher using an application password."""

    platform = "wordpress"

    def __init__(self, credentials: Dict[str, Any]):
        self.base_url = _text(credentials.get("base_url")).rstrip("/")
        self.username = _text(credentials.get("username"))
        # WordPress displays application passwords in spaced groups; both forms authenticate.
        self.app_password = _text(credentials.get("app_password")).replace(" ", "")
        if not self.base_url or not self.username or not self.app_password:
            raise PublisherError("WordPress requires a site URL, username, and application password.")

    def verify(self) -> Dict[str, Any]:
        try:
            response = requests.get(
                f"{self.base_url}/wp-json/wp/v2/users/me",
                auth=(self.username, self.app_password),
                timeout=20,
            )
        except requests.RequestException as exc:
            raise PublisherError("WordPress could not be reached.") from exc
        if not response.ok:
            raise PublisherError(f"WordPress rejected the credentials (HTTP {response.status_code}).")
        payload = response.json()
        return {"username": _text(payload.get("slug") or payload.get("name")), "id": payload.get("id")}

    def _upload_media(self, image: bytes, *, filename: str) -> Dict[str, Any]:
        filename = plain_line(filename).replace(" ", "-")[:120] or "mirror-talk.png"
        try:
            response = requests.post(
                f"{self.base_url}/wp-json/wp/v2/media",
                auth=(self.username, self.app_password),
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    "Content-Type": "image/png",
                },
                data=bytes(image),
                timeout=90,
            )
        except requests.RequestException as exc:
            raise PublisherError("WordPress could not receive the image upload.") from exc
        if not response.ok:
            raise PublisherError(f"WordPress rejected an image upload (HTTP {response.status_code}).")
        payload = response.json() or {}
        media_id = str(payload.get("id") or "")
        source_url = _text(payload.get("source_url"))
        if not media_id or not source_url:
            raise PublisherError("WordPress did not return an uploaded media id.")
        return {"id": media_id, "source_url": source_url}

    def publish_gallery(
        self,
        *,
        title: str,
        body: str,
        images: list[bytes],
        alt_texts: Optional[list[str]] = None,
        link_url: str = "",
        status: str = "publish",
    ) -> Dict[str, Any]:
        """Publish an editorial WordPress post with an uploaded artwork gallery."""
        media = [bytes(item) for item in (images or []) if item]
        if not media:
            raise PublisherError("A WordPress gallery post needs at least one image.")
        if status not in {"publish", "draft"}:
            raise PublisherError("WordPress gallery status must be publish or draft.")
        clean_title = plain_line(title) or "Mirror Talk"
        clean_body = clean_post_text(body)
        uploaded = [
            self._upload_media(
                content,
                filename=f"mirror-talk-{index + 1}.png",
            )
            for index, content in enumerate(media[:20])
        ]
        paragraphs = [
            paragraph.strip() for paragraph in clean_body.split("\n\n") if paragraph.strip()
        ]
        body_html = "".join(
            f'<p>{html_escape(paragraph).replace(chr(10), "<br />")}</p>'
            for paragraph in paragraphs
        )
        figures = []
        for index, media_item in enumerate(uploaded):
            alt = plain_line(
                alt_texts[index] if alt_texts and index < len(alt_texts) else ""
            ) or f"Mirror Talk artwork {index + 1}"
            figures.append(
                '<figure class="wp-block-image" style="margin:0 0 18px;">'
                f'<img src="{html_escape(media_item["source_url"], quote=True)}" '
                f'alt="{html_escape(alt, quote=True)}" '
                'style="width:100%;height:auto;border-radius:16px;" loading="lazy" />'
                "</figure>"
            )
        gallery_html = (
            '<div class="mirror-talk-gallery" '
            'style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:18px;margin:24px 0;">'
            + "".join(figures)
            + "</div>"
        )
        cta_html = ""
        if _text(link_url).startswith(("https://", "http://")):
            cta_html = (
                '<p style="margin:26px 0;"><a href="'
                + html_escape(_text(link_url), quote=True)
                + '" style="display:inline-block;background:#b53b0b;color:#fff;text-decoration:none;'
                'padding:12px 20px;border-radius:999px;font-weight:700;">Listen to the full conversation →</a></p>'
            )
        content_html = body_html + gallery_html + cta_html
        # Jetpack Publicize uses the WordPress excerpt. Never cut mid-word and
        # never begin the excerpt by repeating the post title.
        excerpt_source = plain_line(" ".join(paragraphs))
        if excerpt_source.casefold().startswith(clean_title.casefold()):
            excerpt_source = excerpt_source[len(clean_title):].lstrip(" -–—:|")
        if len(excerpt_source) > 280:
            excerpt_source = excerpt_source[:280].rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "…"
        excerpt = excerpt_source
        try:
            response = requests.post(
                f"{self.base_url}/wp-json/wp/v2/posts",
                auth=(self.username, self.app_password),
                json={
                    "title": clean_title[:200],
                    "content": content_html,
                    "excerpt": excerpt,
                    "status": status,
                    # Disable Jetpack Publicize for this post: Mirror Talk
                    # Publisher already shares the episode to every connected
                    # network, so Jetpack sharing would create duplicates.
                    "meta": {"jetpack_publicize_feature_enabled": False},
                },
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("WordPress could not be reached.") from exc
        if not response.ok:
            raise PublisherError(f"WordPress rejected the gallery post (HTTP {response.status_code}).")
        payload = response.json() or {}
        post_id = str(payload.get("id") or "")
        if not post_id:
            raise PublisherError("WordPress did not return a post id.")
        return {
            "provider": "wordpress",
            "provider_post_id": post_id,
            "provider_permalink": _text(payload.get("link")),
            "media_ids": [item["id"] for item in uploaded],
        }

    def publish(self, *, text: str, title: str = "", link_url: str = "") -> Dict[str, Any]:
        content = clean_post_text(text)
        if not content:
            raise PublisherError("A caption is required.")
        if link_url:
            content += f'\n\n<p><a href="{link_url}">Listen to the episode</a></p>'
        try:
            response = requests.post(
                f"{self.base_url}/wp-json/wp/v2/posts",
                auth=(self.username, self.app_password),
                json={
                    "title": (title or "Mirror Talk")[:200],
                    "content": content,
                    "status": "publish",
                    "meta": {"jetpack_publicize_feature_enabled": False},
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("WordPress could not be reached.") from exc
        if not response.ok:
            raise PublisherError(f"WordPress rejected the post (HTTP {response.status_code}).")
        payload = response.json()
        return {
            "provider": "wordpress",
            "provider_post_id": str(payload.get("id") or ""),
            "provider_permalink": _text(payload.get("link")),
        }
