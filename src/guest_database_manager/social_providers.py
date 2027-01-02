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
import re
import time
from datetime import datetime, timezone
from html import escape as html_escape
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote, urlencode

import requests
from cryptography.fernet import Fernet
from curl_cffi import requests as curl_requests

from guest_database_manager.db_connection import connect_database
from guest_database_manager.first_party_publisher import (
    ANALYTICS_TOKEN_KEY_ENV,
    SOCIAL_TOKEN_KEY_ENV,
    PublisherError,
    _text,
)
from guest_database_manager.social_text import clean_post_text, plain_line

class SubstackReauthenticationRequired(PublisherError):
    """Substack requires a one-time security confirmation code before publishing."""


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
    "pages_show_list,pages_read_engagement,pages_read_user_content,pages_manage_posts,"
    "instagram_basic,instagram_content_publish,instagram_manage_insights,"
    "read_insights,business_management"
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
        env_pairs = {
            "pinterest": (
                ("MIRROR_TALK_PINTEREST_CLIENT_ID", "MIRROR_TALK_PINTEREST_CLIENT_SECRET"),
                ("PINTEREST_CLIENT_ID", "PINTEREST_CLIENT_SECRET"),
            ),
            "tumblr": (
                ("MIRROR_TALK_TUMBLR_CLIENT_ID", "MIRROR_TALK_TUMBLR_CLIENT_SECRET"),
                ("TUMBLR_CONSUMER_KEY", "TUMBLR_CONSUMER_SECRET"),
            ),
            "mastodon": (
                ("MIRROR_TALK_MASTODON_CLIENT_ID", "MIRROR_TALK_MASTODON_CLIENT_SECRET"),
            ),
            "reddit": (
                ("MIRROR_TALK_REDDIT_CLIENT_ID", "MIRROR_TALK_REDDIT_CLIENT_SECRET"),
                ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET"),
            ),
        }.get(platform, ())
        for id_env, secret_env in env_pairs:
            client_id = _text(os.environ.get(id_env))
            client_secret = _text(os.environ.get(secret_env))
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
                "title": plain_line(title or "Mirror Talk")[:100],
                "description": clean_post_text(description)[:4900],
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


def _metric_insights(payload: Any) -> Dict[str, int]:
    """Normalize Graph/Threads insights payloads to integer metric values."""
    if not isinstance(payload, dict):
        return {}
    values: Dict[str, int] = {}
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"))
        if not name:
            continue
        raw = None
        series = item.get("values")
        if isinstance(series, list) and series:
            latest = series[-1]
            raw = latest.get("value") if isinstance(latest, dict) else latest
        elif isinstance(item.get("total_value"), dict):
            raw = item["total_value"].get("value")
        if isinstance(raw, dict):
            raw = raw.get("value")
        try:
            values[name] = max(0, int(float(raw)))
        except (TypeError, ValueError):
            continue
    return values


