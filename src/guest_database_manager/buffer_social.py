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
    "pinterest": {"pinterest"},
    "substack": {"substack"},
}
BUFFER_PLATFORMS_ENV = "MIRROR_TALK_BUFFER_PLATFORMS"
BUFFER_ENABLED_ENV = "MIRROR_TALK_BUFFER_ENABLED"
BUFFER_CHANNEL_CACHE_ENV = "MIRROR_TALK_BUFFER_CHANNEL_CACHE_SECONDS"
BUFFER_FALLBACK_KEYS_ENV = "MIRROR_TALK_BUFFER_FALLBACK_API_KEYS"
BUFFER_PINTEREST_BOARD_ENV = "MIRROR_TALK_BUFFER_PINTEREST_BOARD"
BUFFER_SUBSTACK_KEY_ENV = "MIRROR_TALK_BUFFER_SUBSTACK_API_KEY"
BUFFER_SUBSTACK_ORG_ENV = "MIRROR_TALK_BUFFER_SUBSTACK_ORGANIZATION_ID"
_BUFFER_RATE_LIMIT_UNTIL: Dict[str, float] = {}
_BUFFER_CHANNEL_CACHE: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _buffer_key_fingerprint(api_key: str) -> str:
    return hashlib.sha256(str(api_key or "").encode("utf-8")).hexdigest()[:16]


def _normalized_channel_text(*values: Any) -> str:
    return "".join(
        character for character in " ".join(_text(value) for value in values).casefold()
        if character.isalnum()
    )


def _is_mirror_talk_channel(platform: str, channel: Dict[str, Any]) -> bool:
    """Only accept fallback channels that clearly belong to Mirror Talk.

    Buffer keys can belong to separate organizations with unrelated brands. A
    fallback key must never publish Mirror Talk content to another account just
    because it exposes the same network.
    """
    platform = _text(platform).casefold()
    service = _text(channel.get("service")).casefold()
    text = _normalized_channel_text(
        channel.get("name"), channel.get("displayName"), channel.get("externalLink"),
        channel.get("descriptor"),
    )
    if platform == "linkedin":
        channel_type = _text(channel.get("type")).casefold()
        return (
            service in BUFFER_PLATFORM_SERVICES["linkedin"]
            and channel_type != "profile"
            and "mirrortalk" in text
        )
    if platform == "x":
        return service in BUFFER_PLATFORM_SERVICES["x"] and "mirrortalk" in text
    if platform == "tiktok":
        return service in BUFFER_PLATFORM_SERVICES["tiktok"] and "mirrortalk" in text
    if platform == "instagram":
        return service in BUFFER_PLATFORM_SERVICES["instagram"]
    if platform == "pinterest":
        return (
            service in BUFFER_PLATFORM_SERVICES["pinterest"]
            and ("valtoybob" in text or "mirrortalk" in text)
        )
    if platform == "substack":
        return service in BUFFER_PLATFORM_SERVICES["substack"] and "mirrortalk" in text
    return False


def _looks_like_buffer_rate_limit(message: Any) -> bool:
    folded = " ".join(_text(message).casefold().split())
    return any(marker in folded for marker in (
        "rate limit", "rate-limit", "quota", "too many requests",
        "limit reached", "limit exceeded", "api limit", "exceeded your",
    ))


