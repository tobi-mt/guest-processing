"""Bundle.social publishing connector for approved Mirror Talk campaigns."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from urllib.parse import quote

import requests


class BundleSocialError(RuntimeError):
    """Bundle.social could not complete a publishing request."""


PLATFORM_MAP = {
    "linkedin": "LINKEDIN",
    "x": "TWITTER",
    "instagram": "INSTAGRAM",
    "facebook": "FACEBOOK",
    "threads": "THREADS",
    "bluesky": "BLUESKY",
    "youtube": "YOUTUBE",
    "tiktok": "TIKTOK",
    "reddit": "REDDIT",
}


def _fit_twitter(text: str, link: str) -> str:
    """Keep an X post within the standard 280-character limit."""
    link = link.strip()
    body = " ".join(text.split())
    if not link:
        return body[:280]
    suffix = f" {link}"
    available = max(0, 280 - len(suffix))
    body = body[:available].rstrip(" .")
    return f"{body}{suffix}"[:280]


class BundleSocialClient:
    """Small server-side client for one Bundle.social organization."""

    def __init__(
        self,
        api_key: str,
        team_id: str,
        *,
        base_url: str = "https://api.bundle.social/api/v1",
        timeout_seconds: float = 20.0,
    ):
        self.api_key = api_key.strip()
        self.team_id = team_id.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def _request(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        try:
            response = requests.request(
                method,
                f"{self.base_url}/{path.lstrip('/')}",
                headers={"x-api-key": self.api_key, "Accept": "application/json"},
                timeout=self.timeout_seconds,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise BundleSocialError("Bundle.social could not be reached.") from exc
        if response.status_code == 409:
            return {"status_code": 409, "body": response.json() if response.content else {}}
        if not response.ok:
            try:
                body = response.json()
            except ValueError:
                body = response.text[:500]
            raise BundleSocialError(f"Bundle.social rejected the request (HTTP {response.status_code}): {body}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise BundleSocialError("Bundle.social returned an unreadable response.") from exc
        return payload if isinstance(payload, dict) else {"value": payload}

    def accounts(self) -> Dict[str, Optional[Dict[str, Any]]]:
        """Return the connected account for each supported platform."""
        connected: Dict[str, Optional[Dict[str, Any]]] = {}
        for platform, network in PLATFORM_MAP.items():
            try:
                payload = self._request(
                    "GET",
                    "social-account/by-type",
                    params={"teamId": self.team_id, "type": network},
                )
            except BundleSocialError:
                connected[platform] = None
                continue
            connected[platform] = payload if payload.get("id") else None
        return connected

    def _upload_png(self, content: bytes, filename: str) -> str:
        try:
            response = requests.post(
                f"{self.base_url}/upload/",
                headers={"x-api-key": self.api_key, "Accept": "application/json"},
                data={"teamId": self.team_id},
                files={"file": (filename, content, "image/png")},
                timeout=max(30.0, self.timeout_seconds),
            )
        except requests.RequestException as exc:
            raise BundleSocialError("Bundle.social media upload could not be reached.") from exc
        if not response.ok:
            raise BundleSocialError(
                f"Bundle.social media upload failed (HTTP {response.status_code}): {response.text[:300]}"
            )
        payload = response.json()
        upload_id = str(payload.get("id") or payload.get("uploadId") or "").strip()
        if not upload_id:
            raise BundleSocialError("Bundle.social media upload returned no id.")
        return upload_id

    def create_video_post(
        self,
        platform: str,
        text: str,
        *,
        upload_id: str,
        reference_key: str,
        title: str,
        scheduled_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Publish one uploaded short video to a supported network."""
        normalized = str(platform or "").strip().lower()
        network = PLATFORM_MAP.get(normalized)
        if not network:
            raise BundleSocialError("Unsupported video platform.")
        upload_id = str(upload_id or "").strip()
        if not upload_id:
            raise BundleSocialError("A Bundle.social media upload id is required for video.")
        body = str(text or "").strip()
        if not body:
            raise BundleSocialError("A caption is required before publishing.")
        if normalized == "instagram":
            data: Dict[str, Any] = {
                "type": "REEL", "text": body[:2200],
                "uploadIds": [upload_id], "shareToFeed": True,
            }
        elif normalized == "youtube":
            data = {
                "type": "SHORT",
                "text": (title or "Mirror Talk")[:100],
                "description": body[:5000],
                "uploadIds": [upload_id],
                "privacy": "PUBLIC",
                "madeForKids": False,
            }
        elif normalized == "tiktok":
            data = {
                "type": "VIDEO", "text": body[:2200],
                "uploadIds": [upload_id], "privacy": "PUBLIC_TO_EVERYONE",
            }
        else:
            data = {"text": body[:63206], "uploadIds": [upload_id]}
        post_date = scheduled_at or (
            datetime.now(timezone.utc) + timedelta(seconds=30)
        ).isoformat().replace("+00:00", "Z")
        payload = {
            "teamId": self.team_id,
            "title": (title or "Mirror Talk clip")[:120],
            "referenceKey": reference_key[:128],
            "postDate": post_date,
            "status": "SCHEDULED",
            "socialAccountTypes": [network],
            "data": {network: data},
        }
        result = self._request("POST", "post", json=payload)
        if result.get("status_code") == 409:
            existing = self._request(
                "GET", f"post/reference-key/{quote(reference_key, safe='')}"
            )
            return {"status": "existing", "post": existing}
        return {"status": "scheduled", "post": result}

    def get_post(self, reference_key: str) -> Dict[str, Any]:
        """Fetch the provider post by our stable reference key."""
        return self._request("GET", f"post/reference-key/{quote(reference_key, safe='')}")

    def account_analytics(self, platform: str) -> Dict[str, Any]:
        """Return normalized account analytics; requires a paid Bundle.social plan."""
        network = PLATFORM_MAP.get(str(platform or "").strip().lower())
        if not network:
            raise BundleSocialError("Unsupported analytics platform.")
        return self._request(
            "GET",
            "analytics/social-account",
            params={"teamId": self.team_id, "platformType": network},
        )

    def post_analytics(self, platform: str, post_id: str) -> Dict[str, Any]:
        """Return normalized engagement for one published post; paid plans only."""
        network = PLATFORM_MAP.get(str(platform or "").strip().lower())
        if not network:
            raise BundleSocialError("Unsupported analytics platform.")
        return self._request(
            "GET",
            "analytics/post",
            params={"postId": str(post_id), "platformType": network},
        )

    @staticmethod
    def network_for(platform: str) -> str:
        return PLATFORM_MAP.get(str(platform or "").strip().lower(), "")

    @classmethod
    def permalink_for(cls, post: Dict[str, Any], platform: str) -> str:
        network = cls.network_for(platform)
        external = post.get("externalData") or {}
        return str((external.get(network) or {}).get("permalink") or "").strip()

    def create_post(
        self,
        platform: str,
        text: str,
        *,
        reference_key: str,
        title: str,
        image_bytes: Optional[bytes] = None,
        image_filename: str = "mirror-talk-quote-card.png",
    ) -> Dict[str, Any]:
        """Publish one approved draft. YouTube requires a video and is not auto-published."""
        normalized = platform.strip().lower()
        network = PLATFORM_MAP.get(normalized)
        if not network:
            raise BundleSocialError("Unsupported publishing platform.")
        if normalized in {"youtube", "tiktok"}:
            raise BundleSocialError(
                f"{normalized.title()} auto-publish requires a video upload. Use the {normalized.title()} draft manually until video assets are available."
            )
        if normalized == "reddit":
            raise BundleSocialError(
                "Reddit publishing requires a subreddit and flair selection. Use the Reddit draft manually until a subreddit is configured."
            )
        body = " ".join(str(text or "").split())
        if not body:
            raise BundleSocialError("A draft is required before publishing.")
        if normalized == "x":
            body = _fit_twitter(body, "")
        elif normalized == "threads":
            body = body[:500]
        elif normalized == "bluesky":
            body = body[:300]
        elif normalized == "linkedin":
            body = body[:3000]
        data: Dict[str, Any] = {"text": body}
        if normalized == "instagram" and not image_bytes:
            raise BundleSocialError("Instagram publishing requires an image.")
        if image_bytes:
            upload_id = self._upload_png(image_bytes, image_filename)
            if normalized == "instagram":
                data = {"type": "POST", "text": body, "uploadIds": [upload_id]}
            else:
                data = {"text": body, "uploadIds": [upload_id]}
        now = datetime.now(timezone.utc)
        payload = {
            "teamId": self.team_id,
            "title": (title or "Mirror Talk amplification")[:120],
            "referenceKey": reference_key[:128],
            "postDate": (now + timedelta(seconds=30)).isoformat().replace("+00:00", "Z"),
            "status": "SCHEDULED",
            "socialAccountTypes": [network],
            "data": {network: data},
        }
        result = self._request("POST", "post", json=payload)
        if result.get("status_code") == 409:
            existing = self._request(
                "GET", f"post/reference-key/{quote(reference_key, safe='')}"
            )
            return {"status": "existing", "post": existing}
        return {"status": "scheduled", "post": result}
