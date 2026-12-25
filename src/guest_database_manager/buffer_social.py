"""Buffer GraphQL publishing bridge for channels without a first-party API path."""

from __future__ import annotations

import base64
import hashlib
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests

from guest_database_manager.social_providers import PublisherError

BUFFER_GRAPHQL_URL = "https://api.buffer.com"
BUFFER_UPLOADS_URL = "https://uploads.buffer.com/uploads"
BUFFER_SINGLE_UPLOAD_BYTES = 100 * 1024 * 1024
BUFFER_PLATFORM_SERVICES = {
    "tiktok": {"tiktok"},
    "x": {"twitter", "x"},
    "linkedin": {"linkedin"},
    "instagram": {"instagram"},
}
BUFFER_PLATFORMS_ENV = "MIRROR_TALK_BUFFER_PLATFORMS"
BUFFER_ENABLED_ENV = "MIRROR_TALK_BUFFER_ENABLED"
BUFFER_CHANNEL_CACHE_ENV = "MIRROR_TALK_BUFFER_CHANNEL_CACHE_SECONDS"
_BUFFER_RATE_LIMIT_UNTIL: Dict[str, float] = {}
_BUFFER_CHANNEL_CACHE: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}


def _text(value: Any) -> str:
    return str(value or "").strip()