def _buffer_should_try_next_key(error: Exception) -> bool:
    """True when another Buffer key can safely recover the failed operation."""
    message = " ".join(str(error or "").split()).casefold()
    return any(marker in message for marker in (
        "rate limit", "quota", "limit reached", "too many requests",
        "rejected the api key", "http 401", "http 429", "http 403",
        "lacks permission", "api key is not configured",
        "no buffer organization", "connect the mirror talk", "connect @",
    ))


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
            raw = os.environ.get(
                BUFFER_PLATFORMS_ENV, "tiktok,x,linkedin,instagram,pinterest,substack"
            )
            raw_platforms = [item.strip().lower() for item in raw.split(",") if item.strip()]
        self.platforms = [
            item for item in raw_platforms if item in BUFFER_PLATFORM_SERVICES
        ]
        self._pinterest_boards: Optional[List[Dict[str, Any]]] = None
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
            if _looks_like_buffer_rate_limit(message):
                _BUFFER_RATE_LIMIT_UNTIL[rate_key] = time.monotonic() + 3600
                raise PublisherError("Buffer API rate limit reached; retry later.")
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
            ttl = max(0, int(float(os.environ.get(BUFFER_CHANNEL_CACHE_ENV, "3600") or 3600)))
        except (TypeError, ValueError):
            ttl = 3600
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
            try:
                retry_after = int(float(response.headers.get("Retry-After") or 3600))
            except (TypeError, ValueError):
                retry_after = 3600
            _BUFFER_RATE_LIMIT_UNTIL[_buffer_key_fingerprint(self.api_key)] = (
                time.monotonic() + max(60, retry_after)
            )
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
            try:
                retry_after = int(float(response.headers.get("Retry-After") or 3600))
            except (TypeError, ValueError):
                retry_after = 3600
            _BUFFER_RATE_LIMIT_UNTIL[_buffer_key_fingerprint(self.api_key)] = (
                time.monotonic() + max(60, retry_after)
            )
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

    def pinterest_boards(self, channel_id: str, *, refresh: bool = False) -> List[Dict[str, Any]]:
        """Read boards for a Buffer Pinterest channel (required for new Pins)."""
        if self._pinterest_boards is not None and not refresh:
            return [dict(item) for item in self._pinterest_boards]
        safe_id = "".join(
            character for character in _text(channel_id)
            if character.isalnum() or character in {"-", "_"}
        )
        if not safe_id:
            return []
        query = (
            'query { channel(input: {id: "' + safe_id + '"}) { id metadata { '
            "... on PinterestMetadata { boards { serviceId name } } } } }"
        )
        data = self._graphql(query)
        channel = data.get("channel") or {}
        metadata = channel.get("metadata") or {}
        boards = [
            {"serviceId": _text(item.get("serviceId")), "name": _text(item.get("name"))}
            for item in (metadata.get("boards") or [])
            if isinstance(item, dict) and _text(item.get("serviceId"))
        ]
        self._pinterest_boards = [dict(item) for item in boards]
        return boards

    @staticmethod
    def _select_pinterest_board(
        boards: List[Dict[str, Any]], preferred: str = "",
    ) -> str:
        preferred = _text(preferred)
        if not boards:
            return ""
        if preferred:
            for board in boards:
                if preferred in {
                    _text(board.get("serviceId")),
                    _text(board.get("name")),
                }:
                    return _text(board.get("serviceId"))
            if preferred.isdigit():
                return preferred
        named = [
            board for board in boards
            if "mirror talk" in _text(board.get("name")).casefold()
        ]
        if named:
            return _text(named[0].get("serviceId"))
        return _text(boards[0].get("serviceId"))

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
        title: str = "",
        link_url: str = "",
        pinterest_board_service_id: str = "",
    ) -> Dict[str, Any]:
        platform = _text(platform).casefold()
        if platform not in BUFFER_PLATFORM_SERVICES:
            raise PublisherError("Buffer is configured for TikTok, X, LinkedIn, Instagram and Pinterest.")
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
        text_limit = 10000 if platform == "substack" else 2200
        post_input: Dict[str, Any] = {
            "text": body[:text_limit],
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
        elif platform == "pinterest":
            if not assets:
                raise PublisherError("Pinterest pins through Buffer need at least one image.")
            board_service_id = _text(pinterest_board_service_id)
            if not board_service_id:
                try:
                    boards = self.pinterest_boards(_text(channel.get("id")))
                except PublisherError:
                    boards = []
                board_service_id = self._select_pinterest_board(
                    boards, preferred=os.environ.get(BUFFER_PINTEREST_BOARD_ENV, ""),
                )
            if not board_service_id:
                raise PublisherError(
                    "No Pinterest board is available on the Buffer channel; choose a board in Buffer."
                )
            pinterest_metadata: Dict[str, Any] = {
                "title": _text(title)[:100],
                "url": _text(link_url),
                "boardServiceId": board_service_id,
            }
            post_input["metadata"] = {"pinterest": pinterest_metadata}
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


def buffer_fallback_credentials() -> List[Dict[str, str]]:
    """Parse optional labelled Buffer fallback keys without logging their values.

    Entries are comma/newline separated, in priority order:
      label=api_key  or  api_key  or  label=api_key|organization_id
    """
    raw = os.environ.get(BUFFER_FALLBACK_KEYS_ENV, "")
    result: List[Dict[str, str]] = []
    for entry in raw.replace("\n", ",").split(","):
        item = entry.strip()
        if not item:
            continue
        label = ""
        key = item
        if "=" in item:
            label, key = (part.strip() for part in item.split("=", 1))
        organization_id = ""
        if "|" in key:
            key, organization_id = (part.strip() for part in key.split("|", 1))
        if not key:
            continue
        result.append({
            "label": label or f"fallback-{len(result) + 1}",
            "api_key": key,
            "organization_id": organization_id,
        })
    substack_key = os.environ.get(BUFFER_SUBSTACK_KEY_ENV, "").strip()
    if substack_key:
        result.append({
            "label": "SUBSTACK",
            "api_key": substack_key,
            "organization_id": os.environ.get(BUFFER_SUBSTACK_ORG_ENV, "").strip(),
        })
    return result


def buffer_social_client_from_provider_app(app: Optional[Dict[str, str]]) -> Any:
    """Build a Buffer client that safely rotates through fallback keys."""
    credentials = buffer_credentials_from_provider_app(app)
    if not credentials:
        return None
    fallbacks = buffer_fallback_credentials()
    if fallbacks:
        return BufferPublisherPool(credentials, fallbacks)
    return BufferPublisher(credentials)


class BufferPublisherPool:
    """Rotate Buffer API keys when the primary key is rate-limited or rejected.

    Every fallback key is evaluated independently because it may belong to a
    different Buffer organization. A key is only used for a platform when its
    channel is a Mirror Talk account; unrelated brands in another organization
    are never posted to accidentally.
    """

    def __init__(
        self,
        credentials: Dict[str, Any],
        fallback_credentials: List[Dict[str, Any]],
    ):
        primary = BufferPublisher(credentials)
        self._clients: List[tuple[str, BufferPublisher]] = [("primary", primary)]
        seen = {_buffer_key_fingerprint(primary.api_key)}
        for index, item in enumerate(fallback_credentials or [], start=1):
            api_key = _text(item.get("api_key"))
            if not api_key:
                continue
            fingerprint = _buffer_key_fingerprint(api_key)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            label = _text(item.get("label")) or f"fallback-{index}"
            client_credentials = {
                "api_key": api_key,
                "organization_id": _text(item.get("organization_id")),
            }
            try:
                client = BufferPublisher(client_credentials, platforms=list(primary.platforms))
            except PublisherError:
                continue
            self._clients.append((label, client))
        self.platforms = list(primary.platforms)

    def verify(self) -> Dict[str, Any]:
        errors: List[str] = []
        for label, client in self._clients:
            try:
                organization_id = client.resolve_organization_id()
                mapped = client.channel_platforms()
            except PublisherError as exc:
                errors.append(f"{label}: {exc}")
                continue
            platforms = {
                platform: {
                    "channel_id": _text(channel.get("id")),
                    "name": _text(channel.get("name")),
                    "service": _text(channel.get("service")),
                }
                for platform, channel in mapped.items()
                if _is_mirror_talk_channel(platform, {
                    **channel,
                    "displayName": channel.get("displayName") or channel.get("name"),
                    "type": channel.get("type") or "",
                })
            }
            return {
                "organization_id": organization_id,
                "platforms": platforms,
                "active_key": label,
            }
        raise PublisherError(
            "Buffer failed on all configured keys: " + "; ".join(errors)
        )

    def channel_platforms(self) -> Dict[str, Dict[str, Any]]:
        errors: List[str] = []
        collected: Dict[str, Dict[str, Any]] = {}
        primary_succeeded = False
        required = {platform for platform in self.platforms if platform != "instagram"}
        for index, (label, client) in enumerate(self._clients):
            try:
                mapped = client.channel_platforms()
            except PublisherError as exc:
                errors.append(f"{label}: {exc}")
                continue
            validated = {
                platform: channel
                for platform, channel in mapped.items()
                if _is_mirror_talk_channel(platform, channel)
            }
            if index == 0:
                primary_succeeded = True
                collected.update(validated)
                if required.issubset(collected):
                    return collected
                continue
            for platform, channel in validated.items():
                if platform not in collected:
                    collected[platform] = channel
        if collected:
            return collected
        if primary_succeeded:
            return {}
        if errors:
            raise PublisherError(
                "Buffer failed on all configured keys: " + "; ".join(errors)
            )
        return {}

    def instagram_channel(
        self, *, ig_user_id: str = "", username: str = ""
    ) -> Optional[Dict[str, Any]]:
        for _label, client in self._clients:
            try:
                channel = client.instagram_channel(
                    ig_user_id=ig_user_id, username=username
                )
            except PublisherError:
                continue
            if channel:
                return channel
        return None

    def create_post(self, platform: str, text: str, **kwargs: Any) -> Dict[str, Any]:
        platform_key = _text(platform).casefold()
        if platform_key not in BUFFER_PLATFORM_SERVICES:
            raise PublisherError("Buffer is configured for TikTok, X, LinkedIn, Instagram and Pinterest.")
        if not _text(text):
            raise PublisherError("A Buffer caption is required.")
        errors: List[str] = []
        last_error: Optional[PublisherError] = None
        for label, client in self._clients:
            if platform_key == "instagram":
                try:
                    channel = client.instagram_channel(
                        ig_user_id=_text(kwargs.get("instagram_user_id")),
                        username=_text(kwargs.get("instagram_username")),
                    )
                except PublisherError as exc:
                    errors.append(f"{label}: {exc}")
                    last_error = exc
                    continue
                if not channel:
                    handle = _text(kwargs.get("instagram_username")).lstrip("@") or _text(
                        kwargs.get("instagram_user_id")
                    ) or "Instagram"
                    errors.append(f"{label}: no matching @{handle} Instagram channel")
                    continue
            else:
                try:
                    mapped = client.channel_platforms()
                except PublisherError as exc:
                    errors.append(f"{label}: {exc}")
                    last_error = exc
                    continue
                channel = mapped.get(platform_key)
                if not channel or not _is_mirror_talk_channel(platform_key, channel):
                    errors.append(f"{label}: no Mirror Talk {platform_key} channel")
                    continue
            try:
                result = client.create_post(platform_key, text, **kwargs)
            except PublisherError as exc:
                last_error = exc
                if _buffer_should_try_next_key(exc):
                    errors.append(f"{label}: {exc}")
                    continue
                raise
            result = dict(result)
            result["buffer_key_label"] = label
            return result
        message = "Buffer failed on all configured keys: " + "; ".join(errors)
        raise PublisherError(message) from last_error

    def get_post(self, post_id: str) -> Dict[str, Any]:
        errors: List[str] = []
        last_error: Optional[PublisherError] = None
        for label, client in self._clients:
            try:
                return client.get_post(post_id)
            except PublisherError as exc:
                errors.append(f"{label}: {exc}")
                last_error = exc
        raise PublisherError(
            "Buffer could not read the post from any configured key: " + "; ".join(errors)
        ) from last_error

    def _clients_for_post(
        self,
        *,
        platform: str = "",
        account_label: str = "",
        ig_user_id: str = "",
    ) -> List[tuple[str, BufferPublisher]]:
        """Prefer the key that owns the target channel to protect API quotas."""
        platform = _text(platform).casefold()
        if not platform:
            return list(self._clients)
        matching: List[tuple[str, BufferPublisher]] = []
        for label, client in self._clients:
            try:
                if platform == "instagram":
                    channel = client.instagram_channel(
                        ig_user_id=_text(ig_user_id),
                        username=_text(account_label).lstrip("@"),
                    )
                else:
                    channel = client.channel_platforms().get(platform)
            except PublisherError:
                continue
            if channel and _is_mirror_talk_channel(platform, channel):
                matching.append((label, client))
        # If no channel ownership could be resolved, preserve the old
        # multi-key fallback so transient discovery failures never hide data.
        return matching or list(self._clients)

    def get_post_metrics(
        self,
        post_id: str,
        *,
        platform: str = "",
        account_label: str = "",
        ig_user_id: str = "",
    ) -> Dict[str, Any]:
        errors: List[str] = []
        last_error: Optional[PublisherError] = None
        clients = self._clients_for_post(
            platform=platform, account_label=account_label, ig_user_id=ig_user_id,
        )
        for label, client in clients:
            try:
                return client.get_post_metrics(post_id)
            except PublisherError as exc:
                errors.append(f"{label}: {exc}")
                last_error = exc
        raise PublisherError(
            "Buffer could not read post metrics from any configured key: " + "; ".join(errors)
        ) from last_error

    def resolve_organization_id(self) -> str:
        return self._clients[0][1].resolve_organization_id()

    def organizations(self) -> List[Dict[str, str]]:
        return self._clients[0][1].organizations()