class FacebookPublisher:
    """Publish a clip to a Facebook Page, or read first-party Page insights."""

    def __init__(self, credentials: Dict[str, Any]):
        self.page_id = _text(credentials.get("page_id"))
        self.page_token = _text(credentials.get("page_token"))
        if not self.page_id or not self.page_token:
            raise PublisherError("Reconnect Facebook to refresh the page token.")

    def account_metrics(self) -> Dict[str, Any]:
        """Return first-party Page audience counters for social analytics snapshots."""
        try:
            response = requests.get(
                f"{META_GRAPH}/{self.page_id}",
                params={"fields": "name,followers_count,fan_count", "access_token": self.page_token},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Facebook Page metrics could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"Facebook rejected Page metrics (HTTP {response.status_code}).")
        payload = response.json() or {}
        followers = payload.get("followers_count")
        if followers is None:
            followers = payload.get("fan_count")
        try:
            follower_count = max(0, int(followers)) if followers is not None else None
        except (TypeError, ValueError):
            follower_count = None
        if follower_count is None:
            raise PublisherError("Facebook did not return Page follower metrics.")
        return {
            "account": _text(payload.get("name")),
            "followers": follower_count,
        }

    def metrics(self, post_id: str) -> Dict[str, Optional[int]]:
        """Return first-party Page post reach, impressions and engagement metrics."""
        target = _text(post_id)
        if not target:
            raise PublisherError("A Facebook post id is required.")
        metrics: Dict[str, Optional[int]] = {}
        core_ok = False
        try:
            response = requests.get(
                f"{META_GRAPH}/{target}",
                params={
                    "fields": "likes.summary(true).limit(0),comments.summary(true).limit(0),shares",
                    "access_token": self.page_token,
                },
                timeout=30,
            )
            if response.ok:
                core_ok = True
                payload = response.json() or {}
                likes = (payload.get("likes") or {}).get("summary") or {}
                comments = (payload.get("comments") or {}).get("summary") or {}
                shares = payload.get("shares") or {}
                if "total_count" in likes:
                    metrics["likes"] = max(0, int(likes.get("total_count") or 0))
                if "total_count" in comments:
                    metrics["comments"] = max(0, int(comments.get("total_count") or 0))
                if "count" in shares:
                    metrics["shares"] = max(0, int(shares.get("count") or 0))
        except (requests.RequestException, TypeError, ValueError):
            core_ok = False
        insight_values: Dict[str, int] = {}
        for metric_list in (
            "post_media_view,post_total_media_view_unique,post_clicks,post_reactions_by_type_total,post_video_views",
            "post_media_view,post_total_media_view_unique,post_video_views",
            "post_media_view,post_total_media_view_unique",
            "post_clicks",
        ):
            try:
                insight = requests.get(
                    f"{META_GRAPH}/{target}/insights",
                    params={"metric": metric_list, "access_token": self.page_token},
                    timeout=30,
                )
            except requests.RequestException:
                continue
            if insight.ok:
                insight_values = _metric_insights(insight.json() or {})
                if insight_values:
                    break
        mapping = {
            "post_media_view": "impressions",
            "post_video_views": "views",
        }
        for source, target_key in mapping.items():
            if source in insight_values:
                metrics[target_key] = insight_values[source]
        if "post_total_media_view_unique" in insight_values:
            metrics["impressions_unique"] = insight_values["post_total_media_view_unique"]
        if not metrics and not core_ok:
            raise PublisherError("Facebook post metrics are not available for this post.")
        if not metrics:
            raise PublisherError("Facebook returned no measured post metrics.")
        return metrics

    def publish_images(
        self,
        *,
        images: list[bytes],
        caption: str,
        alt_texts: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        """Publish a free Facebook Page photo post: one image or a multi-photo album."""
        media = [bytes(item) for item in (images or []) if item][:10]
        if not media:
            raise PublisherError("Facebook image posts require at least one image.")
        body = clean_post_text(caption)[:6000]
        if len(media) == 1:
            try:
                response = requests.post(
                    f"{META_GRAPH}/{self.page_id}/photos",
                    data={"message": body, "published": "true", "access_token": self.page_token},
                    files={"source": ("mirror-talk-01.png", media[0], "image/png")},
                    timeout=120,
                )
            except requests.RequestException as exc:
                raise PublisherError("Facebook could not receive the image.") from exc
            if not response.ok:
                raise PublisherError(f"Facebook rejected the image post (HTTP {response.status_code}).")
            payload = response.json() or {}
            post_id = str(payload.get("post_id") or payload.get("id") or "")
            return {
                "provider": "facebook",
                "provider_post_id": post_id,
                "provider_permalink": f"https://www.facebook.com/{post_id}" if post_id else "",
            }
        photo_ids: list[str] = []
        for index, content in enumerate(media):
            try:
                uploaded = requests.post(
                    f"{META_GRAPH}/{self.page_id}/photos",
                    data={"published": "false", "access_token": self.page_token},
                    files={"source": (f"mirror-talk-{index + 1:02d}.png", content, "image/png")},
                    timeout=120,
                )
            except requests.RequestException as exc:
                raise PublisherError("Facebook could not receive a carousel image.") from exc
            if not uploaded.ok:
                raise PublisherError(
                    f"Facebook rejected carousel image {index + 1} (HTTP {uploaded.status_code})."
                )
            photo_id = str((uploaded.json() or {}).get("id") or "")
            if not photo_id:
                raise PublisherError("Facebook did not return an image id.")
            photo_ids.append(photo_id)
        data: Dict[str, Any] = {"message": body, "access_token": self.page_token}
        for index, photo_id in enumerate(photo_ids):
            data[f"attached_media[{index}]"] = json.dumps({"media_fbid": photo_id})
        try:
            feed = requests.post(
                f"{META_GRAPH}/{self.page_id}/feed",
                data=data,
                timeout=120,
            )
        except requests.RequestException as exc:
            raise PublisherError("Facebook could not publish the carousel.") from exc
        if not feed.ok:
            raise PublisherError(f"Facebook rejected the carousel post (HTTP {feed.status_code}).")
        post_id = str((feed.json() or {}).get("id") or "")
        return {
            "provider": "facebook",
            "provider_post_id": post_id,
            "provider_permalink": f"https://www.facebook.com/{post_id}" if post_id else "",
        }

    def publish_text(self, *, text: str) -> Dict[str, Any]:
        """Publish a text-only conversation starter to the Facebook Page feed."""
        body = clean_post_text(text)[:6000]
        if not body:
            raise PublisherError("A Facebook caption is required.")
        try:
            response = requests.post(
                f"{META_GRAPH}/{self.page_id}/feed",
                data={"message": body, "access_token": self.page_token},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Facebook could not publish the post.") from exc
        if not response.ok:
            detail = _meta_graph_error_detail(response)
            raise PublisherError(
                f"Facebook rejected the text post (HTTP {response.status_code})"
                + (f": {detail}" if detail else "") + "."
            )
        post_id = str((response.json() or {}).get("id") or "")
        if not post_id:
            raise PublisherError("Facebook did not return a post id.")
        return {
            "provider": "facebook",
            "provider_post_id": post_id,
            "provider_permalink": f"https://www.facebook.com/{post_id}",
        }

    def publish_video(self, *, video: bytes, caption: str) -> Dict[str, Any]:
        if not video:
            raise PublisherError("The clip file is empty.")
        try:
            response = requests.post(
                f"{META_GRAPH}/{self.page_id}/videos",
                data={"description": clean_post_text(caption)[:5000], "access_token": self.page_token},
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
    """Publish a Reel or image post through the Instagram Graph API."""

    def __init__(self, credentials: Dict[str, Any]):
        self.ig_id = _text(credentials.get("ig_user_id"))
        self.page_token = _text(credentials.get("page_token"))
        if not self.ig_id or not self.page_token:
            raise PublisherError("Reconnect Instagram to refresh the page token.")

    def account_metrics(self) -> Dict[str, Any]:
        """Return first-party Instagram audience counters for social analytics snapshots."""
        try:
            response = requests.get(
                f"{META_GRAPH}/{self.ig_id}",
                params={
                    "fields": "username,followers_count,follows_count,media_count",
                    "access_token": self.page_token,
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Instagram account metrics could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"Instagram rejected account metrics (HTTP {response.status_code}).")
        payload = response.json() or {}
        if payload.get("followers_count") is None:
            raise PublisherError("Instagram did not return follower metrics.")
        return {
            "account": _text(payload.get("username")),
            "followers": max(0, int(payload.get("followers_count") or 0)),
            "following": (
                max(0, int(payload.get("follows_count")))
                if payload.get("follows_count") is not None else None
            ),
            "posts": (
                max(0, int(payload.get("media_count")))
                if payload.get("media_count") is not None else None
            ),
        }

    def metrics(self, media_id: str) -> Dict[str, Optional[int]]:
        """Return first-party reach, views and engagement for one Instagram media item."""
        target = _text(media_id)
        if not target:
            raise PublisherError("An Instagram media id is required.")
        metrics: Dict[str, Optional[int]] = {}
        core_ok = False
        payload: Dict[str, Any] = {}
        try:
            response = requests.get(
                f"{META_GRAPH}/{target}",
                params={"fields": "like_count,comments_count,media_type,permalink", "access_token": self.page_token},
                timeout=30,
            )
            if response.ok:
                core_ok = True
                payload = response.json() or {}
                if payload.get("like_count") is not None:
                    metrics["likes"] = max(0, int(payload.get("like_count") or 0))
                if payload.get("comments_count") is not None:
                    metrics["comments"] = max(0, int(payload.get("comments_count") or 0))
        except (requests.RequestException, TypeError, ValueError):
            core_ok = False
        insight_values: Dict[str, int] = {}
        media_type = str(payload.get("media_type") or "") if core_ok else ""
        metric_lists = [
            "impressions,reach,views,likes,comments,shares,saved",
            "impressions,reach,saved,shares,likes,comments",
            "reach,views,saved,shares,likes,comments",
        ]
        if media_type.upper() in {"VIDEO", "REELS"}:
            metric_lists.insert(0, "plays,reach,views,likes,comments,shares,saved")
        for metric_list in metric_lists:
            try:
                insight = requests.get(
                    f"{META_GRAPH}/{target}/insights",
                    params={"metric": metric_list, "access_token": self.page_token},
                    timeout=30,
                )
            except requests.RequestException:
                continue
            if insight.ok:
                insight_values = _metric_insights(insight.json() or {})
                if insight_values:
                    break
        for source, target_key in (
            ("impressions", "impressions"),
            ("reach", "impressions_unique"),
            ("views", "views"),
            ("plays", "views"),
            ("shares", "shares"),
            ("saved", "saves"),
        ):
            if source in insight_values and target_key not in metrics:
                metrics[target_key] = insight_values[source]
        if insight_values:
            if "likes" in insight_values and "likes" not in metrics:
                metrics["likes"] = insight_values["likes"]
            if "comments" in insight_values and "comments" not in metrics:
                metrics["comments"] = insight_values["comments"]
        if not metrics and not core_ok:
            raise PublisherError("Instagram media insights are not available for this post.")
        if not metrics:
            raise PublisherError("Instagram returned no measured media metrics.")
        return metrics

    def _wait_container(self, creation_id: str, *, attempts: int = 20, delay: float = 2.0) -> None:
        for _ in range(max(1, attempts)):
            time.sleep(delay)
            try:
                status = requests.get(
                    f"{META_GRAPH}/{creation_id}",
                    params={"fields": "status_code", "access_token": self.page_token},
                    timeout=30,
                )
            except requests.RequestException:
                continue
            if not status.ok:
                continue
            code = str((status.json() or {}).get("status_code") or "")
            if code == "FINISHED":
                return
            if code == "ERROR":
                raise PublisherError("Instagram could not process the image.")
        raise PublisherError("Instagram did not finish processing the image in time.")

    def _publish_instagram_container(self, creation_id: str) -> Dict[str, Any]:
        try:
            published = requests.post(
                f"{META_GRAPH}/{self.ig_id}/media_publish",
                data={"creation_id": creation_id, "access_token": self.page_token},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Instagram could not publish the post.") from exc
        if not published.ok:
            detail = _meta_graph_error_detail(published)
            hint = ""
            if "2207085" in detail:
                hint = (
                    " Verify this Instagram account is linked to its Facebook Page in "
                    "Meta Business Suite, then reconnect it in Social Studio."
                )
            raise PublisherError(
                f"Instagram rejected the publish (HTTP {published.status_code})"
                + (f": {detail}" if detail else "") + "." + hint
            )
        media_id = str((published.json() or {}).get("id") or "")
        permalink = ""
        if media_id:
            try:
                info = requests.get(
                    f"{META_GRAPH}/{media_id}",
                    params={"fields": "permalink", "access_token": self.page_token},
                    timeout=30,
                )
                if info.ok:
                    permalink = str((info.json() or {}).get("permalink") or "")
            except requests.RequestException:
                permalink = ""
        return {
            "provider": "instagram",
            "provider_post_id": media_id,
            "provider_permalink": permalink,
        }

    def publish_images(
        self,
        *,
        image_urls: list[str],
        caption: str,
        alt_texts: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        """Publish a free Instagram feed image or carousel from public image URLs."""
        urls = [str(item).strip() for item in (image_urls or []) if str(item).strip()]
        if not urls or any(not url.startswith("https://") for url in urls):
            raise PublisherError("Instagram image posts need public https image URLs.")
        urls = urls[:10]
        body = clean_post_text(caption)[:2200]
        if len(urls) == 1:
            try:
                created = requests.post(
                    f"{META_GRAPH}/{self.ig_id}/media",
                    data={
                        "image_url": urls[0],
                        "caption": body,
                        "access_token": self.page_token,
                    },
                    timeout=60,
                )
            except requests.RequestException as exc:
                raise PublisherError("Instagram could not start the image upload.") from exc
            if not created.ok:
                detail = _meta_graph_error_detail(created)
                raise PublisherError(
                    f"Instagram rejected the image upload (HTTP {created.status_code})"
                    + (f": {detail}" if detail else "") + "."
                )
            creation_id = str((created.json() or {}).get("id") or "")
            if not creation_id:
                raise PublisherError("Instagram did not return a container id.")
            self._wait_container(creation_id)
            return self._publish_instagram_container(creation_id)
        child_ids: list[str] = []
        for index, url in enumerate(urls):
            try:
                created = requests.post(
                    f"{META_GRAPH}/{self.ig_id}/media",
                    data={
                        "image_url": url,
                        "is_carousel_item": "true",
                        "access_token": self.page_token,
                    },
                    timeout=60,
                )
            except requests.RequestException as exc:
                raise PublisherError("Instagram could not start a carousel image upload.") from exc
            if not created.ok:
                detail = _meta_graph_error_detail(created)
                raise PublisherError(
                    f"Instagram rejected carousel image {index + 1} (HTTP {created.status_code})"
                    + (f": {detail}" if detail else "") + "."
                )
            child_id = str((created.json() or {}).get("id") or "")
            if not child_id:
                raise PublisherError("Instagram did not return a carousel container id.")
            self._wait_container(child_id)
            child_ids.append(child_id)
        try:
            parent = requests.post(
                f"{META_GRAPH}/{self.ig_id}/media",
                data={
                    "media_type": "CAROUSEL",
                    "children": ",".join(child_ids),
                    "caption": body,
                    "access_token": self.page_token,
                },
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Instagram could not assemble the carousel.") from exc
        if not parent.ok:
            detail = _meta_graph_error_detail(parent)
            raise PublisherError(
                f"Instagram rejected the carousel (HTTP {parent.status_code})"
                + (f": {detail}" if detail else "") + "."
            )
        creation_id = str((parent.json() or {}).get("id") or "")
        if not creation_id:
            raise PublisherError("Instagram did not return a carousel container id.")
        self._wait_container(creation_id)
        return self._publish_instagram_container(creation_id)

    def publish_reel(self, *, video_url: str, caption: str) -> Dict[str, Any]:
        if not video_url.startswith("https://"):
            raise PublisherError("Instagram needs a public https link to the clip.")
        try:
            created = requests.post(
                f"{META_GRAPH}/{self.ig_id}/media",
                data={
                    "media_type": "REELS",
                    "video_url": video_url,
                    "caption": clean_post_text(caption)[:2200],
                    "share_to_feed": "true",
                    "access_token": self.page_token,
                },
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Instagram could not start the upload.") from exc
        if not created.ok:
            detail = _meta_graph_error_detail(created)
            raise PublisherError(
                f"Instagram rejected the upload (HTTP {created.status_code})"
                + (f": {detail}" if detail else "") + "."
            )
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
            detail = _meta_graph_error_detail(published)
            raise PublisherError(
                f"Instagram rejected the publish (HTTP {published.status_code})"
                + (f": {detail}" if detail else "") + "."
            )
        media_id = str((published.json() or {}).get("id") or "")
        return {
            "provider": "instagram",
            "provider_post_id": media_id,
            "provider_permalink": f"https://www.instagram.com/reel/{media_id}/" if media_id else "",
        }


THREADS_AUTH_URL = "https://threads.net/oauth/authorize"
THREADS_TOKEN_URL = "https://graph.threads.net/oauth/access_token"
THREADS_LONG_TOKEN_URL = "https://graph.threads.net/access_token"
THREADS_GRAPH = "https://graph.threads.net/v1.0"
THREADS_SCOPES = "threads_basic,threads_content_publish,threads_manage_insights"

LINKEDIN_AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
LINKEDIN_TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
LINKEDIN_API = "https://api.linkedin.com"
LINKEDIN_SCOPES = "w_organization_social r_organization_social rw_organization_admin"
LINKEDIN_VERSION = "202611"
LINKEDIN_ORGANIZATION_URN_ENV = "MIRROR_TALK_LINKEDIN_ORGANIZATION_URN"


class ThreadsOAuth:
    """Threads OAuth flow using the dedicated Threads app credentials."""

    def __init__(self, app: Dict[str, str]):
        self.client_id = _text(app.get("client_id"))
        self.client_secret = _text(app.get("client_secret"))
        if not self.client_id or not self.client_secret:
            raise PublisherError("Meta app credentials are not configured for Threads.")

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode({
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": THREADS_SCOPES,
            "response_type": "code",
            "state": state,
        })
        return f"{THREADS_AUTH_URL}?{query}"

    def exchange(self, code: str, redirect_uri: str) -> Dict[str, Any]:
        try:
            response = requests.post(
                THREADS_TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                    "code": code,
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Threads could not be reached.") from exc
        if not response.ok:
            raise PublisherError(f"Threads rejected the authorization (HTTP {response.status_code}).")
        payload = response.json() or {}
        token = _text(payload.get("access_token"))
        if not token:
            raise PublisherError("Threads did not return an access token.")
        return {
            "access_token": token,
            "user_id": _text(payload.get("user_id")),
        }

    def long_lived_token(self, access_token: str) -> str:
        try:
            response = requests.get(
                THREADS_LONG_TOKEN_URL,
                params={
                    "grant_type": "th_exchange_token",
                    "client_secret": self.client_secret,
                    "access_token": access_token,
                },
                timeout=30,
            )
        except requests.RequestException:
            return access_token
        if not response.ok:
            return access_token
        return _text((response.json() or {}).get("access_token")) or access_token


class ThreadsPublisher:
    """Publish text, image carousels and video to Threads; read post insights."""

    def __init__(self, credentials: Dict[str, Any]):
        self.access_token = _text(credentials.get("access_token"))
        self.user_id = _text(credentials.get("user_id"))
        self.username = _text(credentials.get("username"))
        if not self.access_token or not self.user_id:
            raise PublisherError("Reconnect Threads to refresh the access token.")

    def verify(self) -> Dict[str, Any]:
        try:
            response = requests.get(
                f"{THREADS_GRAPH}/me",
                params={"fields": "id,username", "access_token": self.access_token},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Threads could not be reached.") from exc
        if not response.ok:
            raise PublisherError(f"Threads rejected the credentials (HTTP {response.status_code}).")
        payload = response.json() or {}
        user_id = _text(payload.get("id")) or self.user_id
        if not user_id:
            raise PublisherError("Threads did not return a user id.")
        return {"id": user_id, "username": _text(payload.get("username")) or self.user_id}

    def _wait_ready(self, creation_id: str, *, attempts: int = 20, delay: float = 2.0) -> None:
        for _ in range(max(1, attempts)):
            time.sleep(delay)
            try:
                response = requests.get(
                    f"{THREADS_GRAPH}/{creation_id}",
                    params={"fields": "status,error_message", "access_token": self.access_token},
                    timeout=30,
                )
            except requests.RequestException:
                continue
            if not response.ok:
                continue
            payload = response.json() or {}
            status = _text(payload.get("status")).upper()
            if status in {"FINISHED", "PUBLISHED"}:
                return
            if status in {"ERROR", "EXPIRED"}:
                raise PublisherError(_text(payload.get("error_message")) or "Threads could not process the media.")
        raise PublisherError("Threads did not finish processing the media in time.")

    def _create(self, data: Dict[str, Any]) -> str:
        try:
            response = requests.post(
                f"{THREADS_GRAPH}/{self.user_id}/threads",
                data={**data, "access_token": self.access_token},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Threads could not start the post.") from exc
        if not response.ok:
            raise PublisherError(f"Threads rejected the post (HTTP {response.status_code}).")
        creation_id = _text((response.json() or {}).get("id"))
        if not creation_id:
            raise PublisherError("Threads did not return a creation id.")
        return creation_id

    def _publish(self, creation_id: str) -> Dict[str, Any]:
        try:
            response = requests.post(
                f"{THREADS_GRAPH}/{self.user_id}/threads_publish",
                data={"creation_id": creation_id, "access_token": self.access_token},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Threads could not publish the post.") from exc
        if not response.ok:
            raise PublisherError(f"Threads rejected publishing (HTTP {response.status_code}).")
        post_id = _text((response.json() or {}).get("id"))
        permalink = ""
        if post_id:
            try:
                info = requests.get(
                    f"{THREADS_GRAPH}/{post_id}",
                    params={"fields": "permalink", "access_token": self.access_token},
                    timeout=30,
                )
                if info.ok:
                    permalink = _text((info.json() or {}).get("permalink"))
            except requests.RequestException:
                permalink = ""
        if not permalink and post_id:
            handle = self.username or self.user_id
            permalink = f"https://www.threads.net/@{handle}/post/{post_id}"
        return {"provider": "threads", "provider_post_id": post_id, "provider_permalink": permalink}

    def publish_text(self, *, text: str) -> Dict[str, Any]:
        body = clean_post_text(text)[:500]
        if not body:
            raise PublisherError("A Threads caption is required.")
        creation_id = self._create({"media_type": "TEXT", "text": body})
        self._wait_ready(creation_id, attempts=5, delay=1.0)
        return self._publish(creation_id)

    def publish_images(
        self, *, image_urls: list[str], caption: str, alt_texts: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        urls = [str(item).strip() for item in (image_urls or []) if str(item).strip()]
        if not urls or any(not url.startswith("https://") for url in urls):
            raise PublisherError("Threads image posts need public https image URLs.")
        urls = urls[:20]
        body = clean_post_text(caption)[:500]
        if not body:
            raise PublisherError("A Threads caption is required.")
        alts = [plain_line(item)[:1000] for item in (alt_texts or [])[: len(urls)]]
        if len(urls) == 1:
            data: Dict[str, Any] = {"media_type": "IMAGE", "image_url": urls[0], "text": body}
            if alts and alts[0]:
                data["alt_text"] = alts[0]
            creation_id = self._create(data)
            self._wait_ready(creation_id)
            return self._publish(creation_id)
        child_ids: list[str] = []
        for index, url in enumerate(urls):
            data: Dict[str, Any] = {
                "media_type": "IMAGE", "image_url": url, "is_carousel_item": "true",
            }
            if index < len(alts) and alts[index]:
                data["alt_text"] = alts[index]
            child_id = self._create(data)
            self._wait_ready(child_id)
            child_ids.append(child_id)
        parent_id = self._create({
            "media_type": "CAROUSEL", "children": ",".join(child_ids), "text": body,
        })
        self._wait_ready(parent_id)
        return self._publish(parent_id)

    def publish_video(self, *, video_url: str, caption: str) -> Dict[str, Any]:
        if not str(video_url).startswith("https://"):
            raise PublisherError("Threads needs a public https link to the clip.")
        body = clean_post_text(caption)[:500]
        creation_id = self._create({
            "media_type": "VIDEO", "video_url": str(video_url), "text": body,
        })
        self._wait_ready(creation_id, attempts=40, delay=2.0)
        return self._publish(creation_id)

    def metrics(self, post_id: str) -> Dict[str, Optional[int]]:
        target = _text(post_id)
        if not target:
            raise PublisherError("A Threads post id is required.")
        try:
            response = requests.get(
                f"{THREADS_GRAPH}/{target}/insights",
                params={"metric": "views,likes,replies,reposts,quotes", "access_token": self.access_token},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Threads insights could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"Threads rejected insights (HTTP {response.status_code}).")
        values = _metric_insights(response.json() or {})
        metrics: Dict[str, Optional[int]] = {}
        for key in ("views", "likes", "replies", "reposts", "quotes"):
            if key in values:
                metrics[key] = values[key]
        if not metrics:
            raise PublisherError("Threads returned no measured post metrics.")
        mapped: Dict[str, Optional[int]] = {}
        if "views" in metrics:
            mapped["views"] = metrics["views"]
        if "likes" in metrics:
            mapped["likes"] = metrics["likes"]
        if "replies" in metrics:
            mapped["comments"] = metrics["replies"]
        if "reposts" in metrics or "quotes" in metrics:
            mapped["shares"] = int(metrics.get("reposts") or 0) + int(metrics.get("quotes") or 0)
        return mapped

    def account_metrics(self) -> Dict[str, Any]:
        try:
            response = requests.get(
                f"{THREADS_GRAPH}/{self.user_id}/threads_insights",
                params={
                    "metric": "views,likes,replies,reposts,quotes,followers_count",
                    "access_token": self.access_token,
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Threads account insights could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"Threads rejected account insights (HTTP {response.status_code}).")
        values = _metric_insights(response.json() or {})
        if not values:
            raise PublisherError("Threads returned no account metrics.")
        return {
            "account": self.username or self.user_id,
            "followers": values.get("followers_count"),
            "views": values.get("views"),
            "likes": values.get("likes"),
            "comments": values.get("replies"),
            "shares": int(values.get("reposts") or 0) + int(values.get("quotes") or 0),
        }


class LinkedInOAuth:
    """LinkedIn 3-legged OAuth for Company Page publishing."""

    def __init__(self, app: Dict[str, str]):
        self.client_id = _text(app.get("client_id"))
        self.client_secret = _text(app.get("client_secret"))
        if not self.client_id or not self.client_secret:
            raise PublisherError("LinkedIn app credentials are not configured.")

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode({
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": LINKEDIN_SCOPES,
        })
        return f"{LINKEDIN_AUTH_URL}?{query}"

    def exchange(self, code: str, redirect_uri: str) -> Dict[str, Any]:
        try:
            response = requests.post(
                LINKEDIN_TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("LinkedIn could not be reached.") from exc
        if not response.ok:
            detail = ""
            try:
                payload = response.json() or {}
                detail = _text(
                    payload.get("error_description")
                    or payload.get("error")
                    or payload.get("message")
                )
            except ValueError:
                detail = ""
            suffix = f": {detail[:200]}" if detail else ""
            raise PublisherError(
                f"LinkedIn rejected the authorization (HTTP {response.status_code}){suffix}."
            )
        payload = response.json() or {}
        token = _text(payload.get("access_token"))
        if not token:
            raise PublisherError("LinkedIn did not return an access token.")
        return {"access_token": token, "expires_in": payload.get("expires_in")}


class LinkedInPublisher:
    """Publish to an approved LinkedIn Company Page through the Community Management API."""

    platform = "linkedin"

    def __init__(self, credentials: Dict[str, Any]):
        self.access_token = _text(credentials.get("access_token"))
        self.author_urn = _text(credentials.get("author_urn") or credentials.get("organization_urn"))
        if not self.access_token:
            raise PublisherError("Reconnect LinkedIn to refresh the access token.")

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "X-Restli-Protocol-Version": "2.0.0",
            "LinkedIn-Version": LINKEDIN_VERSION,
        }

    def organizations(self) -> list[str]:
        """List Company Page URNs the authenticated member administers."""
        try:
            response = requests.get(
                f"{LINKEDIN_API}/rest/organizationAcls",
                params={
                    "q": "roleAssignee", "role": "ADMINISTRATOR",
                    "state": "APPROVED", "count": 100,
                },
                headers={**self._headers(), "Content-Type": "application/json"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("LinkedIn Company Pages could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"LinkedIn rejected Company Page access (HTTP {response.status_code}).")
        payload = response.json() or {}
        organizations = []
        for element in payload.get("elements") or []:
            if not isinstance(element, dict):
                continue
            urn = _text(element.get("organization") or element.get("organizationTarget"))
            if urn.startswith("urn:li:organization:") and urn not in organizations:
                organizations.append(urn)
        return organizations

    def organization_name(self, organization_urn: str) -> str:
        target = _text(organization_urn)
        if not target.startswith("urn:li:organization:"):
            return ""
        organization_id = target.rsplit(":", 1)[-1]
        try:
            response = requests.get(
                f"{LINKEDIN_API}/rest/organizations/{quote(organization_id, safe='')}",
                headers={**self._headers(), "Content-Type": "application/json"},
                timeout=30,
            )
        except requests.RequestException:
            return ""
        if not response.ok:
            return ""
        try:
            payload = response.json() or {}
        except ValueError:
            return ""
        localized = (payload.get("name") or {}).get("localized") or {}
        return _text(
            payload.get("localizedName")
            or localized.get("en_US")
            or next((value for value in localized.values() if value), "")
        )

    def verify(self) -> Dict[str, Any]:
        organization_urn = self.author_urn if self.author_urn.startswith("urn:li:organization:") else ""
        if not organization_urn:
            organization_urn = _text(os.environ.get(LINKEDIN_ORGANIZATION_URN_ENV))
        organization_label = _text(os.environ.get("MIRROR_TALK_LINKEDIN_ORGANIZATION_LABEL"))
        if not organization_urn:
            organizations = self.organizations()
            if not organizations:
                raise PublisherError(
                    "LinkedIn returned no Company Pages you administer. Sign in with a Company Page "
                    "administrator account and confirm Community Management API access is approved."
                )
            if len(organizations) == 1:
                organization_urn = organizations[0]
                organization_label = self.organization_name(organization_urn) or organization_label
            else:
                matches = []
                for candidate in organizations:
                    name = self.organization_name(candidate)
                    searchable = name.casefold()
                    if any(
                        token in searchable
                        for token in ("mirror talk", "mirrortalk", "mtsoulful", "soulful conversations")
                    ):
                        matches.append((candidate, name))
                if len(matches) == 1:
                    organization_urn, organization_label = matches[0]
        if not organization_urn.startswith("urn:li:organization:"):
            raise PublisherError(
                "Connect a LinkedIn Company Page approved for the Community Management API; "
                "personal-profile publishing is disabled. If you administer multiple pages, set "
                f"{LINKEDIN_ORGANIZATION_URN_ENV} to the Mirror Talk page URN and reconnect."
            )
        return {
            "id": organization_urn,
            "author_urn": organization_urn,
            "organization_urn": organization_urn,
            "member_urn": "",
            "name": organization_label or "Mirror Talk: Soulful Conversations",
            "username": organization_urn.rsplit(":", 1)[-1],
            "email": "",
        }

    def _upload_image(self, content: bytes, index: int) -> str:
        body = {"initializeUploadRequest": {"owner": self.author_urn}}
        try:
            registered = requests.post(
                f"{LINKEDIN_API}/rest/images?action=initializeUpload",
                headers={**self._headers(), "Content-Type": "application/json"},
                json=body,
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("LinkedIn could not register the image upload.") from exc
        if not registered.ok:
            raise PublisherError(f"LinkedIn rejected the image upload (HTTP {registered.status_code}).")
        payload = registered.json() or {}
        value = payload.get("value") or {}
        upload_url = _text(value.get("uploadUrl"))
        image_urn = _text(value.get("image"))
        if not upload_url or not image_urn:
            raise PublisherError("LinkedIn did not return an upload URL.")
        try:
            uploaded = requests.put(
                upload_url,
                headers={
                    "Authorization": f"Bearer {self.access_token}",
                    "Content-Type": "image/png",
                },
                data=content,
                timeout=120,
            )
        except requests.RequestException as exc:
            raise PublisherError("LinkedIn could not accept the image.") from exc
        if not uploaded.ok:
            raise PublisherError(f"LinkedIn rejected image {index + 1} (HTTP {uploaded.status_code}).")
        return image_urn

    def publish_text(self, *, text: str) -> Dict[str, Any]:
        """Publish a text-only Company Page post without media."""
        if not self.author_urn.startswith("urn:li:organization:"):
            raise PublisherError(
                "LinkedIn publishing is limited to the connected Mirror Talk Company Page."
            )
        body = clean_post_text(text)[:3000]
        if not body:
            raise PublisherError("A LinkedIn caption is required.")
        payload = {
            "author": self.author_urn,
            "commentary": body,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        try:
            response = requests.post(
                f"{LINKEDIN_API}/rest/posts",
                headers={**self._headers(), "Content-Type": "application/json"},
                json=payload,
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("LinkedIn could not publish the post.") from exc
        if not response.ok:
            detail = ""
            try:
                detail = _text((response.json() or {}).get("message"))
            except ValueError:
                detail = ""
            suffix = f": {detail[:200]}" if detail else ""
            raise PublisherError(f"LinkedIn rejected the post (HTTP {response.status_code}){suffix}.")
        post_urn = _text(response.headers.get("x-restli-id")) or _text((response.json() or {}).get("id"))
        permalink = f"https://www.linkedin.com/feed/update/{post_urn}" if post_urn else ""
        return {
            "provider": "linkedin",
            "provider_post_id": post_urn,
            "provider_permalink": permalink,
        }

    def publish_images(
        self, *, images: list[bytes], caption: str, alt_texts: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        if not self.author_urn.startswith("urn:li:organization:"):
            raise PublisherError(
                "LinkedIn publishing is limited to the connected Mirror Talk Company Page."
            )
        media = [bytes(item) for item in (images or []) if item][:20]
        if not media:
            raise PublisherError("LinkedIn image posts need at least one image.")
        body = clean_post_text(caption)[:3000]
        if not body:
            raise PublisherError("A LinkedIn caption is required.")
        assets = [self._upload_image(content, index) for index, content in enumerate(media)]
        alts = [plain_line(alt_texts[index] if alt_texts and index < len(alt_texts) else "") for index in range(len(assets))]
        if len(assets) == 1:
            content: Dict[str, Any] = {"media": {"id": assets[0]}}
            if alts[0]:
                content["media"]["altText"] = alts[0][:4086]
        else:
            content = {
                "multiImage": {
                    "images": [
                        {"id": asset, **({"altText": alt[:4086]} if alt else {})}
                        for asset, alt in zip(assets, alts)
                    ]
                }
            }
        payload = {
            "author": self.author_urn,
            "commentary": body,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
            "content": content,
        }
        try:
            response = requests.post(
                f"{LINKEDIN_API}/rest/posts",
                headers={**self._headers(), "Content-Type": "application/json"},
                json=payload,
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("LinkedIn could not publish the post.") from exc
        if not response.ok:
            detail = ""
            try:
                detail = _text((response.json() or {}).get("message"))
            except ValueError:
                detail = ""
            suffix = f": {detail[:200]}" if detail else ""
            raise PublisherError(f"LinkedIn rejected the post (HTTP {response.status_code}){suffix}.")
        post_urn = _text(response.headers.get("x-restli-id")) or _text((response.json() or {}).get("id"))
        permalink = f"https://www.linkedin.com/feed/update/{post_urn}" if post_urn else ""
        return {
            "provider": "linkedin",
            "provider_post_id": post_urn,
            "provider_permalink": permalink,
        }

    def metrics(self, post_id: str) -> Dict[str, Optional[int]]:
        target = _text(post_id)
        if not target:
            raise PublisherError("A LinkedIn post URN is required.")
        try:
            response = requests.get(
                f"{LINKEDIN_API}/v2/socialActions/{quote(target, safe='')}",
                headers=self._headers(),
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("LinkedIn post metrics could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"LinkedIn rejected post metrics (HTTP {response.status_code}).")
        payload = response.json() or {}
        metrics: Dict[str, Optional[int]] = {}
        likes = (payload.get("likesSummary") or {}).get("totalLikes")
        comments = (payload.get("commentsSummary") or {}).get("totalFirstLevelComments")
        if likes is not None:
            metrics["likes"] = max(0, int(likes))
        if comments is not None:
            metrics["comments"] = max(0, int(comments))
        if not metrics:
            raise PublisherError("LinkedIn returned no measured post metrics.")
        return metrics

    def account_metrics(self) -> Dict[str, Any]:
        if not self.author_urn.startswith("urn:li:organization:"):
            raise PublisherError("LinkedIn member follower metrics are not exposed by this API.")
        try:
            response = requests.get(
                f"{LINKEDIN_API}/v2/networkSizes/{quote(self.author_urn, safe='')}",
                params={"edgeType": "CompanyFollowedByMember"},
                headers=self._headers(),
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("LinkedIn audience metrics could not be read.") from exc
        if not response.ok:
            raise PublisherError(f"LinkedIn rejected audience metrics (HTTP {response.status_code}).")
        payload = response.json() or {}
        if payload.get("firstDegreeSize") is None:
            raise PublisherError("LinkedIn returned no follower metric.")
        return {"followers": max(0, int(payload["firstDegreeSize"]))}


PINTEREST_AUTH_URL = "https://www.pinterest.com/oauth/"
PINTEREST_TOKEN_URL = "https://api.pinterest.com/v5/oauth/token"
PINTEREST_API = "https://api.pinterest.com/v5"
PINTEREST_SCOPES = "boards:read,boards:write,pins:read,pins:write,user_accounts:read"

TUMBLR_AUTH_URL = "https://www.tumblr.com/oauth2/authorize"
TUMBLR_TOKEN_URL = "https://api.tumblr.com/v2/oauth2/token"
TUMBLR_API = "https://api.tumblr.com/v2"
TUMBLR_SCOPES = "basic write offline_access"


class PinterestOAuth:
    """Pinterest OAuth 2.0 authorization-code flow with refresh tokens."""

    def __init__(self, app: Dict[str, str]):
        self.client_id = _text(app.get("client_id"))
        self.client_secret = _text(app.get("client_secret"))
        if not self.client_id or not self.client_secret:
            raise PublisherError("Pinterest app credentials are not configured.")

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode({
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": PINTEREST_SCOPES,
            "state": state,
        })
        return f"{PINTEREST_AUTH_URL}?{query}"

    def _token(self, data: Dict[str, str]) -> Dict[str, Any]:
        try:
            response = requests.post(
                PINTEREST_TOKEN_URL,
                auth=(self.client_id, self.client_secret),
                data=data,
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Pinterest could not be reached.") from exc
        if not response.ok:
            detail = ""
            try:
                detail = _text((response.json() or {}).get("message"))
            except ValueError:
                detail = ""
            suffix = f": {detail[:160]}" if detail else ""
            raise PublisherError(
                f"Pinterest rejected the authorization (HTTP {response.status_code}){suffix}."
            )
        payload = response.json() or {}
        token = _text(payload.get("access_token"))
        if not token:
            raise PublisherError("Pinterest did not return an access token.")
        result: Dict[str, Any] = {
            "access_token": token,
            "refresh_token": _text(payload.get("refresh_token")),
            "scope": _text(payload.get("scope")),
        }
        try:
            expires_in = int(payload.get("expires_in") or 0)
        except (TypeError, ValueError):
            expires_in = 0
        if expires_in > 0:
            result["expires_at"] = int(time.time()) + expires_in
        return result

    def exchange(self, code: str, redirect_uri: str) -> Dict[str, Any]:
        return self._token({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        })

    def refresh(self, refresh_token: str) -> Dict[str, Any]:
        return self._token({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        })


class PinterestPublisher:
    """Publish image pins to a Pinterest board through the v5 API."""

    platform = "pinterest"

    def __init__(
        self,
        credentials: Dict[str, Any],
        *,
        app: Optional[Dict[str, str]] = None,
        save_credentials: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.credentials = dict(credentials or {})
        self.app = app
        self.save_credentials = save_credentials
        self.access_token = _text(self.credentials.get("access_token"))
        self.refresh_token = _text(self.credentials.get("refresh_token"))
        self.expires_at = float(self.credentials.get("expires_at") or 0)
        self.board_id = _text(self.credentials.get("board_id"))
        self.board_name = _text(self.credentials.get("board_name"))
        if not self.access_token and not (self.refresh_token and self.app):
            raise PublisherError("Pinterest requires an OAuth access token.")

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

    def _apply_tokens(self, tokens: Dict[str, Any]) -> None:
        self.access_token = _text(tokens.get("access_token")) or self.access_token
        refresh = _text(tokens.get("refresh_token"))
        if refresh:
            self.refresh_token = refresh
        if tokens.get("expires_at"):
            self.expires_at = float(tokens["expires_at"])
        self.credentials.update({
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
        })
        if tokens.get("scope"):
            self.credentials["scope"] = _text(tokens.get("scope"))
        if self.save_credentials:
            try:
                self.save_credentials(dict(self.credentials))
            except Exception:
                pass

    def _refresh(self) -> None:
        if not self.app or not self.refresh_token:
            raise PublisherError("Pinterest authorization expired; reconnect Pinterest in Social Studio.")
        tokens = PinterestOAuth(self.app).refresh(self.refresh_token)
        self._apply_tokens(tokens)

    def _ensure_token(self) -> None:
        if self.access_token and (not self.expires_at or self.expires_at > time.time() + 60):
            return
        self._refresh()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        timeout: int = 60,
    ) -> Any:
        url = f"{PINTEREST_API}{path}"
        for attempt in range(2):
            self._ensure_token()
            try:
                if method == "GET":
                    response = requests.get(
                        url, headers=self._headers(), params=params, timeout=timeout
                    )
                else:
                    response = requests.post(
                        url, headers=self._headers(), json=json_body, timeout=timeout
                    )
            except requests.RequestException as exc:
                raise PublisherError("Pinterest could not be reached.") from exc
            if response.status_code == 401 and attempt == 0 and self.refresh_token and self.app:
                self._refresh()
                continue
            break
        if not response.ok:
            detail = ""
            try:
                payload = response.json() or {}
                detail = _text(payload.get("message") or payload.get("error"))
            except ValueError:
                detail = ""
            suffix = f": {detail[:160]}" if detail else ""
            raise PublisherError(f"Pinterest rejected the request (HTTP {response.status_code}){suffix}.")
        try:
            return response.json() or {}
        except ValueError as exc:
            raise PublisherError("Pinterest returned an unreadable response.") from exc

    def _boards(self) -> list[Dict[str, str]]:
        payload = self._request("GET", "/boards", params={"page_size": 100})
        items = payload.get("items") if isinstance(payload, dict) else payload
        boards = []
        for item in items or []:
            if not isinstance(item, dict) or not _text(item.get("id")):
                continue
            boards.append({
                "id": _text(item.get("id")),
                "name": _text(item.get("name")),
                "privacy": _text(item.get("privacy")),
            })
        return boards

    def _select_board(self, boards: list[Dict[str, str]]) -> Dict[str, str]:
        if not boards:
            raise PublisherError(
                "Create at least one Pinterest board before publishing a pin; then reconnect Pinterest."
            )
        if self.board_id:
            match = next((item for item in boards if item["id"] == self.board_id), None)
            if match:
                return match
        match = next(
            (item for item in boards if "mirror talk" in item["name"].casefold()),
            None,
        )
        return match or boards[0]

    def verify(self) -> Dict[str, Any]:
        profile = self._request("GET", "/user_account")
        boards = self._boards()
        board = self._select_board(boards)
        self.board_id = board["id"]
        self.board_name = board["name"]
        return {
            "id": _text(profile.get("id")) or _text(profile.get("username")),
            "username": _text(profile.get("username")) or _text(profile.get("id")),
            "board_id": board["id"],
            "board_name": board["name"],
            "boards": boards,
        }

    def publish_images(
        self,
        *,
        text: str,
        images: list[bytes],
        alt_texts: Optional[list[str]] = None,
        title: str = "",
        link_url: str = "",
        board_id: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        media = [bytes(item) for item in (images or []) if item]
        if not media:
            raise PublisherError("Pinterest pins need at least one image.")
        description = clean_post_text(text)[:500]
        clean_title = plain_line(title) or description.split("\n", 1)[0][:100] or "Mirror Talk"
        clean_title = clean_title[:100]
        target_board = _text(board_id) or self.board_id
        if not target_board:
            target_board = self._select_board(self._boards())["id"]
            self.board_id = target_board
        image = media[0]
        content_type = "image/png"
        try:
            from io import BytesIO

            from PIL import Image

            opened = Image.open(BytesIO(image)).convert("RGB")
            output = BytesIO()
            opened.save(output, format="JPEG", quality=92, optimize=True)
            image = output.getvalue()
            content_type = "image/jpeg"
        except Exception:
            # Keep the original PNG bytes if Pillow cannot decode the fixture/content.
            content_type = "image/png"
        payload: Dict[str, Any] = {
            "board_id": target_board,
            "title": clean_title,
            "description": description,
            "alt_text": plain_line(alt_texts[0] if alt_texts else "")[:500] or clean_title,
            "media_source": {
                "source_type": "image_base64",
                "content_type": content_type,
                "data": base64.b64encode(image).decode("ascii"),
            },
        }
        if _text(link_url).startswith(("https://", "http://")):
            payload["link"] = _text(link_url)[:2000]
        created = self._request("POST", "/pins", json_body=payload)
        pin_id = _text(created.get("id"))
        if not pin_id:
            raise PublisherError("Pinterest did not return a pin id.")
        return {
            "provider": "pinterest",
            "provider_post_id": pin_id,
            "provider_permalink": f"https://www.pinterest.com/pin/{pin_id}/",
        }


class TumblrOAuth:
    """Tumblr OAuth 2.0 authorization-code flow with refresh tokens."""

    def __init__(self, app: Dict[str, str]):
        self.client_id = _text(app.get("client_id"))
        self.client_secret = _text(app.get("client_secret"))
        if not self.client_id or not self.client_secret:
            raise PublisherError("Tumblr app credentials are not configured.")

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode({
            "client_id": self.client_id,
            "response_type": "code",
            "scope": TUMBLR_SCOPES,
            "state": state,
            "redirect_uri": redirect_uri,
        })
        return f"{TUMBLR_AUTH_URL}?{query}"

    def _token(self, data: Dict[str, str]) -> Dict[str, Any]:
        try:
            response = requests.post(TUMBLR_TOKEN_URL, data=data, timeout=30)
        except requests.RequestException as exc:
            raise PublisherError("Tumblr could not be reached.") from exc
        if not response.ok:
            detail = ""
            try:
                payload = response.json() or {}
                detail = _text(payload.get("error_description") or payload.get("error") or payload.get("message"))
            except ValueError:
                detail = ""
            suffix = f": {detail[:160]}" if detail else ""
            raise PublisherError(
                f"Tumblr rejected the authorization (HTTP {response.status_code}){suffix}."
            )
        payload = response.json() or {}
        token = _text(payload.get("access_token"))
        if not token:
            raise PublisherError("Tumblr did not return an access token.")
        result: Dict[str, Any] = {
            "access_token": token,
            "refresh_token": _text(payload.get("refresh_token")),
            "scope": _text(payload.get("scope")),
        }
        try:
            expires_in = int(payload.get("expires_in") or 0)
        except (TypeError, ValueError):
            expires_in = 0
        if expires_in > 0:
            result["expires_at"] = int(time.time()) + expires_in
        return result

    def exchange(self, code: str, redirect_uri: str) -> Dict[str, Any]:
        return self._token({
            "grant_type": "authorization_code",
            "code": code,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": redirect_uri,
        })

    def refresh(self, refresh_token: str) -> Dict[str, Any]:
        return self._token({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        })


class TumblrPublisher:
    """Publish Neue Post Format image posts to a Tumblr blog."""

    platform = "tumblr"

    def __init__(
        self,
        credentials: Dict[str, Any],
        *,
        app: Optional[Dict[str, str]] = None,
        save_credentials: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.credentials = dict(credentials or {})
        self.app = app
        self.save_credentials = save_credentials
        self.access_token = _text(self.credentials.get("access_token"))
        self.refresh_token = _text(self.credentials.get("refresh_token"))
        self.expires_at = float(self.credentials.get("expires_at") or 0)
        self.blog_identifier = _text(
            self.credentials.get("blog_identifier") or self.credentials.get("blog_name")
        )
        self.blog_url = _text(self.credentials.get("blog_url"))
        if not self.access_token and not (self.refresh_token and self.app):
            raise PublisherError("Tumblr requires an OAuth access token.")

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "User-Agent": "MirrorTalkPublisher/1.0 (https://mirrortalkpodcast.com)",
            "Accept": "application/json",
        }

    def _apply_tokens(self, tokens: Dict[str, Any]) -> None:
        self.access_token = _text(tokens.get("access_token")) or self.access_token
        refresh = _text(tokens.get("refresh_token"))
        if refresh:
            self.refresh_token = refresh
        if tokens.get("expires_at"):
            self.expires_at = float(tokens["expires_at"])
        self.credentials.update({
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
        })
        if tokens.get("scope"):
            self.credentials["scope"] = _text(tokens.get("scope"))
        if self.save_credentials:
            try:
                self.save_credentials(dict(self.credentials))
            except Exception:
                pass

    def _refresh(self) -> None:
        if not self.app or not self.refresh_token:
            raise PublisherError("Tumblr authorization expired; reconnect Tumblr in Social Studio.")
        tokens = TumblrOAuth(self.app).refresh(self.refresh_token)
        self._apply_tokens(tokens)

    def _ensure_token(self) -> None:
        if self.access_token and (not self.expires_at or self.expires_at > time.time() + 60):
            return
        self._refresh()

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        files: Optional[list[Any]] = None,
        timeout: int = 60,
    ) -> Dict[str, Any]:
        for attempt in range(2):
            self._ensure_token()
            try:
                if method == "GET":
                    response = requests.get(
                        url, headers=self._headers(), params=params, timeout=timeout
                    )
                elif files is not None:
                    response = requests.post(
                        url, headers=self._headers(), files=files, timeout=timeout
                    )
                else:
                    response = requests.post(
                        url, headers=self._headers(), json=json_body or {}, timeout=timeout
                    )
            except requests.RequestException as exc:
                raise PublisherError("Tumblr could not be reached.") from exc
            if response.status_code == 401 and attempt == 0 and self.refresh_token and self.app:
                self._refresh()
                continue
            break
        if not response.ok:
            detail = ""
            try:
                payload = response.json() or {}
                errors = payload.get("errors") or []
                detail = _text(
                    (errors[0].get("detail") if errors and isinstance(errors[0], dict) else "")
                    or payload.get("error")
                    or (payload.get("meta") or {}).get("msg")
                )
            except (ValueError, AttributeError):
                detail = ""
            suffix = f": {detail[:160]}" if detail else ""
            raise PublisherError(f"Tumblr rejected the request (HTTP {response.status_code}){suffix}.")
        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Tumblr returned an unreadable response.") from exc
        meta_status = int((payload.get("meta") or {}).get("status") or response.status_code)
        if meta_status >= 400:
            raise PublisherError(f"Tumblr rejected the request (HTTP {meta_status}).")
        return payload.get("response") if isinstance(payload.get("response"), dict) else {}

    def verify(self) -> Dict[str, Any]:
        data = self._request("GET", f"{TUMBLR_API}/user/info")
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        blogs = [item for item in (user.get("blogs") or []) if isinstance(item, dict)]
        if not blogs:
            raise PublisherError("Tumblr returned no blog for this account.")
        selected = None
        if self.blog_identifier:
            needle = self.blog_identifier.casefold()
            selected = next(
                (
                    blog for blog in blogs
                    if needle in {
                        _text(blog.get("name")).casefold(),
                        _text(blog.get("uuid")).casefold(),
                        _text(blog.get("url")).casefold(),
                    }
                ),
                None,
            )
        if selected is None:
            selected = next((blog for blog in blogs if blog.get("primary")), blogs[0])
        name = _text(selected.get("name")) or _text(selected.get("uuid"))
        if not name:
            raise PublisherError("Tumblr did not return a usable blog identifier.")
        self.blog_identifier = name
        self.blog_url = _text(selected.get("url")) or self.blog_url
        return {
            "id": _text(user.get("name")) or name,
            "username": _text(user.get("name")) or name,
            "blog_identifier": name,
            "blog_title": _text(selected.get("title")),
            "blog_url": self.blog_url or f"https://{name}.tumblr.com/",
            "blogs": [
                {
                    "name": _text(blog.get("name")),
                    "title": _text(blog.get("title")),
                    "url": _text(blog.get("url")),
                    "primary": bool(blog.get("primary")),
                }
                for blog in blogs
            ],
        }

    def publish_images(
        self,
        *,
        text: str,
        images: list[bytes],
        alt_texts: Optional[list[str]] = None,
        title: str = "",
        link_url: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        body = clean_post_text(text)
        media = [bytes(item) for item in (images or []) if item][:10]
        if not media:
            raise PublisherError("Tumblr posts need at least one image.")
        if not body:
            raise PublisherError("A Tumblr caption is required.")
        blog_identifier = self.blog_identifier
        if not blog_identifier:
            profile = self.verify()
            blog_identifier = _text(profile.get("blog_identifier"))
        if not blog_identifier:
            raise PublisherError("Tumblr blog identifier is missing; reconnect Tumblr in Social Studio.")
        try:
            from io import BytesIO

            from PIL import Image
        except Exception as exc:  # pragma: no cover - Pillow is a runtime dependency
            raise PublisherError("Tumblr image preparation is unavailable.") from exc
        content: list[Dict[str, Any]] = [{"type": "text", "text": body}]
        files: list[Any] = []
        for index, image in enumerate(media):
            try:
                opened = Image.open(BytesIO(image))
                width, height = opened.size
                mime = "image/jpeg" if str(opened.format or "").upper() in {"JPEG", "JPG"} else "image/png"
                if len(image) > 20 * 1024 * 1024:
                    raise PublisherError("A Tumblr image exceeds the 20 MB per-image limit.")
            except PublisherError:
                raise
            except Exception as exc:
                raise PublisherError("A Tumblr image could not be prepared.") from exc
            identifier = f"mirror-talk-image-{index + 1}"
            block: Dict[str, Any] = {
                "type": "image",
                "media": [{
                    "type": mime,
                    "identifier": identifier,
                    "width": int(width),
                    "height": int(height),
                }],
            }
            alt = plain_line(alt_texts[index] if alt_texts and index < len(alt_texts) else "")
            if alt:
                block["alt_text"] = alt[:500]
            content.append(block)
            extension = "jpg" if mime == "image/jpeg" else "png"
            files.append((identifier, (f"mirror-talk-{index + 1}.{extension}", image, mime)))
        payload: Dict[str, Any] = {"content": content, "state": "published"}
        if _text(title):
            payload["slug"] = ""
        multipart: list[Any] = [
            ("json", (None, json.dumps(payload, ensure_ascii=False), "application/json")),
            *files,
        ]
        data = self._request(
            "POST",
            f"{TUMBLR_API}/blog/{quote(blog_identifier, safe='')}/posts",
            files=multipart,
            timeout=120,
        )
        post_id = _text(data.get("id")) or _text(data.get("id_string"))
        if not post_id:
            raise PublisherError("Tumblr did not return a post id.")
        base = self.blog_url.rstrip("/") or f"https://{blog_identifier}.tumblr.com"
        return {
            "provider": "tumblr",
            "provider_post_id": post_id,
            "provider_permalink": f"{base}/post/{post_id}",
        }


# ---------------------------------------------------------------------------
# Future platforms: Mastodon, Reddit, Telegram, Discord, Medium, Substack,
# Flipboard.  Each class keeps credentials in the caller-supplied dictionary
# so the encrypted SocialAccountStore remains the single credential boundary.
# ---------------------------------------------------------------------------


def _parse_cookie_values(raw: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for part in _text(raw).split(";"):
        if "=" in part:
            name, value = part.split("=", 1)
            if name.strip():
                values[name.strip().lower()] = value.strip()
    return values


def _cookie_header(raw: str, *, single_name: str) -> str:
    clean = _text(raw)
    if not clean:
        return ""
    if "=" in clean:
        return clean
    return f"{single_name}={clean}"


def _deep_find(payload: Any, names: tuple[str, ...], *, depth: int = 0) -> str:
    """Find the first scalar value for any of ``names`` in nested JSON."""
    if depth > 6 or payload is None:
        return ""
    wanted = {name.casefold() for name in names}
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).casefold() in wanted and isinstance(value, (str, int, float)):
                text = _text(value)
                if text:
                    return text
        for value in payload.values():
            found = _deep_find(value, names, depth=depth + 1)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _deep_find(item, names, depth=depth + 1)
            if found:
                return found
    return ""


def _meta_graph_error_detail(response: requests.Response) -> str:
    """Return a safe, human-readable Meta Graph error summary without tokens."""
    try:
        payload = response.json() or {}
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict):
        parts = []
        for key in ("message", "error_user_msg", "error_user_title"):
            value = _text(error.get(key))
            if value:
                parts.append(value)
        code = _text(error.get("code"))
        subcode = _text(error.get("error_subcode"))
        if code:
            parts.append(f"code {code}" + (f"/{subcode}" if subcode else ""))
        return "; ".join(parts)[:260]
    return _response_detail(response, ("message", "error_description", "error"))


def _response_detail(response: requests.Response, keys: tuple[str, ...] = ("message", "error", "detail", "description")) -> str:
    try:
        payload = response.json() or {}
    except ValueError:
        return ""
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, (str, int, float)) and _text(value):
                return _text(value)[:200]
        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, dict):
                return _text(first.get("detail") or first.get("message") or first.get("msg") or first.get("error"))[:200]
            return _text(first)[:200]
    return ""


# ---- Mastodon -------------------------------------------------------------

MASTODON_INSTANCE_ENV = "MIRROR_TALK_MASTODON_INSTANCE"
MASTODON_SCOPES = "read:accounts write:statuses write:media"


def mastodon_instance(credentials: Optional[Dict[str, Any]] = None) -> str:
    raw = (
        _text((credentials or {}).get("instance"))
        or _text(os.environ.get(MASTODON_INSTANCE_ENV))
        or "mastodon.social"
    )
    if "://" in raw:
        raw = raw.split("://", 1)[1]
    return raw.strip("/").lower()


class MastodonOAuth:
    """Mastodon OAuth 2.0 authorization-code flow for one instance."""

    def __init__(self, app: Dict[str, str], *, instance: str = ""):
        self.client_id = _text(app.get("client_id"))
        self.client_secret = _text(app.get("client_secret"))
        if not self.client_id or not self.client_secret:
            raise PublisherError("Mastodon app credentials are not configured.")
        self.instance = mastodon_instance({"instance": instance})
        self.base_url = f"https://{self.instance}"

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode({
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": MASTODON_SCOPES,
            "state": state,
        })
        return f"{self.base_url}/oauth/authorize?{query}"

    def exchange(self, code: str, redirect_uri: str) -> Dict[str, Any]:
        try:
            response = requests.post(
                f"{self.base_url}/oauth/token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                    "code": code,
                    "scope": MASTODON_SCOPES,
                },
                headers={"Accept": "application/json"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Mastodon could not be reached.") from exc
        if not response.ok:
            detail = _response_detail(response, ("error_description", "error", "message"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Mastodon rejected the authorization (HTTP {response.status_code}){suffix}.")
        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Mastodon returned an unreadable response.") from exc
        token = _text(payload.get("access_token"))
        if not token:
            raise PublisherError("Mastodon did not return an access token.")
        return {
            "access_token": token,
            "token_type": _text(payload.get("token_type")) or "Bearer",
            "scope": _text(payload.get("scope")) or MASTODON_SCOPES,
            "created_at": payload.get("created_at") or int(time.time()),
            "instance": self.instance,
        }


class MastodonPublisher:
    """Publish text and up to four images to a Mastodon account."""

    platform = "mastodon"

    def __init__(self, credentials: Dict[str, Any], *, instance: str = ""):
        self.credentials = dict(credentials or {})
        self.instance = mastodon_instance({**self.credentials, **({"instance": instance} if instance else {})})
        self.base_url = f"https://{self.instance}"
        self.access_token = _text(self.credentials.get("access_token"))
        if not self.access_token:
            raise PublisherError("Mastodon requires an OAuth access token.")

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "User-Agent": "MirrorTalkPublisher/1.0 (https://mirrortalkpodcast.com)",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: Optional[Any] = None,
        files: Optional[Any] = None,
        timeout: int = 60,
    ) -> Any:
        try:
            response = requests.request(
                method,
                f"{self.base_url}{path}",
                headers=self._headers(),
                data=data,
                files=files,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise PublisherError("Mastodon could not be reached.") from exc
        if response.status_code in {401, 403}:
            raise PublisherError("Mastodon authorization expired; reconnect Mastodon in Social Studio.")
        if not response.ok:
            detail = _response_detail(response, ("error_description", "error", "message"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Mastodon rejected the request (HTTP {response.status_code}){suffix}.")
        try:
            return response.json() or {}
        except ValueError as exc:
            raise PublisherError("Mastodon returned an unreadable response.") from exc

    def verify(self) -> Dict[str, Any]:
        data = self._request("GET", "/api/v1/accounts/verify_credentials")
        username = _text(data.get("username")) or _text(data.get("acct"))
        if not username:
            raise PublisherError("Mastodon did not return the connected account.")
        return {
            "id": _text(data.get("id")),
            "username": username,
            "acct": _text(data.get("acct")) or f"{username}@{self.instance}",
            "display_name": _text(data.get("display_name")),
            "url": _text(data.get("url")) or f"{self.base_url}/@{username}",
            "instance": self.instance,
        }

    def _upload_media(self, image: bytes, alt_text: str = "") -> str:
        try:
            response = requests.post(
                f"{self.base_url}/api/v2/media",
                headers=self._headers(),
                data={"description": plain_line(alt_text)[:1500]},
                files={"file": ("mirror-talk.png", image, "image/png")},
                timeout=120,
            )
        except requests.RequestException as exc:
            raise PublisherError("Mastodon could not be reached.") from exc
        if response.status_code in {401, 403}:
            raise PublisherError("Mastodon authorization expired; reconnect Mastodon in Social Studio.")
        if not response.ok:
            detail = _response_detail(response, ("error_description", "error", "message"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Mastodon rejected the image (HTTP {response.status_code}){suffix}.")
        payload = response.json() or {}
        media_id = _text(payload.get("id"))
        if not media_id:
            raise PublisherError("Mastodon did not return a media id.")
        for _ in range(5):
            if response.status_code != 202:
                break
            time.sleep(1)
            try:
                poll = requests.get(
                    f"{self.base_url}/api/v1/media/{media_id}",
                    headers=self._headers(),
                    timeout=30,
                )
            except requests.RequestException as exc:
                raise PublisherError("Mastodon could not be reached.") from exc
            if poll.ok:
                response = poll
                if poll.status_code == 200:
                    break
        return media_id

    def publish_images(
        self,
        *,
        text: str,
        images: Optional[list[bytes]] = None,
        alt_texts: Optional[list[str]] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        media = [bytes(item) for item in (images or []) if item][:4]
        body = clean_post_text(text)
        if not body and not media:
            raise PublisherError("A Mastodon post needs text or an image.")
        media_ids = [
            self._upload_media(image, alt_texts[index] if alt_texts and index < len(alt_texts) else "")
            for index, image in enumerate(media)
        ]
        data: Dict[str, Any] = {"status": body[:500]}
        if media_ids:
            data["media_ids[]"] = media_ids
        status = self._request("POST", "/api/v1/statuses", data=data)
        status_id = _text(status.get("id"))
        if not status_id:
            raise PublisherError("Mastodon did not return a post id.")
        permalink = _text(status.get("url")) or _text(status.get("uri"))
        if not permalink:
            account = status.get("account") if isinstance(status.get("account"), dict) else {}
            username = _text(account.get("username")) or _text(self.credentials.get("username"))
            if username:
                permalink = f"{self.base_url}/@{username}/{status_id}"
        return {
            "provider": "mastodon",
            "provider_post_id": status_id,
            "provider_permalink": permalink,
        }


# ---- Reddit ---------------------------------------------------------------

REDDIT_AUTH_URL = "https://www.reddit.com/api/v1/authorize"
REDDIT_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
REDDIT_SCOPES = "identity submit read"
REDDIT_USER_AGENT = "MirrorTalkPublisher/1.0 (https://mirrortalkpodcast.com)"


class RedditOAuth:
    """Reddit OAuth 2.0 authorization-code flow with refresh tokens."""

    def __init__(self, app: Dict[str, str]):
        self.client_id = _text(app.get("client_id"))
        self.client_secret = _text(app.get("client_secret"))
        if not self.client_id or not self.client_secret:
            raise PublisherError("Reddit app credentials are not configured.")

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode(
            {
                "client_id": self.client_id,
                "response_type": "code",
                "state": state,
                "redirect_uri": redirect_uri,
                "duration": "permanent",
                "scope": REDDIT_SCOPES,
            },
            quote_via=quote,
        )
        return f"{REDDIT_AUTH_URL}?{query}"

    def _token(self, data: Dict[str, str]) -> Dict[str, Any]:
        try:
            response = requests.post(
                REDDIT_TOKEN_URL,
                auth=(self.client_id, self.client_secret),
                data=data,
                headers={"User-Agent": REDDIT_USER_AGENT, "Accept": "application/json"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Reddit could not be reached.") from exc
        if not response.ok:
            detail = _response_detail(response, ("error_description", "error", "message"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Reddit rejected the authorization (HTTP {response.status_code}){suffix}.")
        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Reddit returned an unreadable response.") from exc
        token = _text(payload.get("access_token"))
        if not token:
            raise PublisherError("Reddit did not return an access token.")
        expires_in = int(payload.get("expires_in") or 3600)
        result = {
            "access_token": token,
            "refresh_token": _text(payload.get("refresh_token")),
            "scope": _text(payload.get("scope")),
            "token_type": _text(payload.get("token_type")) or "bearer",
            "expires_at": time.time() + max(60, expires_in) - 60,
        }
        return result

    def exchange(self, code: str, redirect_uri: str) -> Dict[str, Any]:
        return self._token({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        })

    def refresh(self, refresh_token: str) -> Dict[str, Any]:
        result = self._token({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        })
        if not result.get("refresh_token"):
            result["refresh_token"] = refresh_token
        return result


class RedditPublisher:
    """Submit text/link posts to Reddit with an OAuth access token."""

    platform = "reddit"

    def __init__(
        self,
        credentials: Dict[str, Any],
        *,
        app: Optional[Dict[str, str]] = None,
        save_credentials: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.credentials = dict(credentials or {})
        self.app = app
        self.save_credentials = save_credentials
        self.access_token = _text(self.credentials.get("access_token"))
        self.refresh_token = _text(self.credentials.get("refresh_token"))
        self.expires_at = float(self.credentials.get("expires_at") or 0)
        raw_cookie = _text(
            self.credentials.get("session_cookie")
            or self.credentials.get("cookie")
        )
        self.cookie_header = raw_cookie if "=" in raw_cookie else ""
        self.modhash = _text(self.credentials.get("uh"))
        self.user_agent = _text(self.credentials.get("user_agent")) or REDDIT_USER_AGENT
        if not self.access_token and not self.cookie_header and not (self.refresh_token and self.app):
            raise PublisherError("Reddit requires an OAuth access token or a session cookie.")

    def _headers(self) -> Dict[str, str]:
        if self.access_token:
            return {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json",
                "User-Agent": REDDIT_USER_AGENT,
            }
        return {
            "Cookie": self.cookie_header,
            "Accept": "application/json",
            "User-Agent": self.user_agent,
            "Origin": "https://old.reddit.com",
            "Referer": "https://old.reddit.com/",
        }

    def _apply_tokens(self, tokens: Dict[str, Any]) -> None:
        self.access_token = _text(tokens.get("access_token")) or self.access_token
        refresh = _text(tokens.get("refresh_token"))
        if refresh:
            self.refresh_token = refresh
        if tokens.get("expires_at"):
            self.expires_at = float(tokens["expires_at"])
        self.credentials.update({
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
        })
        if tokens.get("scope"):
            self.credentials["scope"] = _text(tokens.get("scope"))
        if self.save_credentials:
            try:
                self.save_credentials(dict(self.credentials))
            except Exception:
                pass

    def _refresh(self) -> None:
        if not self.app or not self.refresh_token:
            raise PublisherError("Reddit authorization expired; reconnect Reddit in Social Studio.")
        tokens = RedditOAuth(self.app).refresh(self.refresh_token)
        self._apply_tokens(tokens)

    def _ensure_token(self) -> None:
        if self.access_token and (not self.expires_at or self.expires_at > time.time() + 60):
            return
        self._refresh()

    def _request(
        self,
        method: str,
        url: str,
        *,
        data: Optional[Any] = None,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        timeout: int = 60,
    ) -> Any:
        response: Optional[Any] = None
        for attempt in range(2):
            if self.access_token:
                self._ensure_token()
            try:
                if self.access_token:
                    response = requests.request(
                        method,
                        url,
                        headers=self._headers(),
                        data=data,
                        params=params,
                        json=json_body,
                        timeout=timeout,
                    )
                else:
                    response = curl_requests.request(
                        method,
                        url,
                        headers=self._headers(),
                        data=data,
                        params=params,
                        json=json_body,
                        timeout=timeout,
                        impersonate="chrome",
                    )
            except (requests.RequestException, curl_requests.RequestsError) as exc:
                raise PublisherError("Reddit could not be reached.") from exc
            if response.status_code == 401 and attempt == 0 and self.refresh_token and self.app:
                self._refresh()
                continue
            break
        assert response is not None
        if response.status_code == 401:
            raise PublisherError("Reddit authorization expired; reconnect Reddit in Social Studio.")
        if not self.access_token and response.status_code == 403:
            raise PublisherError("Reddit session cookie was rejected; reconnect Reddit in Social Studio.")
        if not response.ok:
            detail = _response_detail(response, ("message", "error", "reason"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Reddit rejected the request (HTTP {response.status_code}){suffix}.")
        try:
            return response.json() or {}
        except ValueError as exc:
            raise PublisherError("Reddit returned an unreadable response.") from exc

    def verify(self) -> Dict[str, Any]:
        if not self.access_token and self.cookie_header:
            try:
                response = curl_requests.get(
                    "https://old.reddit.com/prefs/apps",
                    headers=self._headers(),
                    timeout=30,
                    impersonate="chrome",
                )
            except curl_requests.RequestsError as exc:
                raise PublisherError("Reddit could not be reached.") from exc
            if response.status_code in {401, 403} or not response.ok:
                raise PublisherError("Reddit session cookie was rejected; reconnect Reddit in Social Studio.")
            html = response.text or ""
            import re as _re

            modhash_match = _re.search(r'name="uh"[^>]*value="([^"]+)"', html) or _re.search(r'value="([^"]+)"[^>]*name="uh"', html)
            user_match = _re.search(r'<span class="user"><a href="[^"]*/user/([^/"]+)/?"', html)
            username = _text(user_match.group(1)) if user_match else ""
            modhash = _text(modhash_match.group(1)) if modhash_match else ""
            if not username or not modhash:
                raise PublisherError("Reddit session cookie was rejected; reconnect Reddit in Social Studio.")
            self.modhash = modhash
            self.credentials["uh"] = modhash
            self.credentials["username"] = username
            return {
                "id": username,
                "username": username,
                "modhash": modhash,
                "link_karma": 0,
                "comment_karma": 0,
            }
        data = self._request("GET", "https://oauth.reddit.com/api/v1/me")
        username = _text(data.get("name"))
        if not username:
            raise PublisherError("Reddit did not return the connected account.")
        return {
            "id": _text(data.get("id")),
            "username": username,
            "link_karma": int(data.get("link_karma") or 0),
            "comment_karma": int(data.get("comment_karma") or 0),
        }

    def publish_images(
        self,
        *,
        text: str,
        images: Optional[list[bytes]] = None,
        alt_texts: Optional[list[str]] = None,
        title: str = "",
        link_url: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        body = clean_post_text(text)
        if not body:
            raise PublisherError("A Reddit caption is required.")
        username = _text(self.credentials.get("username"))
        cookie_mode = bool(self.cookie_header and not self.access_token)
        if not username or (cookie_mode and not self.modhash):
            profile = self.verify()
            username = _text(profile.get("username"))
            self.credentials["username"] = username
            if cookie_mode:
                self.modhash = _text(profile.get("modhash")) or self.modhash
        subreddit = (
            _text(self.credentials.get("subreddit"))
            or _text(os.environ.get("MIRROR_TALK_REDDIT_SUBREDDIT"))
            or f"u_{username}"
        )
        post_title = plain_line(title) or body.split("\n", 1)[0] or "Mirror Talk"
        post_title = post_title[:300]
        payload: Dict[str, Any] = {
            "sr": subreddit,
            "title": post_title,
            "api_type": "json",
            "resubmit": "false",
        }
        if body:
            payload.update({"kind": "self", "text": body[:40000]})
        elif link_url:
            payload.update({"kind": "link", "url": link_url})
        else:
            raise PublisherError("A Reddit post needs text or a link.")
        if cookie_mode:
            if not self.modhash:
                raise PublisherError("Reddit session cookie was rejected; reconnect Reddit in Social Studio.")
            payload["uh"] = self.modhash
        response = self._request(
            "POST",
            "https://old.reddit.com/api/submit" if cookie_mode else "https://oauth.reddit.com/api/submit",
            data=payload,
        )
        result = response.get("json") if isinstance(response.get("json"), dict) else {}
        errors = result.get("errors") or []
        if errors:
            detail = ""
            if isinstance(errors, list) and errors:
                parts = [str(item) for item in errors[0] if item is not None] if isinstance(errors[0], list) else [str(errors[0])]
                detail = " ".join(part for part in parts if part)[:200]
            raise PublisherError(f"Reddit rejected the post: {detail or 'unknown error'}.")
        post = result.get("data") if isinstance(result.get("data"), dict) else {}
        post_id = _text(post.get("id")) or _text(post.get("name"))
        if not post_id:
            raise PublisherError("Reddit did not return a post id.")
        permalink = _text(post.get("url"))
        if permalink.startswith("/"):
            permalink = f"https://www.reddit.com{permalink}"
        return {
            "provider": "reddit",
            "provider_post_id": post_id,
            "provider_permalink": permalink,
        }


# ---- Telegram -------------------------------------------------------------

class TelegramPublisher:
    """Publish photo albums to a Telegram chat or channel through the Bot API."""

    platform = "telegram"

    def __init__(self, credentials: Dict[str, Any]):
        self.credentials = dict(credentials or {})
        self.bot_token = _text(self.credentials.get("bot_token"))
        self.chat_id = _text(self.credentials.get("chat_id"))
        if not self.bot_token:
            raise PublisherError("A Telegram bot token is required.")
        if not self.chat_id:
            raise PublisherError("A Telegram chat ID or @channel username is required.")
        self.base_url = f"https://api.telegram.org/bot{self.bot_token}"

    def _request(self, method: str, *, data: Any = None, files: Any = None, timeout: int = 60) -> Dict[str, Any]:
        try:
            if method == "getMe":
                response = requests.get(f"{self.base_url}/{method}", timeout=30)
            else:
                response = requests.post(
                    f"{self.base_url}/{method}",
                    data=data,
                    files=files,
                    timeout=timeout,
                )
        except requests.RequestException as exc:
            raise PublisherError("Telegram could not be reached.") from exc
        try:
            payload = response.json() or {}
        except ValueError:
            payload = {}
        if not response.ok or not payload.get("ok"):
            detail = _text(payload.get("description") or payload.get("error_code") or f"HTTP {response.status_code}")
            raise PublisherError(f"Telegram rejected the request: {detail[:160]}.")
        return payload

    def verify(self) -> Dict[str, Any]:
        me = self._request("getMe").get("result") or {}
        bot_username = _text(me.get("username"))
        chat_payload = self._request("getChat", data={"chat_id": self.chat_id})
        chat_data = chat_payload.get("result") or {}
        chat_username = _text(chat_data.get("username"))
        chat_title = _text(chat_data.get("title")) or chat_username or self.chat_id
        self.credentials["chat_username"] = chat_username
        return {
            "id": _text(chat_data.get("id")),
            "username": chat_username or chat_title,
            "chat_title": chat_title,
            "chat_username": chat_username,
            "bot_username": bot_username,
        }

    def publish_images(
        self,
        *,
        text: str,
        images: Optional[list[bytes]] = None,
        alt_texts: Optional[list[str]] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        body = clean_post_text(text)[:1024]
        media = [bytes(item) for item in (images or []) if item][:10]
        if not media:
            response = self._request(
                "sendMessage",
                data={"chat_id": self.chat_id, "text": body, "disable_web_page_preview": "false"},
            )
            message = response.get("result") or {}
            message_id = _text(message.get("message_id"))
            if not message_id:
                raise PublisherError("Telegram did not return a message id.")
        elif len(media) == 1:
            response = self._request(
                "sendPhoto",
                data={"chat_id": self.chat_id, "caption": body},
                files={"photo": ("mirror-talk.png", media[0], "image/png")},
            )
            message = response.get("result") or {}
            message_id = _text(message.get("message_id"))
            if not message_id:
                raise PublisherError("Telegram did not return a message id.")
        else:
            media_payload = []
            for index, _image in enumerate(media):
                item: Dict[str, Any] = {
                    "type": "photo",
                    "media": f"attach://file{index}",
                }
                if index == 0 and body:
                    item["caption"] = body
                media_payload.append(item)
            files = {
                f"file{index}": (f"mirror-talk-{index + 1}.png", image, "image/png")
                for index, image in enumerate(media)
            }
            response = self._request(
                "sendMediaGroup",
                data={"chat_id": self.chat_id, "media": json.dumps(media_payload)},
                files=files,
            )
            messages = response.get("result") or []
            message = messages[0] if isinstance(messages, list) and messages else {}
            message_id = _text(message.get("message_id"))
            if not message_id:
                raise PublisherError("Telegram did not return a message id.")
        chat_username = _text(self.credentials.get("chat_username"))
        if not chat_username:
            chat = self.chat_id.lstrip("@")
            if chat and not chat.startswith("-"):
                chat_username = chat
        if chat_username:
            permalink = f"https://t.me/{chat_username}/{message_id}"
        elif self.chat_id.startswith("-100"):
            permalink = f"https://t.me/c/{self.chat_id[4:]}/{message_id}"
        else:
            permalink = ""
        return {
            "provider": "telegram",
            "provider_post_id": message_id,
            "provider_permalink": permalink,
        }


# ---- Discord --------------------------------------------------------------

class DiscordPublisher:
    """Publish image announcements through a Discord channel webhook."""

    platform = "discord"

    def __init__(self, credentials: Dict[str, Any]):
        self.credentials = dict(credentials or {})
        self.webhook_url = _text(self.credentials.get("webhook_url"))
        if not self.webhook_url or "/api/webhooks/" not in self.webhook_url or not self.webhook_url.startswith("https://"):
            raise PublisherError("A Discord channel webhook URL is required.")

    def verify(self) -> Dict[str, Any]:
        try:
            response = requests.get(
                self.webhook_url,
                headers={"Accept": "application/json", "User-Agent": "MirrorTalkPublisher/1.0"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Discord could not be reached.") from exc
        if response.status_code in {401, 403, 404}:
            raise PublisherError("Discord rejected the webhook; reconnect Discord in Social Studio.")
        if not response.ok:
            raise PublisherError(f"Discord rejected the webhook (HTTP {response.status_code}).")
        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Discord returned an unreadable response.") from exc
        name = _text(payload.get("name")) or f"Webhook {_text(payload.get('id'))}".strip()
        return {
            "id": _text(payload.get("id")),
            "username": name,
            "name": name,
            "guild_id": _text(payload.get("guild_id")),
            "channel_id": _text(payload.get("channel_id")),
        }

    def publish_images(
        self,
        *,
        text: str,
        images: Optional[list[bytes]] = None,
        alt_texts: Optional[list[str]] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        body = clean_post_text(text)[:2000]
        media = [bytes(item) for item in (images or []) if item][:10]
        if not body and not media:
            raise PublisherError("A Discord post needs text or an image.")
        payload: Dict[str, Any] = {"content": body}
        if media:
            payload["attachments"] = [
                {
                    "id": index,
                    "description": plain_line(alt_texts[index] if alt_texts and index < len(alt_texts) else "")[:1024],
                }
                for index in range(len(media))
            ]
        files = [
            (f"files[{index}]", (f"mirror-talk-{index + 1}.png", image, "image/png"))
            for index, image in enumerate(media)
        ]
        data = {"payload_json": json.dumps(payload, ensure_ascii=False)}
        try:
            response = requests.post(
                self.webhook_url,
                params={"wait": "true"},
                data=data,
                files=files or None,
                timeout=120,
            )
        except requests.RequestException as exc:
            raise PublisherError("Discord could not be reached.") from exc
        if response.status_code in {401, 403, 404}:
            raise PublisherError("Discord rejected the webhook; reconnect Discord in Social Studio.")
        if not response.ok:
            detail = _response_detail(response, ("message", "error", "code"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Discord rejected the request (HTTP {response.status_code}){suffix}.")
        try:
            result = response.json() or {}
        except ValueError:
            result = {}
        message_id = _text(result.get("id"))
        if not message_id:
            raise PublisherError("Discord did not return a message id.")
        guild_id = _text(result.get("guild_id")) or _text(self.credentials.get("guild_id"))
        channel_id = _text(result.get("channel_id")) or _text(self.credentials.get("channel_id"))
        permalink = (
            f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"
            if guild_id and channel_id else ""
        )
        return {
            "provider": "discord",
            "provider_post_id": message_id,
            "provider_permalink": permalink,
        }


# ---- Medium ---------------------------------------------------------------

MEDIUM_GRAPHQL_URL = "https://medium.com/_/graphql"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
)


class MediumPublisher:
    """Publish a story to Medium using the authenticated web GraphQL flow."""

    platform = "medium"

    def __init__(self, credentials: Dict[str, Any]):
        self.credentials = dict(credentials or {})
        raw = _text(
            self.credentials.get("session_cookie")
            or self.credentials.get("cookie")
            or self.credentials.get("sid")
        )
        values = _parse_cookie_values(raw)
        self.sid = _text(self.credentials.get("sid")) or values.get("sid") or (
            raw if raw and "=" not in raw and ";" not in raw else ""
        )
        self.xsrf = _text(self.credentials.get("xsrf")) or values.get("xsrf") or values.get("x-xsrf-token") or ""
        self.cookie_header = raw if ("=" in raw and self.sid) else f"sid={self.sid}"
        self.user_agent = _text(self.credentials.get("user_agent")) or BROWSER_USER_AGENT
        if not self.sid:
            raise PublisherError("A Medium session cookie is required.")

    def _headers(self, *, operation: str = "") -> Dict[str, str]:
        headers = {
            "Cookie": self.cookie_header,
            "Accept": "application/json",
            "Accept-Language": "en-GB,en;q=0.9",
            "Origin": "https://medium.com",
            "Referer": "https://medium.com/",
            "User-Agent": self.user_agent,
        }
        if operation:
            headers["graphql-operation"] = operation
        if self.xsrf:
            headers["x-xsrf-token"] = self.xsrf
        return headers

    @staticmethod
    def _is_cloudflare_challenge(response: requests.Response) -> bool:
        if response.status_code != 403:
            return False
        headers = getattr(response, "headers", None) or {}
        mitigated = ""
        for key, value in headers.items():
            if str(key).lower() == "cf-mitigated":
                mitigated = str(value)
                break
        if mitigated.strip().lower() == "challenge":
            return True
        text = (getattr(response, "text", "") or "")[:2000].lower()
        return "just a moment" in text or "challenge-platform" in text or "cf-chl" in text

    def _post(
        self,
        url: str,
        *,
        headers: Dict[str, str],
        json_body: Dict[str, Any],
        timeout: int = 60,
        attempts: int = 6,
    ) -> requests.Response:
        response: Optional[requests.Response] = None
        for attempt in range(max(1, attempts)):
            try:
                response = requests.post(url, headers=headers, json=json_body, timeout=timeout)
            except requests.RequestException as exc:
                raise PublisherError("Medium could not be reached.") from exc
            if not self._is_cloudflare_challenge(response) or attempt >= attempts - 1:
                return response
            time.sleep(min(4.0, 0.8 * (attempt + 1)))
        assert response is not None
        return response

    def _gql(self, *, operation: str, query: str, variables: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        response = self._post(
            MEDIUM_GRAPHQL_URL,
            headers={**self._headers(operation=operation), "Content-Type": "application/json"},
            json_body={"operationName": operation, "query": query, "variables": variables or {}},
        )
        if response.status_code in {401, 403}:
            raise PublisherError("Medium session cookie was rejected; reconnect Medium in Social Studio.")
        if not response.ok:
            detail = _response_detail(response, ("message", "error"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Medium rejected the request (HTTP {response.status_code}){suffix}.")
        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Medium returned an unreadable response.") from exc
        errors = payload.get("errors") or []
        if errors:
            first = errors[0] if isinstance(errors[0], dict) else {}
            detail = _text(first.get("message") or first.get("error"))[:200]
            if "authentication" in detail.casefold() or "unauthorized" in detail.casefold():
                raise PublisherError("Medium session cookie was rejected; reconnect Medium in Social Studio.")
            raise PublisherError(f"Medium rejected the request: {detail or 'GraphQL error'}.")
        return payload.get("data") or {}

    def verify(self) -> Dict[str, Any]:
        data = self._gql(
            operation="Viewer",
            query="""
            query Viewer {
              viewer {
                id
                username
                name
                bio
              }
            }
            """,
        )
        viewer = data.get("viewer") or {}
        username = _text(viewer.get("username"))
        if not _text(viewer.get("id")) or not username:
            raise PublisherError("Medium session cookie was rejected; reconnect Medium in Social Studio.")
        return {
            "id": _text(viewer.get("id")),
            "username": username,
            "name": _text(viewer.get("name")),
        }

    def _create_draft(self) -> str:
        data = self._gql(
            operation="CreatePostMutation",
            query="""
            mutation CreatePostMutation($input: CreatePostInput!) {
              createPost(input: $input) {
                id
                mediumUrl
                title
              }
            }
            """,
            variables={"input": {}},
        )
        post_id = _text((data.get("createPost") or {}).get("id"))
        if not post_id:
            raise PublisherError("Medium did not return a draft id.")
        return post_id

    def _update_draft(self, post_id: str, *, title: str, body: str) -> None:
        deltas: list[Dict[str, Any]] = []
        index = 0
        if title:
            deltas.append({
                "type": 1,
                "index": index,
                "paragraph": {"type": 3, "text": title, "markups": []},
            })
            index += 1
        lines = [line.strip() for line in body.split("\n") if line.strip()]
        if not lines and title:
            lines = [title]
        for line in lines:
            deltas.append({
                "type": 1,
                "index": index,
                "paragraph": {"type": 1, "text": line, "markups": []},
            })
            index += 1
        headers = {
            **self._headers(),
            "Content-Type": "application/json",
            "Referer": f"https://medium.com/p/{post_id}/edit",
        }
        response = self._post(
            f"https://medium.com/p/{post_id}/deltas",
            headers=headers,
            json_body={"baseRev": -1, "rev": 0, "deltas": deltas},
        )
        if response.status_code in {401, 403}:
            raise PublisherError("Medium session cookie was rejected; reconnect Medium in Social Studio.")
        text = response.text or ""
        if text.startswith("])}"):
            text = text.split("\n", 1)[-1] if "\n" in text else text[16:]
        try:
            payload = json.loads(text) if text else {}
        except ValueError:
            payload = {}
        if not response.ok or (isinstance(payload, dict) and payload.get("success") is False):
            detail = _response_detail(response, ("message", "error"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Medium rejected the draft (HTTP {response.status_code}){suffix}.")

    def _publish_draft(self, post_id: str) -> Dict[str, Any]:
        data = self._gql(
            operation="PublishPostMutation",
            query="""
            mutation PublishPostMutation($postId: ID!) {
              publishPost(postId: $postId) {
                id
                mediumUrl
                title
                latestPublishedAt
              }
            }
            """,
            variables={"postId": post_id},
        )
        return data.get("publishPost") or {}

    def publish_images(
        self,
        *,
        text: str,
        images: Optional[list[bytes]] = None,
        alt_texts: Optional[list[str]] = None,
        title: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        clean = clean_post_text(text)
        lines = clean.split("\n", 1)
        post_title = plain_line(title) or (lines[0].strip() if lines and lines[0].strip() else "Mirror Talk")
        body = clean
        if lines and lines[0].strip() == post_title and len(lines) > 1:
            body = lines[1].strip()
        post_id = self._create_draft()
        self._update_draft(post_id, title=post_title[:200], body=body)
        published = self._publish_draft(post_id)
        permalink = _text(published.get("mediumUrl")) or f"https://medium.com/p/{post_id}"
        return {
            "provider": "medium",
            "provider_post_id": _text(published.get("id")) or post_id,
            "provider_permalink": permalink,
        }


# ---- Substack -------------------------------------------------------------

SUBSTACK_USER_AGENT = BROWSER_USER_AGENT


class SubstackPublisher:
    """Publish a web-only Substack post through the authenticated web API."""

    platform = "substack"

    def __init__(self, credentials: Dict[str, Any]):
        self.credentials = dict(credentials or {})
        raw_cookie = _text(
            self.credentials.get("session_cookie")
            or self.credentials.get("cookie")
            or self.credentials.get("sid")
        )
        self.cookie_header = _cookie_header(raw_cookie, single_name="substack.sid")
        if not self.cookie_header:
            raise PublisherError("A Substack session cookie is required.")
        self.user_agent = _text(self.credentials.get("user_agent")) or BROWSER_USER_AGENT
        publication = (
            _text(self.credentials.get("publication"))
            .replace("https://", "")
            .replace("http://", "")
            .split(".substack.com")[0]
            .strip("/")
            .lower()
        )
        self.publication = publication
        self.user_id = _text(self.credentials.get("user_id"))
        self.publication_user_id = _text(self.credentials.get("publication_user_id"))

    def _headers(self, *, json_body: bool = False, referer: str = "") -> Dict[str, str]:
        headers = {
            "Cookie": self.cookie_header,
            "User-Agent": self.user_agent,
            "Accept": "application/json",
            "Origin": "https://substack.com",
            "Referer": referer or "https://substack.com/",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
        files: Optional[Any] = None,
        timeout: int = 60,
    ) -> Dict[str, Any]:
        try:
            response = requests.request(
                method,
                url,
                headers=self._headers(json_body=json_body is not None, referer=f"https://{self.publication}.substack.com/"),
                json=json_body,
                files=files,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise PublisherError("Substack could not be reached.") from exc
        if response.status_code in {401, 403}:
            if response.status_code == 403:
                try:
                    payload = response.json() or {}
                except ValueError:
                    payload = {}
                if isinstance(payload, dict) and _text(payload.get("type")) == "reauthentication_required":
                    raise PublisherError(
                        "Substack requires a fresh identity confirmation before publishing; "
                        "complete the authenticator check and try again."
                    )
            raise PublisherError("Substack session cookie was rejected; reconnect Substack in Social Studio.")
        if not response.ok:
            detail = _response_detail(response, ("error", "message", "detail"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Substack rejected the request (HTTP {response.status_code}){suffix}.")
        if response.status_code == 204 or not (response.content or b"").strip():
            return {}
        try:
            return response.json() or {}
        except ValueError:
            return {}

    def verify(self) -> Dict[str, Any]:
        try:
            response = requests.get(
                "https://substack.com/api/v1/user/profile/self",
                headers=self._headers(),
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Substack could not be reached.") from exc
        if response.status_code in {401, 403}:
            raise PublisherError("Substack session cookie was rejected; reconnect Substack in Social Studio.")
        if not response.ok:
            raise PublisherError(f"Substack rejected the session check (HTTP {response.status_code}).")
        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Substack returned an unreadable response.") from exc
        publications = [
            item for item in (payload.get("publicationUsers") or [])
            if isinstance(item, dict) and isinstance(item.get("publication"), dict)
        ]
        selected = None
        if self.publication:
            selected = next(
                (
                    item for item in publications
                    if _text((item.get("publication") or {}).get("subdomain")).lower() == self.publication
                ),
                None,
            )
            if selected is None:
                raise PublisherError(f"Substack publication '{self.publication}' is not available for this account.")
        else:
            selected = next(
                (item for item in publications if item.get("is_primary")),
                publications[0] if publications else None,
            )
            if selected is not None:
                self.publication = _text((selected.get("publication") or {}).get("subdomain")).lower()
        username = _text(payload.get("handle")) or _text(payload.get("name")) or _text(payload.get("id"))
        if not username:
            raise PublisherError("Substack did not return the connected account.")
        if not self.publication and selected:
            self.publication = _text((selected.get("publication") or {}).get("subdomain")).lower()
        if self.publication:
            self.credentials["publication"] = self.publication
        self.user_id = _text(payload.get("id")) or self.user_id
        self.publication_user_id = _text((selected or {}).get("id")) or self.publication_user_id
        if self.user_id:
            self.credentials["user_id"] = self.user_id
        if self.publication_user_id:
            self.credentials["publication_user_id"] = self.publication_user_id
        return {
            "id": self.user_id,
            "username": username,
            "publication": self.publication,
            "publication_name": _text(((selected or {}).get("publication") or {}).get("name")),
            "publication_user_id": self.publication_user_id,
        }

    def verify_publish_access(self) -> Dict[str, Any]:
        """Confirm the session is allowed to publish, not just read/create drafts.

        Substack can accept a cookie for profile checks while challenging the
        publish endpoint with reauthentication_required. Probing a nonexistent
        draft id is side-effect free and catches that state before saving.
        """
        if not self.publication:
            raise PublisherError("Substack publication subdomain is missing; reconnect Substack in Social Studio.")
        url = f"https://{self.publication}.substack.com/api/v1/drafts/0/publish"
        try:
            response = requests.post(
                url,
                headers=self._headers(
                    json_body=True,
                    referer=f"https://{self.publication}.substack.com/publish/post",
                ),
                json={"send": False, "share_automatically": False},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Substack could not be reached.") from exc
        if response.status_code in {401, 403}:
            try:
                payload = response.json() or {}
            except ValueError:
                payload = {}
            if response.status_code == 403 and isinstance(payload, dict) and _text(payload.get("type")) == "reauthentication_required":
                raise SubstackReauthenticationRequired(
                    "Substack requires a one-time confirmation code before publishing."
                )
            raise PublisherError(
                "Substack rejected publishing for this session; reconnect after signing in again."
            )
        return {"publish_access": True, "status": response.status_code}

    def _update_cookie_from_response(self, response: Any) -> None:
        """Carry forward any session cookie rotation returned by Substack."""
        cookies = getattr(response, "cookies", None)
        if not cookies:
            return
        try:
            items = list(cookies.items())
        except Exception:
            items = []
        if not items:
            return
        existing: Dict[str, str] = {}
        for part in str(self.cookie_header or "").split(";"):
            if "=" in part:
                name, value = part.split("=", 1)
                existing[name.strip()] = value.strip()
        changed = False
        for name, value in items:
            if str(name or "").strip() and value is not None:
                existing[str(name).strip()] = str(value)
                changed = True
        if not changed:
            return
        merged = "; ".join(f"{name}={value}" for name, value in existing.items())
        self.cookie_header = merged
        self.credentials["session_cookie"] = merged

    def start_reauthentication(self) -> Dict[str, Any]:
        """Start Substack's one-time 'Confirm it's you' security step-up."""
        if not self.publication:
            raise PublisherError("Substack publication subdomain is missing; reconnect Substack in Social Studio.")
        base = f"https://{self.publication}.substack.com"
        try:
            response = requests.post(
                f"{base}/api/v1/reauthenticate/start",
                headers=self._headers(json_body=True, referer=f"{base}/publish/post"),
                json={},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Substack could not be reached.") from exc
        self._update_cookie_from_response(response)
        if response.status_code in {401, 403}:
            raise PublisherError("Substack rejected the session while starting confirmation.")
        if not response.ok:
            raise PublisherError(f"Substack could not start confirmation (HTTP {response.status_code}).")
        try:
            payload = response.json() or {}
        except ValueError:
            payload = {}
        method = _text(payload.get("method")).lower()
        if not method:
            raise PublisherError("Substack did not return a confirmation method.")
        return {
            "method": method,
            "message": _text(payload.get("message")),
            "email": _text(payload.get("email") or payload.get("destination")),
        }

    def complete_reauthentication(self, code: str) -> Dict[str, Any]:
        """Complete Substack's security step-up and keep any rotated session cookie."""
        if not self.publication:
            raise PublisherError("Substack publication subdomain is missing; reconnect Substack in Social Studio.")
        clean_code = _text(code)
        if not clean_code:
            raise PublisherError("Enter the confirmation code Substack sent you.")
        base = f"https://{self.publication}.substack.com"
        try:
            response = requests.post(
                f"{base}/api/v1/reauthenticate/complete",
                headers=self._headers(json_body=True, referer=f"{base}/publish/post"),
                json={"code": clean_code},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Substack could not be reached.") from exc
        self._update_cookie_from_response(response)
        if response.status_code in {400, 401, 403}:
            raise PublisherError(
                "Substack did not accept that confirmation code. Request a new code and try again."
            )
        if not response.ok:
            raise PublisherError(f"Substack rejected the confirmation (HTTP {response.status_code}).")
        try:
            payload = response.json() or {}
        except ValueError:
            payload = {}
        return payload if isinstance(payload, dict) else {}

    def _image_url(self, image: bytes, alt_text: str) -> str:
        if not self.publication:
            return ""
        mime = "image/png"
        if image[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        elif image[:4] == b"RIFF" and image[8:12] == b"WEBP":
            mime = "image/webp"
        elif image[:6] in {b"GIF87a", b"GIF89a"}:
            mime = "image/gif"
        data_uri = f"data:{mime};base64," + base64.b64encode(image).decode("ascii")
        try:
            response = requests.post(
                f"https://{self.publication}.substack.com/api/v1/image",
                headers=self._headers(json_body=True, referer=f"https://{self.publication}.substack.com/publish/post"),
                json={"image": data_uri},
                timeout=90,
            )
            if not response.ok:
                return ""
            payload = response.json() or {}
            return _text(payload.get("url"))
        except (requests.RequestException, ValueError):
            return ""

    @staticmethod
    def _inline_nodes(text: str) -> list[Dict[str, Any]]:
        value = plain_line(text)
        if not value:
            return []
        nodes: list[Dict[str, Any]] = []
        pattern = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
        cursor = 0
        for match in pattern.finditer(value):
            before = value[cursor:match.start()]
            if before:
                nodes.append({"type": "text", "text": before})
            label = plain_line(match.group(1)) or match.group(2)
            nodes.append({
                "type": "text",
                "text": label,
                "marks": [{
                    "type": "link",
                    "attrs": {
                        "href": match.group(2),
                        "target": "_blank",
                        "rel": "noopener noreferrer nofollow",
                        "class": None,
                    },
                }],
            })
            cursor = match.end()
        tail = value[cursor:]
        if tail:
            nodes.append({"type": "text", "text": tail})
        return nodes

    @classmethod
    def _prosemirror_doc(cls, text: str) -> Dict[str, Any]:
        """Convert plain editorial text into the ProseMirror document Substack stores."""
        cleaned = clean_post_text(text, keep_paragraphs=True)
        content: list[Dict[str, Any]] = []
        paragraph: list[str] = []
        bullets: list[str] = []
        quotes: list[str] = []

        def flush_paragraph() -> None:
            if not paragraph:
                return
            nodes = cls._inline_nodes(" ".join(paragraph))
            if nodes:
                content.append({"type": "paragraph", "attrs": {"textAlign": None}, "content": nodes})
            paragraph.clear()

        def flush_bullets() -> None:
            if not bullets:
                return
            items = []
            for value in bullets:
                nodes = cls._inline_nodes(value)
                if not nodes:
                    continue
                items.append({
                    "type": "listItem",
                    "content": [{"type": "paragraph", "attrs": {"textAlign": None}, "content": nodes}],
                })
            if items:
                content.append({"type": "bulletList", "content": items})
            bullets.clear()

        def flush_quotes() -> None:
            if not quotes:
                return
            paragraphs = []
            for value in quotes:
                nodes = cls._inline_nodes(value)
                if nodes:
                    paragraphs.append({"type": "paragraph", "attrs": {"textAlign": None}, "content": nodes})
            if paragraphs:
                content.append({"type": "blockquote", "content": paragraphs})
            quotes.clear()

        for raw_line in cleaned.splitlines():
            line = raw_line.strip()
            if not line:
                flush_paragraph()
                flush_bullets()
                flush_quotes()
                continue
            if line.startswith(("• ", "- ", "* ")) and not line.startswith("**"):
                flush_paragraph()
                flush_quotes()
                item = line[2:].strip()
                if item:
                    bullets.append(item)
                continue
            flush_bullets()
            if line.startswith(">"):
                flush_paragraph()
                item = line.lstrip("> ").strip()
                if item:
                    quotes.append(item)
                continue
            flush_quotes()
            if len(line) <= 80 and line.isupper() and any(character.isalpha() for character in line):
                flush_paragraph()
                nodes = cls._inline_nodes(line.title())
                if nodes:
                    content.append({
                        "type": "heading",
                        "attrs": {"textAlign": None, "level": 2},
                        "content": nodes,
                    })
                continue
            paragraph.append(line)
        flush_paragraph()
        flush_bullets()
        flush_quotes()
        if not content:
            content.append({
                "type": "paragraph",
                "attrs": {"textAlign": None},
                "content": [{"type": "text", "text": "Mirror Talk: Soulful Conversations"}],
            })
        return {"type": "doc", "content": content}

    def publish_images(
        self,
        *,
        text: str,
        images: Optional[list[bytes]] = None,
        alt_texts: Optional[list[str]] = None,
        title: str = "",
        subtitle: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        if not self.publication or not self.user_id or not self.publication_user_id:
            self.verify()
        if not self.publication:
            raise PublisherError("Substack publication subdomain is missing; reconnect Substack in Social Studio.")
        if not self.user_id or not self.publication_user_id:
            raise PublisherError("Substack author identity is missing; reconnect Substack in Social Studio.")
        try:
            draft_bylines = [{
                "id": int(self.user_id),
                "publicationUserId": int(self.publication_user_id),
            }]
        except ValueError:
            draft_bylines = [{
                "id": self.user_id,
                "publicationUserId": self.publication_user_id,
            }]
        clean = clean_post_text(text)
        lines = clean.split("\n", 1)
        post_title = plain_line(title) or (lines[0].strip() if lines and lines[0].strip() else "Mirror Talk")
        body = clean
        if lines and lines[0].strip() == post_title and len(lines) > 1:
            body = lines[1].strip()
        document = self._prosemirror_doc(body)
        media = [bytes(item) for item in (images or []) if item]
        if media:
            image_url = self._image_url(media[0], alt_texts[0] if alt_texts else "")
            if image_url:
                document["content"].insert(0, {
                    "type": "image",
                    "attrs": {
                        "src": image_url,
                        "alt": plain_line(alt_texts[0] if alt_texts else "")[:300],
                        "title": None,
                        "caption": None,
                        "width": None,
                        "height": None,
                    },
                })
        draft = self._request(
            "POST",
            f"https://{self.publication}.substack.com/api/v1/drafts",
            json_body={
                "draft_title": post_title[:200],
                "draft_subtitle": plain_line(subtitle)[:300],
                "draft_body": json.dumps(document, ensure_ascii=False, separators=(",", ":")),
                "type": "newsletter",
                "draft_bylines": draft_bylines,
                "audience": "everyone",
                "editor_v2": True,
            },
        )
        draft_id = _text(draft.get("id"))
        if not draft_id:
            raise PublisherError("Substack did not return a draft id.")
        published = self._request(
            "POST",
            f"https://{self.publication}.substack.com/api/v1/drafts/{draft_id}/publish",
            json_body={"send": False, "share_automatically": False},
        )
        combined = {**draft, **published}
        permalink = _text(
            combined.get("canonical_url")
            or combined.get("post_url")
            or combined.get("url")
        )
        if not permalink:
            slug = _text(combined.get("slug"))
            if slug:
                permalink = f"https://{self.publication}.substack.com/p/{slug}"
        if not permalink:
            permalink = f"https://{self.publication}.substack.com/publish/post/{draft_id}"
        return {
            "provider": "substack",
            "provider_post_id": draft_id,
            "provider_permalink": permalink,
        }


# ---- Flipboard ------------------------------------------------------------

class FlipboardPublisher:
    """Flip an article URL into a Flipboard magazine through the web API."""

    platform = "flipboard"

    def __init__(self, credentials: Dict[str, Any]):
        self.credentials = dict(credentials or {})
        raw_cookie = _text(
            self.credentials.get("session_cookie")
            or self.credentials.get("cookie")
            or self.credentials.get("sid")
        )
        self.cookie_header = _cookie_header(raw_cookie, single_name="sid")
        if not self.cookie_header:
            raise PublisherError("A Flipboard session cookie is required.")
        self.magazine_id = _text(self.credentials.get("magazine_id"))
        if not self.magazine_id:
            raise PublisherError("A Flipboard magazine ID is required.")
        self.user_agent = _text(self.credentials.get("user_agent")) or BROWSER_USER_AGENT
        uid = _text(self.credentials.get("userid"))
        if not uid:
            match = re.search(r"(?::|%3A)m(?::|%3A)(\d+)", self.magazine_id, flags=re.IGNORECASE)
            if match:
                uid = match.group(1)
        if not uid:
            tail = re.split(r"(?::|%3A)", self.magazine_id)[-1]
            uid = "".join(character for character in tail if character.isdigit())
        if not uid:
            raise PublisherError("Flipboard magazine ID must include the owner user id.")
        self.userid = uid
        self.magazine_userid = _text(self.credentials.get("magazine_userid")) or uid
        self.magazine_url = _text(self.credentials.get("magazine_url"))
        self._csrf = ""

    def _headers(self, *, json_body: bool = False, csrf: bool = False) -> Dict[str, str]:
        headers = {
            "Cookie": self.cookie_header,
            "Accept": "application/json",
            "User-Agent": self.user_agent,
            "Origin": "https://flipboard.com",
            "Referer": "https://flipboard.com/",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        if csrf and self._csrf:
            headers["CSRF-Token"] = self._csrf
        return headers

    def _csrf_token(self) -> str:
        try:
            response = requests.get(
                "https://flipboard.com/",
                headers={
                    "Cookie": self.cookie_header,
                    "Accept": "text/html,application/xhtml+xml",
                    "User-Agent": self.user_agent,
                    "Referer": "https://flipboard.com/",
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Flipboard could not be reached.") from exc
        if response.status_code in {401, 403}:
            raise PublisherError("Flipboard session cookie was rejected; reconnect Flipboard in Social Studio.")
        if not response.ok:
            raise PublisherError(f"Flipboard rejected the session check (HTTP {response.status_code}).")
        match = re.search(
            r"""<meta[^>]+name=["']csrf-token["'][^>]+content=["']([^"']+)["']"""
            r"""|<meta[^>]+content=["']([^"']+)["'][^>]+name=["']csrf-token["']""",
            response.text or "",
            flags=re.IGNORECASE,
        )
        token = _text((match.group(1) or match.group(2)) if match else "")
        if not token:
            raise PublisherError("Flipboard did not return a CSRF token; reconnect Flipboard in Social Studio.")
        self._csrf = token
        self.credentials["csrf_token"] = token
        return token

    def verify(self) -> Dict[str, Any]:
        try:
            response = requests.get(
                f"https://flipboard.com/api/v2/flipboard/userInfo/{self.userid}",
                params={"states": "user", "usessid": "true", "refreshFlipboard": "true"},
                headers=self._headers(),
                timeout=30,
            )
        except requests.RequestException as exc:
            raise PublisherError("Flipboard could not be reached.") from exc
        if response.status_code in {401, 403, 404}:
            raise PublisherError("Flipboard session cookie was rejected; reconnect Flipboard in Social Studio.")
        if not response.ok:
            raise PublisherError(f"Flipboard rejected the session check (HTTP {response.status_code}).")
        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Flipboard returned an unreadable response.") from exc
        username = (
            _deep_find(payload, ("username", "userName", "handle", "screenName"))
            or _text(self.credentials.get("username"))
        )
        if not username:
            raise PublisherError("Flipboard did not return the connected account.")
        self.credentials["username"] = username
        return {
            "id": self.userid,
            "username": username,
            "magazine_id": self.magazine_id,
            "magazine_url": self.magazine_url,
        }

    def publish_images(
        self,
        *,
        text: str,
        images: Optional[list[bytes]] = None,
        alt_texts: Optional[list[str]] = None,
        title: str = "",
        link_url: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        target_url = _text(link_url)
        if not target_url:
            match = __import__("re").search(r"https?://[^\s<>]+", _text(text))
            target_url = match.group(0) if match else ""
        if not target_url:
            raise PublisherError("A Flipboard post needs an article URL.")
        body = clean_post_text(text)[:500]
        self._csrf_token()
        try:
            response = requests.post(
                "https://flipboard.com/api/v2/social/shareWithComment",
                params={
                    "userid": self.userid,
                    "magazineUserid": self.magazine_userid,
                    "service": "flipboard",
                },
                headers=self._headers(json_body=True, csrf=True),
                json={"url": target_url, "target": self.magazine_id, "text": body},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise PublisherError("Flipboard could not be reached.") from exc
        if response.status_code in {401, 403}:
            raise PublisherError("Flipboard session cookie was rejected; reconnect Flipboard in Social Studio.")
        if not response.ok:
            detail = _response_detail(response, ("message", "error", "detail"))
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Flipboard rejected the request (HTTP {response.status_code}){suffix}.")
        try:
            payload = response.json() or {}
        except ValueError:
            payload = {}
        target_responses = payload.get("targetResponses")
        target_entry: Dict[str, Any] = {}
        if isinstance(target_responses, dict):
            raw_entry = target_responses.get(self.magazine_id)
            if isinstance(raw_entry, dict):
                target_entry = raw_entry
            else:
                target_entry = next(
                    (item for item in target_responses.values() if isinstance(item, dict)),
                    {},
                )
        if target_entry.get("success") is False or payload.get("success") is False:
            detail = _text(
                target_entry.get("errormessage")
                or target_entry.get("message")
                or payload.get("errormessage")
                or payload.get("message")
                or payload.get("error")
            )
            suffix = f": {detail}" if detail else ""
            raise PublisherError(f"Flipboard rejected the flip{suffix}.")
        item_id = _text(target_entry.get("id")) or _deep_find(payload, ("id", "oid", "itemId", "shortlink")) or target_url
        permalink = self.magazine_url
        if not permalink:
            username = _text(self.credentials.get("username"))
            permalink = f"https://flipboard.com/@{username}" if username else "https://flipboard.com/"
        return {
            "provider": "flipboard",
            "provider_post_id": item_id[:200],
            "provider_permalink": permalink,
        }
