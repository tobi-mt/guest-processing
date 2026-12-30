"""External alert routing for operational failures (webhook/Slack-compatible)."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict

import requests

logger = logging.getLogger(__name__)
ALERT_WEBHOOK_ENV = "MIRROR_TALK_ALERT_WEBHOOK_URL"


def alert_webhook_configured() -> bool:
    return bool(os.environ.get(ALERT_WEBHOOK_ENV, "").strip())


def send_alert(*, title: str, message: str, severity: str = "warning", context: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """POST a compact alert. No-op when no webhook is configured; never raises."""
    url = os.environ.get(ALERT_WEBHOOK_ENV, "").strip()
    if not url:
        return {"sent": False, "reason": "not_configured"}
    payload = {
        "text": f"[{severity.upper()}] {title}: {message}",
        "title": str(title)[:160],
        "message": str(message)[:1000],
        "severity": str(severity or "warning")[:20],
        "context": context or {},
    }
    try:
        response = requests.post(url, json=payload, timeout=8)
        response.raise_for_status()
        return {"sent": True, "status_code": response.status_code}
    except requests.RequestException as exc:
        logger.warning("Alert webhook delivery failed: %s", exc.__class__.__name__)
        return {"sent": False, "reason": "request_failed"}
