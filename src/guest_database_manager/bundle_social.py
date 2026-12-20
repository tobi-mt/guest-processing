"""Bundle.social publishing connector for approved Mirror Talk campaigns."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, Dict, Optional
from urllib.parse import quote

import requests
from PIL import Image

from guest_database_manager.social_text import clean_post_text, plain_line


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

    @staticmethod
    def _jpeg_bytes(content: bytes, *, quality: int = 92) -> bytes:
        """Convert a rendered PNG slide to JPEG for networks that only accept JPEG/WebP."""
        try:
            image = Image.open(BytesIO(content)).convert("RGB")
            output = BytesIO()
            image.save(output, format="JPEG", quality=quality, optimize=True)
            return output.getvalue()
        except Exception as exc:
            raise BundleSocialError("An image could not be prepared for this platform.") from exc

    def _upload_png(self, content: bytes, filename: str, *, content_type: str = "image/png") -> str:
        try:
            response = requests.post(
                f"{self.base_url}/upload/",
                headers={"x-api-key": self.api_key, "Accept": "application/json"},
                data={"teamId": self.team_id},
                files={"file": (filename, content, content_type)},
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
        body = clean_post_text(text)
        if not body:
            raise BundleSocialError("A caption is required before publishing.")
        clean_title = plain_line(title) or "Mirror Talk"
        if normalized == "instagram":
            data: Dict[str, Any] = {
                "type": "REEL", "text": body[:2200],
                "uploadIds": [upload_id], "shareToFeed": True,
            }
        elif normalized == "youtube":
            data = {
                "type": "SHORT",
                "text": clean_title[:100],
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
            "title": (clean_title or "Mirror Talk clip")[:120],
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

    # Bundle.social caps per network; LinkedIn multi-image is unreliable in
    # its current integration ("Image was not uploaded"), so it receives the
    # square/landscape cover artwork while the other networks get the carousel.
    IMAGE_LIMITS = {"linkedin": 1, "x": 4, "bluesky": 4, "tiktok": 35}

    def create_post(
        self,
        platform: str,
        text: str,
        *,
        reference_key: str,
        title: str,
        image_bytes: Optional[bytes] = None,
        images: Optional[list[bytes]] = None,
        alt_texts: Optional[list[str]] = None,
        image_filename: str = "mirror-talk-quote-card.png",
    ) -> Dict[str, Any]:
        """Publish one approved draft with one image or a multi-image carousel."""
        normalized = platform.strip().lower()
        network = PLATFORM_MAP.get(normalized)
        if not network:
            raise BundleSocialError("Unsupported publishing platform.")
        if normalized == "youtube":
            raise BundleSocialError(
                "YouTube auto-publish requires a video upload. Use the YouTube draft manually until video assets are available."
            )
        if normalized == "tiktok" and not (images or image_bytes):
            raise BundleSocialError(
                "TikTok auto-publish requires an image carousel or video upload. Use the TikTok draft manually until media is available."
            )
        if normalized == "reddit":
            raise BundleSocialError(
                "Reddit publishing requires a subreddit and flair selection. Use the Reddit draft manually until a subreddit is configured."
            )
        body = clean_post_text(text)
        if not body:
            raise BundleSocialError("A draft is required before publishing.")
        clean_title = plain_line(title) or "Mirror Talk amplification"
        if normalized == "x":
            body = _fit_twitter(body, "")
        elif normalized == "threads":
            body = body[:500]
        elif normalized == "bluesky":
            body = body[:300]
        elif normalized == "linkedin":
            body = body[:3000]
        elif normalized == "instagram":
            body = body[:2200]
        elif normalized == "tiktok":
            body = body[:4000]
        media: list[bytes] = []
        if images:
            media = [bytes(item) for item in images if item]
        elif image_bytes:
            media = [bytes(image_bytes)]
        max_images = self.IMAGE_LIMITS.get(normalized, 10 if normalized in {"instagram", "facebook", "threads"} else 1)
        media = media[:max_images]
        clean_alts = [
            plain_line(item)[:1000]
            for item in (alt_texts or [])[: len(media)]
        ]
        clean_alts += [""] * (len(media) - len(clean_alts))
        data: Dict[str, Any] = {"text": body}
        if normalized == "instagram" and not media:
            raise BundleSocialError("Instagram publishing requires an image.")
        if media:
            upload_ids: list[str] = []
            for index, payload in enumerate(media):
                if normalized == "tiktok":
                    jpeg = self._jpeg_bytes(payload)
                    filename = f"mirror-talk-tiktok-{index + 1:02d}.jpg"
                    upload_ids.append(self._upload_png(jpeg, filename, content_type="image/jpeg"))
                else:
                    filename = image_filename if index == 0 else f"mirror-talk-carousel-{index + 1:02d}.png"
                    upload_ids.append(self._upload_png(payload, filename))
            if normalized == "instagram":
                if len(upload_ids) > 1:
                    data = {
                        "type": "POST",
                        "text": body,
                        "uploadIds": upload_ids,
                        "carouselItems": [
                            {"uploadId": upload_id, **({"altText": alt} if alt else {})}
                            for upload_id, alt in zip(upload_ids, clean_alts)
                        ],
                    }
                else:
                    data = {"type": "POST", "text": body, "uploadIds": upload_ids}
                    if clean_alts and clean_alts[0]:
                        data["altText"] = clean_alts[0]
            elif normalized == "tiktok":
                data = {
                    "type": "IMAGE",
                    "text": body,
                    "title": clean_title[:90],
                    "privacy": "PUBLIC_TO_EVERYONE",
                    "uploadIds": upload_ids,
                    "photoCoverIndex": 0,
                }
            else:
                data = {"text": body, "uploadIds": upload_ids}
        now = datetime.now(timezone.utc)
        payload = {
            "teamId": self.team_id,
            "title": clean_title[:120],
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