class BufferPublisher:
    """Publish image packs to Buffer using its current GraphQL API."""

    def __init__(self, credentials: Dict[str, Any], *, platforms: Optional[List[str]] = None):
        self.api_key = _text(
            credentials.get("api_key") or credentials.get("client_secret")
        )
        self.organization_id = _text(
            credentials.get("organization_id") or credentials.get("client_id")
        )
        raw_platforms = platforms
        if raw_platforms is None:
            raw = os.environ.get(BUFFER_PLATFORMS_ENV, "tiktok,x,linkedin,instagram")
            raw_platforms = [item.strip().lower() for item in raw.split(",") if item.strip()]
        self.platforms = [
            item for item in raw_platforms if item in BUFFER_PLATFORM_SERVICES
        ]
        if not self.api_key:
            raise PublisherError("Buffer API key is not configured.")

    @staticmethod
    def enabled() -> bool:
        value = os.environ.get(BUFFER_ENABLED_ENV, "true").strip().lower()
        return value not in {"0", "false", "no", "off", "disabled"}

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _graphql(self, query: str, variables: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        rate_key = hashlib.sha256(self.api_key.encode("utf-8")).hexdigest()[:16]
        blocked_until = float(_BUFFER_RATE_LIMIT_UNTIL.get(rate_key) or 0.0)
        if blocked_until > time.monotonic():
            raise PublisherError("Buffer API rate limit reached; retry later.")
        response = None
        for attempt in range(2):
            try:
                response = requests.post(
                    BUFFER_GRAPHQL_URL,
                    headers=self._headers(),
                    json={"query": query, "variables": variables or {}},
                    timeout=60,
                )
            except requests.RequestException as exc:
                raise PublisherError("Buffer could not be reached.") from exc
            if response.status_code != 429:
                _BUFFER_RATE_LIMIT_UNTIL.pop(rate_key, None)
                break
            try:
                retry_after = int(float(response.headers.get("Retry-After") or 1))
            except (TypeError, ValueError):
                retry_after = 1
            if retry_after > 10:
                _BUFFER_RATE_LIMIT_UNTIL[rate_key] = time.monotonic() + retry_after
                break
            if attempt == 1:
                break
            time.sleep(max(1, min(8, retry_after)))
        assert response is not None
        if response.status_code == 401:
            raise PublisherError("Buffer rejected the API key (HTTP 401).")
        if response.status_code == 429:
            raise PublisherError("Buffer API rate limit reached; retry later.")
        if not response.ok:
            raise PublisherError(f"Buffer rejected the request (HTTP {response.status_code}).")
        try:
            payload = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Buffer returned an unreadable API response.") from exc
        if payload.get("errors"):
            message = payload["errors"][0].get("message") if isinstance(payload["errors"][0], dict) else ""
            raise PublisherError(f"Buffer API error: {_text(message) or 'unknown error'}")
        return payload.get("data") or {}

    def organizations(self) -> List[Dict[str, str]]:
        data = self._graphql(
            "query BufferOrganizations { account { organizations { id name } } }"
        )
        items = ((data.get("account") or {}).get("organizations") or [])
        return [
            {"id": _text(item.get("id")), "name": _text(item.get("name"))}
            for item in items if isinstance(item, dict) and _text(item.get("id"))
        ]

    def resolve_organization_id(self) -> str:
        if self.organization_id:
            return self.organization_id
        organizations = self.organizations()
        if len(organizations) == 1:
            self.organization_id = organizations[0]["id"]
            return self.organization_id
        for item in organizations:
            if "mirror talk" in item["name"].casefold():
                self.organization_id = item["id"]
                return self.organization_id
        if not organizations:
            raise PublisherError("No Buffer organization is available for this API key.")
        raise PublisherError("Configure the Buffer organization id; multiple organizations are available.")

    def channels(self) -> List[Dict[str, Any]]:
        try:
            ttl = max(0, int(float(os.environ.get(BUFFER_CHANNEL_CACHE_ENV, "900") or 900)))
        except (TypeError, ValueError):
            ttl = 900
        organization_id = self.resolve_organization_id()
        cache_key = hashlib.sha256(
            f"{self.api_key}:{organization_id}".encode("utf-8")
        ).hexdigest()[:24]
        cached = _BUFFER_CHANNEL_CACHE.get(cache_key)
        if cached and (time.monotonic() - float(cached[0])) < ttl:
            return [dict(item) for item in cached[1]]
        data = self._graphql(
            """query BufferChannels($input: ChannelsInput!) {
                 channels(input: $input) {
                   id name service type hasActiveMemberDevice
                   serviceId displayName externalLink descriptor
                   isDisconnected isLocked
                 }
               }""",
            {"input": {"organizationId": organization_id}},
        )
        channels = [item for item in (data.get("channels") or []) if isinstance(item, dict)]
        _BUFFER_CHANNEL_CACHE[cache_key] = (time.monotonic(), [dict(item) for item in channels])
        return channels

    @staticmethod
    def _linkedin_company_channel(channels: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Pick only the Mirror Talk LinkedIn company page, never a personal profile."""
        candidates: List[Dict[str, Any]] = []
        for channel in channels:
            if _text(channel.get("service")).casefold() not in BUFFER_PLATFORM_SERVICES["linkedin"]:
                continue
            channel_type = _text(channel.get("type")).casefold()
            name = _text(channel.get("name")).casefold()
            if channel_type == "profile":
                continue
            company_like = (
                channel_type in {"page", "business", "company"}
                or "mirror talk" in name
                or "company page" in name
            )
            if company_like:
                candidates.append(channel)
        if not candidates:
            return None
        candidates.sort(
            key=lambda item: (
                0 if "mirror talk" in _text(item.get("name")).casefold() else 1,
                0 if "company" in _text(item.get("name")).casefold() else 1,
                0 if _text(item.get("type")).casefold() == "page" else 1,
                _text(item.get("id")),
            )
        )
        return candidates[0]

    def instagram_channel(
        self, *, ig_user_id: str = "", username: str = ""
    ) -> Optional[Dict[str, Any]]:
        """Resolve a specific Buffer Instagram channel without guessing between accounts."""
        channels = [
            channel for channel in self.channels()
            if _text(channel.get("service")).casefold() in BUFFER_PLATFORM_SERVICES["instagram"]
            and not bool(channel.get("isDisconnected"))
            and not bool(channel.get("isLocked"))
        ]
        ig_user_id = _text(ig_user_id)
        if ig_user_id:
            for channel in channels:
                if _text(channel.get("serviceId")) == ig_user_id:
                    return channel
        handle = _text(username).lstrip("@").casefold()
        if handle:
            matches = []
            for channel in channels:
                external = _text(channel.get("externalLink")).rstrip("/").casefold()
                names = {
                    _text(channel.get("name")).lstrip("@").casefold(),
                    _text(channel.get("displayName")).lstrip("@").casefold(),
                }
                if handle in names or external.endswith(f"/{handle}"):
                    matches.append(channel)
            if len(matches) == 1:
                return matches[0]
        return None

    def channel_platforms(self) -> Dict[str, Dict[str, Any]]:
        """Return the connected Buffer channel for each supported platform."""
        channels = self.channels()
        result: Dict[str, Dict[str, Any]] = {}
        for platform in self.platforms:
            # Instagram has multiple accounts in one organization, so it is
            # resolved per Instagram user id instead of a platform-wide channel.
            if platform == "instagram":
                continue
            accepted = BUFFER_PLATFORM_SERVICES[platform]
            if platform == "linkedin":
                selected = self._linkedin_company_channel(channels)
                if selected:
                    result[platform] = selected
                continue
            matches = [
                channel for channel in channels
                if _text(channel.get("service")).casefold() in accepted
            ]
            if not matches:
                continue
            # Prefer a channel explicitly named for Mirror Talk when several exist.
            matches.sort(
                key=lambda item: (
                    0 if "mirror talk" in _text(item.get("name")).casefold() else 1,
                    _text(item.get("id")),
                )
            )
            result[platform] = matches[0]
        return result

    def verify(self) -> Dict[str, Any]:
        organization_id = self.resolve_organization_id()
        mapped = self.channel_platforms()
        return {
            "organization_id": organization_id,
            "platforms": {
                platform: {
                    "channel_id": _text(channel.get("id")),
                    "name": _text(channel.get("name")),
                    "service": _text(channel.get("service")),
                }
                for platform, channel in mapped.items()
            },
        }

    def _upload_media(self, content: bytes, *, filename: str, label: str = "media") -> str:
        organization_id = self.resolve_organization_id()
        if not content:
            raise PublisherError(f"Buffer {label} upload was empty.")
        metadata = ",".join(
            f"{key} {base64.b64encode(value.encode('utf-8')).decode('ascii')}"
            for key, value in (("filename", filename), ("organizationId", organization_id))
        )
        try:
            response = requests.post(
                BUFFER_UPLOADS_URL,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Tus-Resumable": "1.0.0",
                    "Content-Type": "application/offset+octet-stream",
                    "Upload-Length": str(len(content)),
                    "Upload-Metadata": metadata,
                },
                data=content,
                timeout=240,
            )
        except requests.RequestException as exc:
            raise PublisherError(f"Buffer could not receive the {label} upload.") from exc
        if response.status_code == 429:
            raise PublisherError("Buffer upload rate limit reached; retry later.")
        if response.status_code == 403:
            raise PublisherError("Buffer API key lacks permission to upload media.")
        if not response.ok:
            raise PublisherError(f"Buffer rejected the {label} upload (HTTP {response.status_code}).")
        try:
            asset = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Buffer returned an unreadable upload response.") from exc
        asset_id = _text(asset.get("id"))
        if not asset_id:
            raise PublisherError("Buffer did not return an uploaded asset id.")
        if _text(asset.get("status")).casefold() not in {"", "ready"}:
            raise PublisherError(f"Buffer is still processing the {label} upload; retry later.")
        return asset_id

    def _upload_image(self, image: bytes, *, filename: str) -> str:
        return self._upload_media(image, filename=filename, label="image")

    def _upload_video_url(self, url: str, *, filename: str) -> str:
        organization_id = self.resolve_organization_id()
        if not str(url).startswith("https://"):
            raise PublisherError("Buffer video downloads need a public https link.")
        try:
            response = requests.post(
                f"{BUFFER_UPLOADS_URL}/url",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "Prefer": "wait=30",
                },
                json={
                    "url": url,
                    "metadata": {"filename": filename, "organizationId": organization_id},
                },
                timeout=70,
            )
        except requests.RequestException as exc:
            raise PublisherError("Buffer could not start the video download.") from exc
        if response.status_code == 429:
            raise PublisherError("Buffer upload rate limit reached; retry later.")
        if response.status_code == 403:
            raise PublisherError("Buffer API key lacks permission to upload media.")
        if not response.ok:
            raise PublisherError(f"Buffer rejected the video download (HTTP {response.status_code}).")
        try:
            asset = response.json() or {}
        except ValueError as exc:
            raise PublisherError("Buffer returned an unreadable upload response.") from exc
        asset_id = _text(asset.get("id"))
        if not asset_id:
            raise PublisherError("Buffer did not return an uploaded asset id.")
        status = _text(asset.get("status")).casefold()
        if status in {"", "ready"}:
            return asset_id
        if status == "failed":
            raise PublisherError("Buffer could not process the video.")
        delay = 2.0
        for _ in range(8):
            time.sleep(delay)
            delay = min(10.0, delay * 1.5)
            try:
                data = self._graphql(
                    """query BufferAssetStatus($input: AssetsInput!) {
                         assets(input: $input) { edges { node { id status } } }
                       }""",
                    {"input": {"organizationId": organization_id, "ids": [asset_id]}},
                )
            except PublisherError:
                continue
            edges = (data.get("assets") or {}).get("edges") or []
            node = next(
                (
                    edge.get("node")
                    for edge in edges
                    if isinstance(edge, dict)
                    and _text((edge.get("node") or {}).get("id")) == asset_id
                ),
                None,
            )
            if not node:
                continue
            state = _text(node.get("status")).casefold()
            if state == "ready":
                return asset_id
            if state == "failed":
                raise PublisherError("Buffer could not process the video.")
        raise PublisherError("Buffer did not finish downloading the video in time.")

    def get_post_metrics(self, post_id: str) -> Dict[str, Any]:
        """Read Buffer's network metrics for a sent post and normalize common counters."""
        post_id = _text(post_id)
        if not post_id:
            raise PublisherError("A Buffer post id is required to read metrics.")
        data = self._graphql(
            """query BufferPostMetrics($input: PostInput!) {
                 post(input: $input) {
                   id metricsUpdatedAt
                   metrics { name type unit value }
                 }
               }""",
            {"input": {"id": post_id}},
        )
        post = data.get("post") or {}
        if not _text(post.get("id")):
            raise PublisherError("Buffer did not return the requested post metrics.")
        metrics: Dict[str, Any] = {}
        raw: Dict[str, float] = {}
        for item in post.get("metrics") or []:
            if not isinstance(item, dict):
                continue
            name = _text(item.get("name"))
            metric_type = _text(item.get("type"))
            try:
                value = float(item.get("value") or 0)
            except (TypeError, ValueError):
                continue
            raw[name or metric_type or "metric"] = value
            label = f"{name} {metric_type}".casefold()
            key = ""
            if any(token in label for token in ("like", "reaction", "favorite")):
                key = "likes"
            elif any(token in label for token in ("comment", "reply")):
                key = "comments"
            elif any(token in label for token in ("share", "repost", "retweet")):
                key = "shares"
            elif any(token in label for token in ("save", "bookmark")):
                key = "saves"
            elif any(token in label for token in ("view", "play", "video")):
                key = "views"
            elif any(token in label for token in ("impression", "reach")):
                key = "impressions"
            if key:
                metrics[key] = max(0, int(round(value)))
        if raw:
            metrics["raw"] = raw
        metrics["metrics_updated_at"] = _text(post.get("metricsUpdatedAt"))
        return metrics

    def get_post(self, post_id: str) -> Dict[str, Any]:
        """Read a Buffer post's current publishing state."""
        post_id = _text(post_id)
        if not post_id:
            raise PublisherError("A Buffer post id is required to read its status.")
        data = self._graphql(
            """query BufferPost($input: PostInput!) {
                 post(input: $input) {
                   id status dueAt sentAt
                   error { message }
                 }
               }""",
            {"input": {"id": post_id}},
        )
        post = data.get("post") or {}
        if not _text(post.get("id")):
            raise PublisherError("Buffer did not return the requested post.")
        error = post.get("error") or {}
        return {
            "id": _text(post.get("id")),
            "status": _text(post.get("status")).upper(),
            "due_at": _text(post.get("dueAt")),
            "sent_at": _text(post.get("sentAt")),
            "error": _text(error.get("message")) if isinstance(error, dict) else "",
        }

    def create_post(
        self,
        platform: str,
        text: str,
        *,
        images: Optional[List[bytes]] = None,
        videos: Optional[List[bytes]] = None,
        video_urls: Optional[List[str]] = None,
        scheduled_for: Optional[str] = None,
        instagram_user_id: str = "",
        instagram_username: str = "",
    ) -> Dict[str, Any]:
        platform = _text(platform).casefold()
        if platform not in BUFFER_PLATFORM_SERVICES:
            raise PublisherError("Buffer is configured for TikTok, X, LinkedIn and Instagram.")
        if platform == "instagram":
            channel = self.instagram_channel(
                ig_user_id=instagram_user_id, username=instagram_username
            )
            if not channel:
                label = _text(instagram_username).lstrip("@") or _text(instagram_user_id) or "Instagram"
                raise PublisherError(
                    f"Connect @{label} as an Instagram channel in Buffer before publishing through Buffer."
                )
        else:
            channel = self.channel_platforms().get(platform)
        if not channel:
            if platform == "linkedin":
                raise PublisherError(
                    "Connect the Mirror Talk LinkedIn Company Page in Buffer before publishing "
                    "(personal LinkedIn profiles are not used)."
                )
            raise PublisherError(
                f"Connect the Mirror Talk {platform.upper()} channel in Buffer before publishing."
            )
        body = _text(text)
        if not body:
            raise PublisherError("A Buffer caption is required.")
        assets = []
        for index, image in enumerate(images or []):
            asset_id = self._upload_image(
                bytes(image), filename=f"mirror-talk-{platform}-{index + 1}.png"
            )
            assets.append({"image": {"id": asset_id}})
        for index, video in enumerate(videos or []):
            asset_id = self._upload_media(
                bytes(video),
                filename=f"mirror-talk-{platform}-{index + 1}.mp4",
                label="video",
            )
            assets.append({"video": {"id": asset_id}})
        for index, url in enumerate(video_urls or []):
            asset_id = self._upload_video_url(
                str(url), filename=f"mirror-talk-{platform}-{index + 1}.mp4"
            )
            assets.append({"video": {"id": asset_id}})
        if platform == "tiktok" and not assets:
            raise PublisherError("TikTok posts through Buffer need at least one image or video.")
        due_at = ""
        if scheduled_for:
            try:
                parsed = datetime.fromisoformat(str(scheduled_for).replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                if parsed > datetime.now(timezone.utc) + timedelta(minutes=2):
                    due_at = parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            except ValueError:
                due_at = ""
        if not due_at:
            due_at = (
                datetime.now(timezone.utc) + timedelta(minutes=1)
            ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        post_input: Dict[str, Any] = {
            "text": body[:2200],
            "channelId": _text(channel.get("id")),
            "schedulingType": "automatic",
            "mode": "customScheduled",
            "dueAt": due_at,
        }
        if assets:
            post_input["assets"] = assets
        if platform == "instagram":
            has_video = any("video" in asset for asset in assets)
            post_input["metadata"] = {
                "instagram": {
                    "type": "reel" if has_video else "post",
                    "shouldShareToFeed": True,
                }
            }
        query = """mutation CreateBufferPost($input: CreatePostInput!) {
          createPost(input: $input) {
            ... on PostActionSuccess {
              post { id text dueAt }
            }
            ... on MutationError { message }
          }
        }"""
        data = self._graphql(query, {"input": post_input})
        result = data.get("createPost") or {}
        post = result.get("post") or {}
        post_id = _text(post.get("id"))
        if not post_id:
            message = _text(result.get("message")) or "Buffer did not return a post id."
            raise PublisherError(f"Buffer could not schedule the {platform} post: {message}")
        return {
            "provider": "buffer",
            "provider_post_id": post_id,
            "provider_permalink": "",
            "provider_status": "SCHEDULED",
            "due_at": _text(post.get("dueAt")) or due_at,
        }


def buffer_credentials_from_provider_app(app: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    if app:
        organization_id = _text(app.get("client_id"))
        api_key = _text(app.get("client_secret"))
        if api_key:
            return {"organization_id": organization_id, "api_key": api_key}
    api_key = os.environ.get("BUFFER_API_KEY", "").strip()
    organization_id = os.environ.get("BUFFER_ORGANIZATION_ID", "").strip()
    if api_key:
        return {"organization_id": organization_id, "api_key": api_key}
    return None
