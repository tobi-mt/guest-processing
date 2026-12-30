import pytest

from guest_database_manager.social_funnel import FunnelStore


def test_subscribe_requires_confirmation_and_confirm_creates_subscriber_once(temp_db):
    funnel = FunnelStore(temp_db.db_path)
    pending = funnel.subscribe(
        email="optin@example.com", name="Opt In", episode_id=0, source="listen-page",
        visitor_hash="v1", campaign="launch", cta_arm="subscribe_alerts", platform="linkedin",
    )
    assert pending["status"] == "pending_confirmation"
    token = pending["confirmation_token"]
    with temp_db._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM newsletter_subscribers WHERE normalized_email='optin@example.com'").fetchone()[0] == 0
    result = funnel.confirm_subscription(token)
    assert result["status"] == "confirmed" and result["new"] is True
    with temp_db._connect() as conn:
        row = conn.execute("SELECT status, consent_basis FROM newsletter_subscribers WHERE normalized_email='optin@example.com'").fetchone()
        assert row == ("subscribed", "double_opt_in")
        event = conn.execute("SELECT platform, metadata_json FROM funnel_events WHERE event_type='email_signup' ORDER BY id DESC LIMIT 1").fetchone()
        assert event[0] == "linkedin"
        assert '"double_opt_in": true' in event[1]
    again = funnel.confirm_subscription(token)
    assert again["status"] == "already_confirmed"


def test_double_opt_in_rejects_bad_token_and_unsubscribed_address(temp_db):
    funnel = FunnelStore(temp_db.db_path)
    with pytest.raises(ValueError, match="invalid"):
        funnel.confirm_subscription("not-a-real-token-value-123456")
    pending = funnel.subscribe(email="blocked@example.com", name="Blocked")
    with temp_db._connect() as conn:
        conn.execute(
            """INSERT INTO newsletter_subscribers (email, normalized_email, name, status, consent_basis)
               VALUES ('blocked@example.com', 'blocked@example.com', 'Blocked', 'unsubscribed', 'explicit_opt_in')"""
        )
        conn.commit()
    with pytest.raises(ValueError, match="unsubscribed"):
        funnel.confirm_subscription(pending["confirmation_token"])


def test_subscribe_does_not_resend_for_already_subscribed(temp_db):
    funnel = FunnelStore(temp_db.db_path)
    pending = funnel.subscribe(email="existing@example.com", name="Existing")
    funnel.confirm_subscription(pending["confirmation_token"])
    result = funnel.subscribe(email="existing@example.com", name="Existing")
    assert result == {"status": "already_subscribed", "new": False}
