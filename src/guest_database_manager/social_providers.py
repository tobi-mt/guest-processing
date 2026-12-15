"""OAuth provider apps and direct platform publishers.

App credentials are stored encrypted per platform so each integration can be
connected from the Social Studio without editing environment variables.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode

import requests
from cryptography.fernet import Fernet

from guest_database_manager.db_connection import connect_database
from guest_database_manager.first_party_publisher import (
    ANALYTICS_TOKEN_KEY_ENV,
    SOCIAL_TOKEN_KEY_ENV,
    PublisherError,
    _text,
)

GOOGLE_CLIENT_ID_ENV = "MIRROR_TALK_GOOGLE_CLIENT_ID"
GOOGLE_CLIENT_SECRET_ENV = "MIRROR_TALK_GOOGLE_CLIENT_SECRET"
YOUTUBE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload "
    "https://www.googleapis.com/auth/youtube.readonly"
)
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
META_GRAPH = "https://graph.facebook.com/v26.0"
META_DIALOG = "https://www.facebook.com/v26.0/dialog/oauth"
META_SCOPES = (
    "pages_show_list,pages_read_engagement,pages_manage_posts,"
    "instagram_basic,instagram_content_publish,business_management"
)
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
STATE_TTL_SECONDS = 900


def _signing_key() -> str:
    for name in (SOCIAL_TOKEN_KEY_ENV, ANALYTICS_TOKEN_KEY_ENV, "MIRROR_TALK_DASHBOARD_SESSION_SECRET"):
        value = str(os.environ.get(name, "")).strip()
        if len(value) >= 16:
            return value
    raise PublisherError("An OAuth signing key is not configured.")


def _cipher() -> Fernet:
    secret = _signing_key()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def signed_state(platform: str) -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps({"p": platform, "e": int(time.time()) + STATE_TTL_SECONDS}).encode()
    ).decode().rstrip("=")
    signature = hmac.new(_signing_key().encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{signature}"


def verify_state(state: str, platform: str) -> bool:
    try:
        payload, signature = state.rsplit(".", 1)
    except ValueError:
        return False
    expected = hmac.new(_signing_key().encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, signature):
        return False
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError):
        return False
    return data.get("p") == platform and int(data.get("e") or 0) >= int(time.time())


class ProviderAppStore:
    """Per-platform OAuth app credentials, encrypted at rest."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def save(self, platform: str, *, client_id: str, client_secret: str, scopes: str = "") -> Dict[str, Any]:
        platform = _text(platform).lower()
        if not platform or not client_id or not client_secret:
            raise PublisherError("A client id and client secret are required.")
        ciphertext = _cipher().encrypt(
            json.dumps({"client_id": client_id, "client_secret": client_secret}).encode()
        ).decode()
        with connect_database(self.db_path) as conn:
            conn.execute(
                """INSERT INTO social_provider_apps (platform, client_id, secret_ciphertext, scopes, updated_at)
                   VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(platform) DO UPDATE SET
                     client_id=excluded.client_id,
                     secret_ciphertext=excluded.secret_ciphertext,
                     scopes=excluded.scopes,
                     updated_at=CURRENT_TIMESTAMP""",
                (platform, client_id[:300], ciphertext, _text(scopes)[:500]),
            )
            conn.commit()
        return {"platform": platform, "client_id": client_id}

    def get(self, platform: str) -> Optional[Dict[str, str]]:
        platform = _text(platform).lower()
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                "SELECT client_id, secret_ciphertext FROM social_provider_apps WHERE platform=?",
                (platform,),
            ).fetchone()
        if row:
            try:
                data = json.loads(_cipher().decrypt(str(row[1]).encode()).decode())
            except Exception as exc:  # noqa: BLE001 - corrupt row means reconnect
                raise PublisherError("Stored app credentials cannot be read.") from exc
            return {"client_id": data.get("client_id", row[0]), "client_secret": data.get("client_secret", "")}
        if platform == "youtube":
            client_id = _text(os.environ.get(GOOGLE_CLIENT_ID_ENV))
            client_secret = _text(os.environ.get(GOOGLE_CLIENT_SECRET_ENV))
            if client_id and client_secret:
                return {"client_id": client_id, "client_secret": client_secret}
        return None

    def configured(self, platform: str) -> bool:
        try:
            return bool(self.get(platform))
        except PublisherError:
            return False


