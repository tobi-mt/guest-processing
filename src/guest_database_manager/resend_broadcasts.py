"""Resend Broadcasts/Marketing client for free newsletter sending.

Resend's transactional API has a 100/day free cap, while Broadcasts are
unlimited for up to 1,000 contacts on the free Marketing plan. This module
keeps the Broadcasts-specific API calls isolated from the newsletter service.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote

import requests

from guest_database_manager.social_funnel import normalize_email
from guest_database_manager.social_text import plain_line

RESEND_API_BASE = "https://api.resend.com"
DEFAULT_SEGMENT_NAME = "Mirror Talk Newsletter"
DEFAULT_REQUEST_INTERVAL_SECONDS = 0.11


class ResendBroadcastsError(RuntimeError):
    """A resend Broadcasts/Contacts API failure."""

    def __init__(
        self, message: str, *, status_code: int = 0, code: str = "", stage: str = "",
    ):
        super().__init__(message)
        self.status_code = int(status_code or 0)
        self.code = str(code or "")
        self.stage = str(stage or "")


class ResendBroadcastsPermissionError(ResendBroadcastsError):
    """The configured Resend API key cannot manage contacts/segments/broadcasts."""


class ResendBroadcastsClient:
    """Minimal client for segments, contacts, and Broadcasts."""

    _segment_cache: Dict[tuple[str, str], str] = {}

    def __init__(
        self,
        api_key: str,
        from_email: str,
        *,
        from_name: str = "",
        segment_id: str = "",
        segment_name: str = DEFAULT_SEGMENT_NAME,
        timeout_seconds: float = 20.0,
        request_interval_seconds: float = DEFAULT_REQUEST_INTERVAL_SECONDS,
        session: Optional[requests.Session] = None,
    ):
        self.api_key = str(api_key or "").strip()
        self.from_email = plain_line(from_email)
        self.from_name = plain_line(from_name)
        self.segment_id = plain_line(segment_id)
        self.segment_name = plain_line(segment_name) or DEFAULT_SEGMENT_NAME
        self.timeout_seconds = max(5.0, float(timeout_seconds or 20.0))
        self.request_interval_seconds = max(0.0, float(request_interval_seconds or 0.0))
        self.session = session or requests.Session()
        self._last_request_at = 0.0
        if not self.api_key or not self.from_email:
            raise ResendBroadcastsError(
                "Set a Resend API key and sender email before using Broadcasts.",
                stage="configuration",
            )

    def _from_address(self) -> str:
        if self.from_name:
            return f"{self.from_name} <{self.from_email}>"
        return self.from_email

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "guest-database-manager/0.1.0",
        }

    def _request(
        self, method: str, path: str, *, params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None, stage: str = "",
        retry_rate_limit: int = 3,
    ) -> Dict[str, Any]:
        url = f"{RESEND_API_BASE}{path}"
        for attempt in range(retry_rate_limit + 1):
            wait = self.request_interval_seconds - (time.monotonic() - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
            self._last_request_at = time.monotonic()
            try:
                response = self.session.request(
                    method, url, headers=self._headers(), params=params,
                    json=json_body, timeout=self.timeout_seconds,
                )
            except requests.RequestException as exc:
                raise ResendBroadcastsError(
                    f"Resend Broadcasts could not be reached: {exc}",
                    stage=stage,
                ) from exc
            if response.status_code == 429 and attempt < retry_rate_limit:
                retry_after = 1.0
                try:
                    retry_after = float(response.headers.get("Retry-After") or 1.0)
                except (TypeError, ValueError):
                    retry_after = 1.0
                time.sleep(max(0.25, min(retry_after, 10.0)))
                continue
            if response.ok:
                if not response.content:
                    return {}
                try:
                    payload = response.json()
                except ValueError:
                    return {}
                return payload if isinstance(payload, dict) else {}
            error_payload: Dict[str, Any] = {}
            try:
                parsed = response.json()
                if isinstance(parsed, dict):
                    error_payload = parsed
            except ValueError:
                error_payload = {}
            message = plain_line(
                error_payload.get("message")
                or error_payload.get("error")
                or response.text
                or f"Resend returned HTTP {response.status_code}"
            )[:500]
            code = plain_line(error_payload.get("name") or error_payload.get("code"))
            if response.status_code in {401, 403} or code == "restricted_api_key":
                raise ResendBroadcastsPermissionError(
                    f"Resend Broadcasts permission error: {message}",
                    status_code=response.status_code,
                    code=code or "restricted_api_key",
                    stage=stage,
                )
            raise ResendBroadcastsError(
                f"Resend Broadcasts rejected {method} {path}: {message}",
                status_code=response.status_code,
                code=code,
                stage=stage,
            )
        raise ResendBroadcastsError("Resend Broadcasts rate limit persisted.", stage=stage)

    # --------------------------------------------------------------- segments
    def ensure_segment(self, segment_name: str = "") -> str:
        requested_name = plain_line(segment_name) or self.segment_name
        if requested_name == self.segment_name and self.segment_id:
            return self.segment_id
        cache_key = (self.api_key, requested_name.casefold())
        cached = self._segment_cache.get(cache_key)
        if cached:
            if requested_name == self.segment_name:
                self.segment_id = cached
            return cached
        after = ""
        for _ in range(20):
            params: Dict[str, Any] = {"limit": 100}
            if after:
                params["after"] = after
            payload = self._request("GET", "/segments", params=params, stage="segment")
            rows = payload.get("data") if isinstance(payload.get("data"), list) else []
            for segment in rows:
                if not isinstance(segment, dict):
                    continue
                if plain_line(segment.get("name")).casefold() == requested_name.casefold():
                    segment_id = plain_line(segment.get("id"))
                    if segment_id:
                        if requested_name == self.segment_name:
                            self.segment_id = segment_id
                        self._segment_cache[cache_key] = segment_id
                        return segment_id
            if not payload.get("has_more") or not rows:
                break
            after = plain_line(rows[-1].get("id"))
            if not after:
                break
        created = self._request(
            "POST", "/segments", json_body={"name": requested_name}, stage="segment",
        )
        segment_id = plain_line(created.get("id"))
        if not segment_id:
            raise ResendBroadcastsError(
                "Resend did not return an ID for the newsletter segment.", stage="segment",
            )
        if requested_name == self.segment_name:
            self.segment_id = segment_id
        self._segment_cache[cache_key] = segment_id
        return segment_id

    # --------------------------------------------------------------- contacts
    def _list_contacts(self, *, segment_id: str = "") -> List[Dict[str, Any]]:
        contacts: List[Dict[str, Any]] = []
        after = ""
        for _ in range(100):
            params: Dict[str, Any] = {"limit": 100}
            if segment_id:
                params["segment_id"] = segment_id
            if after:
                params["after"] = after
            payload = self._request("GET", "/contacts", params=params, stage="audience")
            rows = payload.get("data") if isinstance(payload.get("data"), list) else []
            contacts.extend(dict(row) for row in rows if isinstance(row, dict))
            if not payload.get("has_more") or not rows:
                break
            after = plain_line(rows[-1].get("id"))
            if not after:
                break
        return contacts

    @staticmethod
    def _split_name(name: str) -> tuple[str, str]:
        parts = plain_line(name).split()
        if not parts:
            return "", ""
        return parts[0][:100], " ".join(parts[1:])[:100]

    @staticmethod
    def _contact_path(email: str) -> str:
        return f"/contacts/{quote(str(email or '').strip(), safe='')}"

    def sync_audience(
        self,
        subscribers: Iterable[Dict[str, Any]],
        *,
        suppressed_emails: Iterable[str] = (),
        segment_name: str = "",
    ) -> Dict[str, Any]:
        """Make the Resend segment mirror the active, non-suppressed audience."""
        requested_segment_name = plain_line(segment_name) or self.segment_name
        segment_id = self.ensure_segment(requested_segment_name)
        desired: Dict[str, Dict[str, Any]] = {}
        for row in subscribers or []:
            email = plain_line(row.get("email") if isinstance(row, dict) else "")
            normalized = normalize_email(email)
            if normalized and normalized not in desired:
                desired[normalized] = {
                    "email": email,
                    "first_name": plain_line(
                        row.get("first_name") if isinstance(row, dict) else ""
                    ) or self._split_name(row.get("name") if isinstance(row, dict) else "")[0],
                    "last_name": plain_line(
                        row.get("last_name") if isinstance(row, dict) else ""
                    ) or self._split_name(row.get("name") if isinstance(row, dict) else "")[1],
                }
        suppressed = {
            normalize_email(value) for value in (suppressed_emails or []) if normalize_email(value)
        }
        all_contacts = {
            normalize_email(contact.get("email")): contact
            for contact in self._list_contacts()
            if normalize_email(contact.get("email"))
        }
        segment_contacts = {
            normalize_email(contact.get("email")): contact
            for contact in self._list_contacts(segment_id=segment_id)
            if normalize_email(contact.get("email"))
        }
        remote_unsubscribed = sorted({
            email for email, contact in all_contacts.items()
            if bool(contact.get("unsubscribed"))
        })
        remote_unsubscribed_set = set(remote_unsubscribed)
        created = updated = added_to_segment = removed_from_segment = 0
        unsubscribed_locally_marked = 0

        # Remove suppressed/unsubscribed people from the sending segment and
        # reflect local suppressions in Resend's global contact status.
        for email in sorted(suppressed | remote_unsubscribed_set):
            if not email:
                continue
            contact = all_contacts.get(email)
            if contact and not bool(contact.get("unsubscribed")):
                try:
                    self._request(
                        "PATCH", self._contact_path(contact.get("email") or email),
                        json_body={"unsubscribed": True}, stage="audience",
                    )
                    unsubscribed_locally_marked += 1
                except ResendBroadcastsPermissionError:
                    raise
                except ResendBroadcastsError:
                    pass
            if email in segment_contacts:
                try:
                    self._request(
                        "DELETE",
                        f"{self._contact_path(contact.get('email') if contact else email)}/segments/{segment_id}",
                        stage="audience",
                    )
                    removed_from_segment += 1
                except ResendBroadcastsError as exc:
                    if exc.status_code == 404:
                        pass
                    else:
                        raise
                segment_contacts.pop(email, None)

        for normalized, row in desired.items():
            if normalized in suppressed or normalized in remote_unsubscribed_set:
                continue
            email = row["email"]
            first_name = row["first_name"]
            last_name = row["last_name"]
            contact = all_contacts.get(normalized)
            if not contact:
                self._request(
                    "POST", "/contacts",
                    json_body={
                        "email": email,
                        "first_name": first_name or None,
                        "last_name": last_name or None,
                        "unsubscribed": False,
                        "segments": [{"id": segment_id}],
                    },
                    stage="audience",
                )
                created += 1
                continue
            patch: Dict[str, Any] = {}
            if first_name and plain_line(contact.get("first_name")) != first_name:
                patch["first_name"] = first_name
            if last_name and plain_line(contact.get("last_name")) != last_name:
                patch["last_name"] = last_name
            if patch:
                self._request(
                    "PATCH", self._contact_path(contact.get("email") or email),
                    json_body=patch, stage="audience",
                )
                updated += 1
            if normalized not in segment_contacts:
                self._request(
                    "POST",
                    f"{self._contact_path(contact.get('email') or email)}/segments/{segment_id}",
                    stage="audience",
                )
                added_to_segment += 1

        # Remove contacts that are still in the segment but should not receive.
        for normalized, contact in segment_contacts.items():
            if normalized in desired and normalized not in suppressed and normalized not in remote_unsubscribed_set:
                continue
            try:
                self._request(
                    "DELETE",
                    f"{self._contact_path(contact.get('email') or normalized)}/segments/{segment_id}",
                    stage="audience",
                )
                removed_from_segment += 1
            except ResendBroadcastsError as exc:
                if exc.status_code == 404:
                    pass
                else:
                    raise

        return {
            "segment_id": segment_id,
            "segment_name": requested_segment_name,
            "desired_subscribers": len([
                email for email in desired
                if email not in suppressed and email not in remote_unsubscribed_set
            ]),
            "remote_unsubscribed": remote_unsubscribed,
            "created": created,
            "updated": updated,
            "added_to_segment": added_to_segment,
            "removed_from_segment": removed_from_segment,
            "unsubscribed_marked": unsubscribed_locally_marked,
        }

    # -------------------------------------------------------------- broadcasts
    def create_broadcast(
        self, *, segment_id: str, subject: str, html: str, text: str, name: str = "",
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "segment_id": segment_id,
            "from": self._from_address(),
            "subject": subject,
            "html": html,
            "text": text,
        }
        if name:
            payload["name"] = plain_line(name)[:200]
        return self._request("POST", "/broadcasts", json_body=payload, stage="broadcast")

    def send_broadcast(self, broadcast_id: str) -> Dict[str, Any]:
        return self._request(
            "POST", f"/broadcasts/{quote(str(broadcast_id), safe='')}/send",
            json_body={}, stage="broadcast",
        )

    def get_broadcast(self, broadcast_id: str) -> Dict[str, Any]:
        return self._request(
            "GET", f"/broadcasts/{quote(str(broadcast_id), safe='')}", stage="broadcast",
        )

    def list_broadcast_recipients(
        self, broadcast_id: str, event_type: str, *, limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """List recipients for one Broadcast event type (opened, clicked, bounced, ...)."""
        allowed = {
            "sent", "delivered", "opened", "clicked", "bounced",
            "complained", "unsubscribed", "suppressed",
        }
        if event_type not in allowed:
            raise ResendBroadcastsError(
                f"Unsupported broadcast recipient event type: {event_type}", stage="engagement",
            )
        rows: List[Dict[str, Any]] = []
        after = ""
        for _ in range(100):
            params: Dict[str, Any] = {"type": event_type, "limit": max(1, min(100, int(limit)))}
            if after:
                params["after"] = after
            payload = self._request(
                "GET",
                f"/broadcasts/{quote(str(broadcast_id), safe='')}/recipients",
                params=params, stage="engagement",
            )
            data = payload.get("data") if isinstance(payload.get("data"), list) else []
            rows.extend(dict(item) for item in data if isinstance(item, dict))
            if not payload.get("has_more") or not data:
                break
            after = plain_line(data[-1].get("id"))
            if not after:
                break
        return rows
