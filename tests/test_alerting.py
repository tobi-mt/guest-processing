from guest_database_manager import alerting


def test_alert_is_noop_without_webhook(monkeypatch):
    monkeypatch.delenv(alerting.ALERT_WEBHOOK_ENV, raising=False)
    assert alerting.alert_webhook_configured() is False
    assert alerting.send_alert(title="Test", message="No route") == {"sent": False, "reason": "not_configured"}


def test_alert_posts_structured_payload_when_configured(monkeypatch):
    captured = {}

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

    def fake_post(url, json=None, timeout=None):
        captured.update({"url": url, "json": json, "timeout": timeout})
        return Response()

    monkeypatch.setenv(alerting.ALERT_WEBHOOK_ENV, "https://hooks.example.test/alert")
    monkeypatch.setattr(alerting.requests, "post", fake_post)
    result = alerting.send_alert(title="Worker failure", message="boom", severity="critical", context={"worker": "x"})
    assert result == {"sent": True, "status_code": 200}
    assert captured["url"] == "https://hooks.example.test/alert"
    assert captured["json"]["severity"] == "critical"
    assert "Worker failure" in captured["json"]["text"]