class GoogleOAuth:
    """Google authorization code flow for the YouTube upload scope."""

    def __init__(self, app: Dict[str, str]):
        self.client_id = app["client_id"]
        self.client_secret = app["client_secret"]

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode({
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": YOUTUBE_SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        })
        return f"{GOOGLE_AUTH_URL}?{query}"

    def exchange(self, code: str, redirect_uri: str) -> Dict[str, Any]:
        try:
            response = requests.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Google could not be reached.") from exc
        if not response.ok:
            raise PublisherError(f"Google rejected the authorization (HTTP {response.status_code}).")
        return response.json()

    def refresh(self, refresh_token: str) -> str:
        try:
            response = requests.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Google could not be reached.") from exc
        if not response.ok:
            raise PublisherError("The YouTube connection needs to be reauthorized.")
        return str((response.json() or {}).get("access_token") or "")


class YouTubePublisher:
    """Upload a clip to the connected YouTube channel."""

    platform = "youtube"

    def __init__(self, credentials: Dict[str, Any], *, app: Dict[str, str]):
        self.refresh_token = _text(credentials.get("refresh_token"))
        self.oauth = GoogleOAuth(app)
        if not self.refresh_token:
            raise PublisherError("Reconnect YouTube to refresh the upload permission.")

    def channel(self) -> Dict[str, Any]:
        token = self.oauth.refresh(self.refresh_token)
        response = requests.get(
            YOUTUBE_CHANNELS_URL,
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        if not response.ok:
            raise PublisherError("YouTube channel details could not be read.")
        items = (response.json() or {}).get("items") or []
        if not items:
            raise PublisherError("This Google account has no YouTube channel.")
        return {"id": items[0].get("id"), "title": (items[0].get("snippet") or {}).get("title")}

    def metrics(self, video_id: str) -> Dict[str, Any]:
        """Read public statistics for an uploaded video."""
        target = _text(video_id)
        if not target:
            raise PublisherError("A video id is required.")
        token = self.oauth.refresh(self.refresh_token)
        try:
            response = requests.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "statistics", "id": target},
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("YouTube metrics could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"YouTube metrics failed (HTTP {response.status_code}).")
        items = (response.json() or {}).get("items") or []
        if not items:
            raise PublisherError("YouTube did not return that video.")
        stats = items[0].get("statistics") or {}
        def number(key: str) -> int:
            try:
                return int(stats.get(key) or 0)
            except (TypeError, ValueError):
                return 0
        return {"views": number("viewCount"), "likes": number("likeCount"), "comments": number("commentCount")}

    def upload(
        self,
        *,
        video: bytes,
        title: str,
        description: str,
        tags: Optional[list[str]] = None,
        privacy: str = "public",
    ) -> Dict[str, Any]:
        if not video:
            raise PublisherError("The clip file is empty.")
        token = self.oauth.refresh(self.refresh_token)
        metadata = {
            "snippet": {
                "title": (title or "Mirror Talk")[:100],
                "description": (description or "")[:4900],
                "categoryId": "22",
                "tags": (tags or ["Mirror Talk", "Soulful Conversations"])[:15],
            },
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
        }
        try:
            start = requests.post(
                YOUTUBE_UPLOAD_URL,
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Type": "video/mp4",
                    "X-Upload-Content-Length": str(len(video)),
                },
                data=json.dumps(metadata),
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("YouTube could not start the upload.") from exc
        if not start.ok:
            raise PublisherError(f"YouTube rejected the upload request (HTTP {start.status_code}).")
        location = start.headers.get("Location")
        if not location:
            raise PublisherError("YouTube did not return an upload session.")
        try:
            uploaded = requests.put(
                location,
                headers={"Content-Type": "video/mp4", "Content-Length": str(len(video))},
                data=video,
                timeout=600,
            )
        except requests.RequestException as exc:
            raise PublisherError("YouTube could not receive the clip.") from exc
        if not uploaded.ok:
            raise PublisherError(f"YouTube rejected the clip (HTTP {uploaded.status_code}).")
        video_id = str((uploaded.json() or {}).get("id") or "")
        if not video_id:
            raise PublisherError("YouTube did not return a video id.")
        return {
            "provider": "youtube",
            "provider_post_id": video_id,
            "provider_permalink": f"https://www.youtube.com/shorts/{video_id}",
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
        }


class MetaOAuth:
    """Facebook Login flow that yields page and Instagram publishing tokens."""

    def __init__(self, app: Dict[str, str]):
        self.client_id = app["client_id"]
        self.client_secret = app["client_secret"]

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode({
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": META_SCOPES,
            "response_type": "code",
        })
        return f"{META_DIALOG}?{query}"

    def long_lived_token(self, code: str, redirect_uri: str) -> str:
        try:
            short = requests.get(
                f"{META_GRAPH}/oauth/access_token",
                params={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "redirect_uri": redirect_uri,
                    "code": code,
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Facebook could not be reached.") from exc
        if not short.ok:
            raise PublisherError(f"Facebook rejected the authorization (HTTP {short.status_code}).")
        short_token = str((short.json() or {}).get("access_token") or "")
        if not short_token:
            raise PublisherError("Facebook did not return an access token.")
        try:
            long_resp = requests.get(
                f"{META_GRAPH}/oauth/access_token",
                params={
                    "grant_type": "fb_exchange_token",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "fb_exchange_token": short_token,
                },
                timeout=30,
            )
        except requests.RequestException:
            return short_token
        return str((long_resp.json() or {}).get("access_token") or short_token) if long_resp.ok else short_token

    def pages(self, user_token: str) -> list[Dict[str, Any]]:
        try:
            response = requests.get(
                f"{META_GRAPH}/me/accounts",
                params={
                    "access_token": user_token,
                    "fields": "id,name,access_token,instagram_business_account{id,username}",
                    "limit": "50",
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Facebook pages could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"Facebook rejected the page list (HTTP {response.status_code}).")
        return list((response.json() or {}).get("data") or [])


class FacebookPublisher:
    """Publish a clip to a Facebook Page."""

    def __init__(self, credentials: Dict[str, Any]):
        self.page_id = _text(credentials.get("page_id"))
        self.page_token = _text(credentials.get("page_token"))
        if not self.page_id or not self.page_token:
            raise PublisherError("Reconnect Facebook to refresh the page token.")

    def publish_video(self, *, video: bytes, caption: str) -> Dict[str, Any]:
        if not video:
            raise PublisherError("The clip file is empty.")
        try:
            response = requests.post(
                f"{META_GRAPH}/{self.page_id}/videos",
                data={"description": _text(caption)[:5000], "access_token": self.page_token},
                files={"source": ("clip.mp4", video, "video/mp4")},
                timeout=600,
            )
        except requests.RequestException as exc:
            raise PublisherError("Facebook could not receive the clip.") from exc
        if not response.ok:
            raise PublisherError(f"Facebook rejected the clip (HTTP {response.status_code}).")
        post_id = str((response.json() or {}).get("id") or "")
        return {
            "provider": "facebook",
            "provider_post_id": post_id,
            "provider_permalink": f"https://www.facebook.com/{post_id}" if post_id else "",
        }


class InstagramPublisher:
    """Publish a Reel through the Instagram Graph API."""

    def __init__(self, credentials: Dict[str, Any]):
        self.ig_id = _text(credentials.get("ig_user_id"))
        self.page_token = _text(credentials.get("page_token"))
        if not self.ig_id or not self.page_token:
            raise PublisherError("Reconnect Instagram to refresh the page token.")

    def publish_reel(self, *, video_url: str, caption: str) -> Dict[str, Any]:
        if not video_url.startswith("https://"):
            raise PublisherError("Instagram needs a public https link to the clip.")
        try:
            created = requests.post(
                f"{META_GRAPH}/{self.ig_id}/media",
                data={
                    "media_type": "REELS",
                    "video_url": video_url,
                    "caption": _text(caption)[:2200],
                    "share_to_feed": "true",
                    "access_token": self.page_token,
                },
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Instagram could not start the upload.") from exc
        if not created.ok:
            raise PublisherError(f"Instagram rejected the upload (HTTP {created.status_code}).")
        creation_id = str((created.json() or {}).get("id") or "")
        if not creation_id:
            raise PublisherError("Instagram did not return a container id.")
        for _ in range(30):
            time.sleep(6)
            try:
                status = requests.get(
                    f"{META_GRAPH}/{creation_id}",
                    params={"fields": "status_code", "access_token": self.page_token},
                    timeout=30,
                )
            except requests.RequestException:
                continue
            code = str((status.json() or {}).get("status_code") or "")
            if code == "FINISHED":
                break
            if code == "ERROR":
                raise PublisherError("Instagram could not process the clip.")
        else:
            raise PublisherError("Instagram did not finish processing the clip in time.")
        try:
            published = requests.post(
                f"{META_GRAPH}/{self.ig_id}/media_publish",
                data={"creation_id": creation_id, "access_token": self.page_token},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Instagram could not publish the reel.") from exc
        if not published.ok:
            raise PublisherError(f"Instagram rejected the publish (HTTP {published.status_code}).")
        media_id = str((published.json() or {}).get("id") or "")
        return {
            "provider": "instagram",
            "provider_post_id": media_id,
            "provider_permalink": f"https://www.instagram.com/reel/{media_id}/" if media_id else "",
        }
