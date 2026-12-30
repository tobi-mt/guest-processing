import sqlite3

from guest_database_manager.web_interface import GuestWebService


def _released_episode(service):
    return service.create_episode({
        "guest_name": "Release Followthrough Guest",
        "episode_title": "Automated Followthrough Episode",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "release_date": "2026-12-20",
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
    assert checklist["total_count"] == 4
    assert {step["key"] for step in checklist["steps"]} >= {
        "guest_share_kit", "social_amplification", "release_heads_up", "newsletter_feature",
    }
    assert [step["required"] for step in checklist["steps"] if step["key"] == "partner_pr_followup"] == [False]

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
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO guest_share_kits
               (episode_id, guest_name, guest_email, share_token, status, sent_at)
               VALUES (?, 'Release Followthrough Guest', 'guest@example.com', 'kit-token-1', 'sent', '2026-12-20 09:00:00')""",
            (episode_id,),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, tracked_link, idempotency_key, status, sent_at)
               VALUES (?, 'mastodon', ?, 'Measured post', 'https://go.mirrortalkpodcast.com/l/1/mastodon', 'post-release-1', 'sent', '2026-12-20 10:00:00')""",
            (episode_id, f"amplify_episode_{episode_id}"),
        )
        conn.execute(
            """INSERT INTO email_outbox
               (email_type, sent_to, subject, body, status, sent_at, correlation_id, idempotency_key)
               VALUES ('episode_release_heads_up', 'guest@example.com', 'Released', 'Body', 'sent', '2026-12-20 08:00:00', ?, ?)""",
            (f"episode:{episode_id}", f"episode_release_heads_up:{episode_id}:2026-12-20"),
        )
        conn.execute(
            """INSERT INTO newsletter_issues
               (issue_type, issue_key, subject, status, picks_json, sent_at)
               VALUES ('weekly', '2026-W51', 'Weekly picks', 'sent', ?, '2026-12-21 14:00:00')""",
            ('{"fresh": [%d], "recommended": [], "loved": []}' % episode_id,),
        )
        conn.commit()

    checklist = _planning_episode(service, episode_id)["post_release_checklist"]
    assert checklist["status"] == "complete"
    assert checklist["done_count"] == 4
    assert checklist["total_count"] == 4
    steps = {step["key"]: step for step in checklist["steps"]}
    assert steps["guest_share_kit"]["done"] is True
    assert steps["social_amplification"]["done"] is True
    assert steps["release_heads_up"]["done"] is True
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
    with sqlite3.connect(temp_db.db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO partner_prospects (organisation_name, partner_type, status)
               VALUES ('Follow-up Partner', 'podcast_network', 'approved')"""
        )
        prospect_id = cursor.lastrowid
        conn.execute(
            """INSERT INTO partner_pitch_drafts
               (prospect_id, version, subject, body, evidence_ids_json, status, approved_at)
               VALUES (?, 1, 'Episode pitch', ?, '[]', 'approved', '2026-12-22 12:00:00')""",
            (prospect_id, "We loved Automated Followthrough Episode and want to share it."),
        )
        conn.commit()

    checklist = _planning_episode(service, episode_id)["post_release_checklist"]
    steps = {step["key"]: step for step in checklist["steps"]}
    assert steps["partner_pr_followup"]["done"] is True
    # Optional partner step never inflates required completion.
    assert checklist["status"] == "in_progress"
    assert checklist["done_count"] == 0
    assert checklist["total_count"] == 4
