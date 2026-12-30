import pytest

from guest_database_manager.web_interface import GuestWebService, WebInterfaceError


def test_application_status_and_legacy_projection_stay_in_sync(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({
        "full_name": "Lifecycle Guest", "email": "lifecycle@example.com",
        "website": "https://lifecycle.example",
    })
    application = service.update_guest_application_status(guest["id"], "accepted", actor="tester")
    assert application["status"] == "accepted"
    saved = service.database.get_guest_by_id(guest["id"])
    assert saved["email_status"] == "accepted"
    assert saved["is_processed"] == 1
    token = service._ensure_guest_booking_token(guest["id"])
    assert service.get_public_booking_context(token)["guest_name"] == "Lifecycle Guest"


def test_invalid_transition_does_not_partially_mutate_guest_or_application(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({
        "full_name": "Stable Guest", "email": "stable@example.com",
        "website": "https://stable.example",
    })
    service.update_guest_status(guest["id"], "accepted")
    with pytest.raises(WebInterfaceError):
        service.update_guest_status(guest["id"], "rejected")
    saved = service.database.get_guest_by_id(guest["id"])
    latest = service.database.list_latest_guest_applications()[guest["id"]]
    assert saved["email_status"] == "accepted"
    assert latest["status"] == "accepted"


def test_needs_information_clears_legacy_decision_projection(temp_db):
    service = GuestWebService(temp_db.db_path)
    guest = service.create_guest({"full_name": "Info Guest", "email": "info@example.com"})
    service.update_guest_application_status(guest["id"], "needs_information", reason="Need dates")
    saved = service.database.get_guest_by_id(guest["id"])
    latest = service.database.list_latest_guest_applications()[guest["id"]]
    assert latest["status"] == "needs_information"
    assert saved["email_status"] is None
    assert saved["is_processed"] == 0
