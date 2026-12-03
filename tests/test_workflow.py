from datetime import datetime, timedelta, timezone

from guest_database_manager.workflow import (
    WORKFLOW_STAGES,
    build_episode_workflow,
    build_guest_workflow,
    build_interview_workflow,
)


NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def test_guest_workflow_covers_the_canonical_state_sequence() -> None:
    guest = {"id": 7, "full_name": "Amina Hart", "email": "amina@example.com"}
    submitted = build_guest_workflow(guest, {"status": "submitted"}, [], [], reference=NOW)
    assert submitted["stage"] == "review"
    assert submitted["next_action"]["key"] == "review_application"

    waiting = build_guest_workflow(guest, {"status": "needs_information"}, [], [], reference=NOW)
    assert waiting["stage"] == "needs_information"

    accepted = build_guest_workflow({**guest, "email_status": "accepted"}, {"status": "accepted"}, [], [], reference=NOW)
    assert accepted["stage"] == "accepted"
    assert "guest_id=7" in accepted["next_action"]["href"]

    interview = {"id": 9, "status": "scheduled", "confirmation_status": "confirmed", "scheduled_for": (NOW + timedelta(days=2)).isoformat()}
    booked = build_guest_workflow(guest, {"status": "accepted"}, [interview], [], reference=NOW)
    assert booked["stage"] == "interview_scheduled"
    assert booked["next_action"]["key"] == "prepare_interview"

    completed = build_guest_workflow(guest, None, [{**interview, "status": "completed"}], [], reference=NOW)
    assert completed["stage"] == "interview_completed"

    episode = {"id": 12, "release_status": "unplanned", "production_status": "editing", "promotion_status": "needs_assets"}
    production = build_guest_workflow(guest, None, [], [episode], reference=NOW)
    assert production["stage"] == "production"

    ready = build_guest_workflow(guest, None, [], [{**episode, "production_status": "ready", "promotion_status": "ready"}], reference=NOW)
    assert ready["stage"] == "ready_to_schedule"

    scheduled = build_guest_workflow(guest, None, [], [{**episode, "release_status": "scheduled"}], reference=NOW)
    assert scheduled["stage"] == "scheduled_release"

    released = build_guest_workflow(guest, None, [], [{**episode, "release_status": "released"}], reference=NOW)
    assert released["stage"] == "released"

    closed = build_guest_workflow({**guest, "email_status": "rejected"}, {"status": "declined"}, [], [], reference=NOW)
    assert closed["stage"] == "closed"
    assert set(item["stage"] for item in (submitted, waiting, accepted, booked, completed, production, ready, scheduled, released, closed)) == set(WORKFLOW_STAGES)


def test_interview_workflow_exposes_one_primary_action() -> None:
    pending = build_interview_workflow(
        {"id": 1, "status": "scheduled", "confirmation_status": "pending", "scheduled_for": (NOW + timedelta(days=1)).isoformat()},
        None,
        reference=NOW,
    )
    assert pending["next_action"]["key"] == "confirm_booking"

    completed = build_interview_workflow(
        {"id": 1, "status": "completed", "confirmation_status": "confirmed", "scheduled_for": NOW.isoformat()},
        None,
        reference=NOW,
    )
    assert completed["next_action"]["key"] == "complete_and_plan"
    assert build_interview_workflow({"id": 1}, {"id": 22}, reference=NOW)["next_action"]["key"] == "open_planning"

    cancelled = build_interview_workflow(
        {"id": 1, "status": "cancelled", "confirmation_status": "declined"},
        None,
        reference=NOW,
    )
    assert cancelled["stage"] == "closed"
    assert cancelled["next_action"]["key"] == "reschedule_booking"

    cancelled_with_stale_episode = build_interview_workflow(
        {"id": 1, "status": "cancelled", "confirmation_status": "declined"},
        {"id": 22},
        reference=NOW,
    )
    assert cancelled_with_stale_episode["stage"] == "closed"
    assert cancelled_with_stale_episode["next_action"]["key"] == "reschedule_booking"


def test_episode_workflow_enforces_readiness_before_release() -> None:
    blocked = build_episode_workflow(
        {"release_status": "scheduled", "production_status": "editing", "promotion_status": "needs_assets"},
        reference=NOW,
    )
    assert blocked["next_action"]["key"] == "resolve_blockers"

    ready = build_episode_workflow(
        {"release_status": "unplanned", "production_status": "ready", "promotion_status": "ready"},
        reference=NOW,
    )
    assert ready["stage"] == "ready_to_schedule"
    assert ready["next_action"]["key"] == "schedule_release"
