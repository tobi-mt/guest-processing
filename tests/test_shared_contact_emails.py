import sqlite3

from guest_database_manager.maintenance import build_integrity_report
from guest_database_manager.web_interface import GuestWebService


def _insert_guest(db_path, full_name, email):
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO guests
               (full_name, name, email, normalized_name, normalized_email, identity_status)
               VALUES (?, ?, ?, ?, ?, 'active')""",
            (full_name, full_name, email, full_name.strip().casefold(), email.strip().casefold()),
        )
        conn.commit()
        return int(cursor.lastrowid)


def test_shared_inbox_confirmation_preserves_distinct_guests_and_clears_duplicate_warning(temp_db):
    service = GuestWebService(temp_db.db_path)
    first_id = _insert_guest(temp_db.db_path, "Agency Guest One", "Bookings@Agency.example")
    second_id = _insert_guest(temp_db.db_path, "Agency Guest Two", "bookings@agency.example")

    groups = service.database.list_identity_merge_candidates()
    assert any(group["match_value"] == "bookings@agency.example" for group in groups)
    report = build_integrity_report(temp_db.db_path)
    assert report["findings"]["duplicate_guest_emails"] == 1

    confirmed = service.database.confirm_shared_contact_email(
        "Bookings@Agency.example",
        actor="operator",
        reason="Verified shared agency booking inbox with two distinct named guests.",
        label="Agency bookings",
    )
    assert confirmed["normalized_email"] == "bookings@agency.example"
    assert service.database.list_identity_merge_candidates() == []
    report = build_integrity_report(temp_db.db_path)
    assert report["findings"]["duplicate_guest_emails"] == 0
    assert report["counts"]["shared_contact_emails"] == 1
    assert report["counts"]["guests"] == 2

    active_ids = {guest["id"] for guest in service.database.get_all_guests()}
    assert {first_id, second_id} <= active_ids
    assert service.database.get_guest_by_id(first_id)["identity_status"] == "active"
    assert service.database.get_guest_by_id(second_id)["identity_status"] == "active"

    assert service.database.remove_shared_contact_email(
        "bookings@agency.example", actor="operator", reason="Re-review requested"
    ) is True
    assert any(
        group["match_value"] == "bookings@agency.example"
        for group in service.database.list_identity_merge_candidates()
    )


def test_other_duplicate_groups_remain_reviewable_after_shared_inbox_confirmation(temp_db):
    service = GuestWebService(temp_db.db_path)
    _insert_guest(temp_db.db_path, "Shared Inbox Guest", "desk@agency.example")
    _insert_guest(temp_db.db_path, "Another Shared Guest", "desk@agency.example")
    _insert_guest(temp_db.db_path, "Unconfirmed Guest One", "other@agency.example")
    _insert_guest(temp_db.db_path, "Unconfirmed Guest Two", "other@agency.example")

    service.database.confirm_shared_contact_email(
        "desk@agency.example", actor="operator", reason="Shared desk inbox"
    )
    groups = service.database.list_identity_merge_candidates()
    assert not any(group["match_value"] == "desk@agency.example" for group in groups)
    other = next(group for group in groups if group["match_value"] == "other@agency.example")
    assert other["match_type"] == "exact_email"
    assert len(other["guests"]) == 2
