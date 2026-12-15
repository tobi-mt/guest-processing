"""Canonical, read-only workflow projections for the three private workspaces.

The persisted lifecycle fields remain the source of truth.  This module turns
those fields into one user-facing stage and one recommended next action without
mutating records during reads.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import urlencode


WORKFLOW_STAGES = (
    "review",
    "needs_information",
    "accepted",
    "interview_scheduled",
    "interview_completed",
    "production",
    "ready_to_schedule",
    "scheduled_release",
    "released",
    "closed",
)


def _text(value: object) -> str:
    return str(value or "").strip()


def _state(value: object) -> str:
    return _text(value).lower()


def _parse_datetime(value: object) -> datetime | None:
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _action(key: str, label: str, reason: str, href: str, *, domain: str) -> dict[str, str]:
    return {"key": key, "label": label, "reason": reason, "href": href, "domain": domain}


def build_guest_workflow(
    guest: Mapping[str, Any],
    application: Mapping[str, Any] | None,
    interviews: Sequence[Mapping[str, Any]],
    episodes: Sequence[Mapping[str, Any]],
    *,
    reference: datetime | None = None,
) -> dict[str, Any]:
    """Return the canonical cross-workspace stage for one guest."""
    now = reference or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    name = _text(guest.get("full_name") or guest.get("name"))
    email = _text(guest.get("email"))
    query = name or email
    guest_id = int(guest.get("id") or 0)
    active_interviews = [item for item in interviews if _state(item.get("status")) != "cancelled"]
    future_interviews = [
        item for item in active_interviews
        if (_parse_datetime(item.get("scheduled_for")) or datetime.min.replace(tzinfo=timezone.utc)) >= now
        and _state(item.get("status")) == "scheduled"
    ]
    completed_interviews = [
        item for item in active_interviews
        if _state(item.get("status")) == "completed"
        or ((_parse_datetime(item.get("scheduled_for")) or datetime.max.replace(tzinfo=timezone.utc)) < now)
    ]
    released = [item for item in episodes if _state(item.get("release_status")) == "released"]
    scheduled = [item for item in episodes if _state(item.get("release_status")) == "scheduled"]
    active_episodes = [item for item in episodes if _state(item.get("release_status")) != "released"]
    application_status = _state((application or {}).get("status"))
    decision_status = _state(guest.get("email_status"))

    if released:
        episode = max(released, key=lambda item: int(item.get("id") or 0))
        stage = "released"
        action = _action(
            "review_release_followup", "Review release follow-up",
            "The episode is published; confirm guest communication and distribution are complete.",
            f"/planning?{urlencode({'episode_id': episode.get('id'), 'tab': 'release_planning'})}", domain="episode",
        )
    elif scheduled:
        episode = min(scheduled, key=lambda item: _parse_datetime(item.get("release_date")) or datetime.max.replace(tzinfo=timezone.utc))
        stage = "scheduled_release"
        action = _action(
            "verify_release", "Verify the release plan",
            "A release date exists; review readiness and the guest heads-up.",
            f"/planning?{urlencode({'episode_id': episode.get('id'), 'tab': 'release_planning'})}", domain="episode",
        )
    elif active_episodes:
        episode = max(active_episodes, key=lambda item: int(item.get("id") or 0))
        production = _state(episode.get("production_status"))
        promotion = _state(episode.get("promotion_status"))
        stage = "ready_to_schedule" if production == "ready" and promotion == "ready" else "production"
        action = _action(
            "schedule_release" if stage == "ready_to_schedule" else "continue_production",
            "Choose a release slot" if stage == "ready_to_schedule" else "Continue production",
            "Production and promotion are ready." if stage == "ready_to_schedule" else "Finish the editorial and promotional work before scheduling.",
            f"/planning?{urlencode({'episode_id': episode.get('id'), 'tab': 'release_planning'})}", domain="episode",
        )
    elif completed_interviews:
        interview = max(completed_interviews, key=lambda item: int(item.get("id") or 0))
        stage = "interview_completed"
        action = _action(
            "complete_and_plan", "Create the episode plan",
            "The conversation is recorded; carry its known details into production.",
            f"/operations?{urlencode({'q': query, 'preset': 'recently_completed'})}", domain="interview",
        )
    elif future_interviews:
        interview = min(future_interviews, key=lambda item: _parse_datetime(item.get("scheduled_for")) or datetime.max.replace(tzinfo=timezone.utc))
        confirmed = _state(interview.get("confirmation_status")) == "confirmed"
        stage = "interview_scheduled"
        action = _action(
            "prepare_interview" if confirmed else "confirm_booking",
            "Prepare the interview" if confirmed else "Confirm the booking",
            "The booking is confirmed; prepare the conversation." if confirmed else "Confirm the guest and calendar details before preparation.",
            f"/operations?{urlencode({'q': query})}", domain="interview",
        )
    elif application_status == "needs_information":
        stage = "needs_information"
        action = _action(
            "review_information", "Review requested information",
            "The guest was asked for more information; review any new response before deciding.",
            f"/dashboard?{urlencode({'q': query})}", domain="guest",
        )
    elif decision_status in {"accepted", "processed"} or application_status == "accepted":
        stage = "accepted"
        params = {"new": "1", "guest_id": guest_id, "guest_name": name, "guest_email": email}
        action = _action(
            "schedule_interview", "Schedule the interview",
            "The guest is accepted; carry their identity into a new booking.",
            f"/operations?{urlencode(params)}", domain="interview",
        )
    elif decision_status in {"rejected", "skipped"} or application_status in {"declined", "withdrawn"}:
        stage = "closed"
        action = _action(
            "review_history", "Review decision history",
            "This intake is closed; its history remains available for audit and recovery.",
            f"/dashboard?{urlencode({'q': query})}", domain="guest",
        )
    else:
        stage = "review"
        action = _action(
            "review_application", "Review application",
            "Review the evidence, then make the human approval decision.",
            f"/dashboard?{urlencode({'q': query})}", domain="guest",
        )

    return {
        "stage": stage,
        "stage_index": WORKFLOW_STAGES.index(stage),
        "stage_count": len(WORKFLOW_STAGES),
        "next_action": action,
        "counts": {
            "interviews": len(active_interviews),
            "episodes": len(episodes),
            "future_interviews": len(future_interviews),
            "completed_interviews": len(completed_interviews),
        },
    }


def build_interview_workflow(
    interview: Mapping[str, Any],
    episode: Mapping[str, Any] | None,
    *,
    reference: datetime | None = None,
) -> dict[str, Any]:
    """Return one primary action for an interview card."""
    now = reference or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    status = _state(interview.get("status"))
    confirmation = _state(interview.get("confirmation_status"))
    scheduled_for = _parse_datetime(interview.get("scheduled_for"))
    # Cancellation is terminal for the interview even when inconsistent legacy
    # data still links an episode. Recovery must be explicit; a stale link must
    # never turn a cancelled booking into active preparation or production work.
    if status == "cancelled":
        action = _action(
            "reschedule_booking",
            "Reschedule or reopen booking",
            "Choose a new time and explicitly return the cancelled booking to the scheduled state.",
            "",
            domain="interview",
        )
        stage = "closed"
    elif episode:
        action = _action(
            "open_planning",
            "Continue in Planning",
            "The production record already exists.",
            f"/planning?episode_id={episode.get('id')}&source=operations&action=thank_you",
            domain="episode",
        )
        stage = "production"
    elif status == "completed" or (scheduled_for and scheduled_for < now and status == "scheduled"):
        action = _action("complete_and_plan", "Complete & create episode", "Carry the booking details into production without retyping them.", "", domain="interview")
        stage = "interview_completed"
    elif confirmation != "confirmed":
        action = _action("confirm_booking", "Mark confirmed", "Confirm the booking before preparing reminders and interview materials.", "", domain="interview")
        stage = "interview_scheduled"
    else:
        action = _action("prepare_interview", "Prepare interview", "The booking is confirmed; prepare questions and the manuscript.", "", domain="interview")
        stage = "interview_scheduled"
    return {"stage": stage, "next_action": action}


def build_episode_workflow(episode: Mapping[str, Any], *, reference: datetime | None = None) -> dict[str, Any]:
    """Return one primary action for an episode card."""
    now = reference or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    release = _state(episode.get("release_status"))
    production = _state(episode.get("production_status"))
    promotion = _state(episode.get("promotion_status"))
    release_date = _parse_datetime(episode.get("release_date"))
    if release == "released":
        stage, action = "released", _action("review_release_followup", "Review post-release workflow", "Confirm guest follow-up and distribution are complete.", "", domain="episode")
    elif release == "scheduled" and (production != "ready" or promotion != "ready"):
        stage, action = "scheduled_release", _action("resolve_blockers", "Resolve release blockers", "A release date exists, but production or promotion is not ready.", "", domain="episode")
    elif release == "scheduled" and release_date and release_date <= now:
        stage, action = "scheduled_release", _action("mark_released", "Confirm publication", "The scheduled release time has arrived and readiness gates pass.", "", domain="episode")
    elif release == "scheduled":
        stage, action = "scheduled_release", _action("verify_release", "Verify the release plan", "Review the scheduled slot and guest heads-up.", "", domain="episode")
    elif production == "ready" and promotion == "ready":
        stage, action = "ready_to_schedule", _action("schedule_release", "Choose a release slot", "Production and promotional assets are ready.", "", domain="episode")
    elif promotion == "needs_assets":
        stage, action = "production", _action("complete_assets", "Complete promotional assets", "Promotional assets are blocking release readiness.", "", domain="episode")
    elif production in {"recorded", "editing"}:
        label = "Start production" if production == "recorded" else "Advance the edit"
        stage, action = "production", _action("advance_production", label, f"The episode is currently {production}.", "", domain="episode")
    else:
        stage, action = "production", _action("complete_setup", "Complete episode setup", "Confirm the working title and production details.", "", domain="episode")
    return {"stage": stage, "next_action": action}
