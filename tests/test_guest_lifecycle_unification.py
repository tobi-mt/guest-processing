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


def test_agency_representative_is_cced_only_after_referred_guest_applies(monkeypatch, temp_db):
    service = GuestWebService(temp_db.db_path)
    monkeypatch.setattr(service, "_send_guest_self_application_request_email", lambda *a, **k: None)
    monkeypatch.setattr(service, "_send_intake_confirmation_email", lambda *a, **k: None)
    referred = service.create_intake_submission({
        "application_role": "on_behalf",
        "agency_name": "Bright Talent Agency",
        "agency_email": "agent@brighttalent.example",
        "represented_guest_name": "Amar Referral",
        "represented_guest_email": "amar-referral@example.com",
    })
    assert temp_db.list_guest_communication_contacts(referred["id"]) == []

    completed = service.create_intake_submission({
        "application_role": "self",
        "self_attestation": "yes",
        "full_name": "Amar Referral",
        "email": "amar-referral@example.com",
        "background": "I help leaders build resilient, thoughtful organizations through research and coaching.",
        "profession": "Author, researcher, and leadership coach working with purpose-driven teams.",
        "motivation": "Helping people find hope and language for difficult seasons motivates my work and life.",
        "life_experiences": "Grief, recovery, and rebuilding community after loss shaped my commitment to honest healing.",
        "core_values": "Compassion, courage, curiosity, and integrity guide my decisions and relationships.",
        "alignment": "Yes — I believe honest, reflective conversations help people feel seen and less alone.",
        "passionate_topics": "Resilience, leadership, purpose, and sustainable personal growth.",
        "message": "Small intentional practices can create lasting change in people and organizations.",
    })
    assert completed["id"] == referred["id"]
    contacts = temp_db.list_guest_communication_contacts(referred["id"])
    assert [(c["name"], c["email"], c["role"], c["source"]) for c in contacts] == [
        ("Bright Talent Agency", "agent@brighttalent.example", "representative", "verified_agency_referral")
    ]
    assert service._representative_cc_recipients(completed, email_type="booking_confirmation") == [
        "agent@brighttalent.example"
    ]
