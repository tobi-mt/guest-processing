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
from urllib.parse import quote, urlencode

import requests
from cryptography.fernet import Fernet

from guest_database_manager.db_connection import connect_database
from guest_database_manager.first_party_publisher import (
    ANALYTICS_TOKEN_KEY_ENV,
    SOCIAL_TOKEN_KEY_ENV,
    PublisherError,
    _text,
)
from guest_database_manager.social_text import clean_post_text, plain_line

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
            raise PublisherError(f"Instagram rejected the publish (HTTP {published.status_code}).")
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
                raise PublisherError(f"Instagram rejected the image upload (HTTP {created.status_code}).")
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
                raise PublisherError(
                    f"Instagram rejected carousel image {index + 1} (HTTP {created.status_code})."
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
            raise PublisherError(f"Instagram rejected the carousel (HTTP {parent.status_code}).")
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
