import sqlite3
from datetime import datetime, timedelta, timezone

from guest_database_manager.web_interface import GuestWebService


def _recent_release_date(days_ago=2):
    return (datetime.now(timezone.utc).date() - timedelta(days=days_ago)).isoformat()


def _released_episode(service, *, days_ago=2, title="Automated Followthrough Episode"):
    return service.create_episode({
        "guest_name": "Release Followthrough Guest",
        "episode_title": title,
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "release_date": _recent_release_date(days_ago),
    })


def _planning_episode(service, episode_id):
    payload = service.list_planning(force_refresh=True)
    return next(item for item in payload["episodes"] if int(item["id"]) == int(episode_id))


def test_post_release_checklist_starts_open_and_surfaces_action_queue_item(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = _released_episode(service)

    checklist = _planning_episode(service, episode["id"])["post_release_checklist"]
    assert checklist["status"] == "in_progress"
    assert checklist["done_count"] == 0
    assert checklist["total_count"] == 3
    steps = {step["key"]: step for step in checklist["steps"]}
    assert set(steps) == {
        "guest_share_kit",
        "social_amplification",
        "newsletter_feature",
        "partner_pr_followup",
    }
    assert "release_heads_up" not in steps
    assert steps["partner_pr_followup"]["required"] is False
    assert steps["social_amplification"]["href"].startswith("/social?episode_id=")
    assert steps["social_amplification"]["href"].endswith("#amplification")
    assert steps["newsletter_feature"]["href"] == "/newsletter#newsletter-autopilot"
    assert steps["partner_pr_followup"]["href"] == "/partners#pipeline"

    queue = service._build_action_queue()
    item = next(
        entry for entry in queue["items"]
        if entry["key"] == f"post-release:episode:{episode['id']}"
    )
    assert item["next_action"] == "Prepare and send guest share kit"
    assert item["href"].startswith("/planning?")
    assert "Guest share kit" in item["reason"]


def test_post_release_checklist_auto_completes_from_source_records(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = _released_episode(service)
    episode_id = int(episode["id"])
    release_date = episode["release_date"]
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO guest_share_kits
               (episode_id, guest_name, guest_email, share_token, status, sent_at)
               VALUES (?, 'Release Followthrough Guest', 'guest@example.com', 'kit-token-1', 'sent', ?)""",
            (episode_id, f"{release_date} 09:00:00"),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, tracked_link, idempotency_key, status, sent_at)
               VALUES (?, 'mastodon', ?, 'Measured post', 'https://go.mirrortalkpodcast.com/l/1/mastodon', 'post-release-1', 'sent', ?)""",
            (episode_id, f"amplify_episode_{episode_id}", f"{release_date} 10:00:00"),
        )
        conn.execute(
            """INSERT INTO newsletter_issues
               (issue_type, issue_key, subject, status, picks_json, sent_at)
               VALUES ('weekly', 'recent-release-test', 'Weekly picks', 'sent', ?, ?)""",
            ('{"fresh": [%d], "recommended": [], "loved": []}' % episode_id, f"{release_date} 14:00:00"),
        )
        conn.commit()

    checklist = _planning_episode(service, episode_id)["post_release_checklist"]
    assert checklist["status"] == "complete"
    assert checklist["done_count"] == 3
    assert checklist["total_count"] == 3
    steps = {step["key"]: step for step in checklist["steps"]}
    assert steps["guest_share_kit"]["done"] is True
    assert steps["social_amplification"]["done"] is True
    assert steps["newsletter_feature"]["done"] is True

    queue = service._build_action_queue()
    assert not any(
        entry["key"] == f"post-release:episode:{episode_id}"
        for entry in queue["items"]
    )


def test_post_release_checklist_detects_partner_follow_up_activity(temp_db):
    service = GuestWebService(temp_db.db_path)
    episode = _released_episode(service)
    episode_id = int(episode["id"])
    activity_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(temp_db.db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO partner_prospects (organisation_name, partner_type, status)
               VALUES ('Follow-up Partner', 'podcast_network', 'approved')"""
        )
        prospect_id = cursor.lastrowid
        conn.execute(
            """INSERT INTO partner_pitch_drafts
               (prospect_id, version, subject, body, evidence_ids_json, status, approved_at)
               VALUES (?, 1, 'Episode pitch', ?, '[]', 'approved', ?)""",
            (prospect_id, "We loved Automated Followthrough Episode and want to share it.", activity_date),
        )
        conn.commit()

    checklist = _planning_episode(service, episode_id)["post_release_checklist"]
    steps = {step["key"]: step for step in checklist["steps"]}
    assert steps["partner_pr_followup"]["done"] is True
    # Optional partner step never inflates required completion.
    assert checklist["status"] == "in_progress"
    assert checklist["done_count"] == 0
    assert checklist["total_count"] == 3


def test_post_release_checklist_ignores_episodes_older_than_two_weeks(temp_db):
    service = GuestWebService(temp_db.db_path)
    old_episode = _released_episode(service, days_ago=20, title="Old Released Episode")

    assert _planning_episode(service, old_episode["id"])["post_release_checklist"] is None
    queue = service._build_action_queue(limit=100)
    assert not any(
        entry["key"] == f"post-release:episode:{old_episode['id']}"
        for entry in queue["items"]
    )
