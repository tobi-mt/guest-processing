import sqlite3

from guest_database_manager.rss_release_reconciliation import RSSReleaseReconciler
from guest_database_manager.web_interface import GuestWebService


def test_duplicate_candidate_uses_same_title_canonical_when_identity_is_reused(temp_db):
    other_released_id, _ = temp_db.upsert_episode({
        "guest_name": "Shared Identity Guest",
        "guest_email": "shared@example.com",
        "episode_title": "Different Released Episode",
        "interview_date": "2024-01-10",
        "release_date": "2024-01-10",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "source_type": "release_queue",
        "transcript_text": "Other transcript.",
    })
    canonical_id, _ = temp_db.upsert_episode({
        "guest_name": "Shared Identity Guest",
        "guest_email": "shared@example.com",
        "episode_title": "Canonical Episode",
        "interview_date": "2024-01-10",
        "release_date": "2026-06-02",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "source_type": "release_queue",
        "transcript_text": "Canonical transcript.",
    })
    with sqlite3.connect(temp_db.db_path) as conn:
        duplicate_id = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, working_title, interview_date,
                release_status, production_status, promotion_status, source_type,
                editorial_disposition, transcript_text)
               VALUES ('Shared Identity Guest', 'shared@example.com', 'Canonical Episode',
                       'Canonical Episode', '2024-01-10', 'unplanned', 'editing',
                       'needs_assets', 'release_queue', 'active', 'Canonical transcript.')"""
        ).lastrowid
        conn.commit()
    feed_url = "https://example.com/feed.xml"
    feed = """<rss><channel><item><guid>canonical</guid>
      <title>Canonical Episode</title><pubDate>Tue, 02 Jun 2026 15:00:00 GMT</pubDate>
      </item></channel></rss>"""
    RSSReleaseReconciler(temp_db.db_path, feed_url=feed_url).reconcile(
        actor="test", payload=feed
    )
    service = GuestWebService(temp_db.db_path)
    service.rss_release_reconciler.feed_url = feed_url
    preview = service.preview_action_queue_duplicates()
    candidate = next(
        item for item in preview["candidates"] if item["episode_id"] == duplicate_id
    )
    assert candidate["canonical_id"] == canonical_id
    assert candidate["canonical_id"] != other_released_id


def test_duplicate_candidate_allows_inaccurate_interview_date_when_release_date_corroborates(temp_db):
    canonical_id, _ = temp_db.upsert_episode({
        "guest_name": "Legacy Record Guest",
        "guest_email": "legacy@example.com",
        "episode_title": "Published Before Recorded Metadata",
        "interview_date": "2022-11-16",
        "release_date": "2022-06-07T08:00:08Z",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "source_type": "release_queue",
        "transcript_text": "Canonical transcript.",
    })
    with sqlite3.connect(temp_db.db_path) as conn:
        duplicate_id = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, working_title, interview_date,
                release_status, production_status, promotion_status, source_type,
                editorial_disposition, transcript_text)
               VALUES ('Legacy Record Guest', 'legacy@example.com',
                       'Published Before Recorded Metadata', 'Published Before Recorded Metadata',
                       '2022-11-16', 'unplanned', 'editing', 'needs_assets',
                       'release_queue', 'active', 'Canonical transcript.')"""
        ).lastrowid
        conn.commit()
    feed_url = "https://example.com/feed.xml"
    feed = """<rss><channel><item><guid>legacy-date</guid>
      <title>Published Before Recorded Metadata</title>
      <pubDate>Tue, 07 Jun 2022 08:00:08 GMT</pubDate>
      </item></channel></rss>"""
    RSSReleaseReconciler(temp_db.db_path, feed_url=feed_url).reconcile(
        actor="test", payload=feed
    )
    candidates = temp_db.list_released_duplicate_candidates(feed_url)
    candidate = next(item for item in candidates if item["episode_id"] == duplicate_id)
    assert candidate["canonical_id"] == canonical_id
    assert candidate["evidence_type"] == "matching_title"


def test_duplicate_candidate_rejects_released_record_whose_title_names_another_guest(temp_db):
    canonical_id, _ = temp_db.upsert_episode({
        "guest_name": "Sharon Coleman",
        "guest_email": "sharon@example.com",
        "episode_title": "How To Find Courage with Sharon Rolph",
        "interview_date": "2022-09-28",
        "release_date": "2024-01-25T04:00:00Z",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "source_type": "release_queue",
        "transcript_text": "Another guest's transcript.",
    })
    with sqlite3.connect(temp_db.db_path) as conn:
        pending_id = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, interview_date,
                release_status, production_status, promotion_status, source_type)
               VALUES ('Sharon Coleman', 'sharon@example.com', 'Sharon Coleman',
                       '2022-09-28', 'unplanned', 'editing', 'needs_assets', 'release_queue')"""
        ).lastrowid
        conn.commit()
    feed_url = "https://example.com/feed.xml"
    feed = """<rss><channel><item><guid>sharon-rolph</guid>
      <title>How To Find Courage with Sharon Rolph</title>
      <pubDate>Thu, 25 Jan 2024 04:00:00 GMT</pubDate>
      </item></channel></rss>"""
    RSSReleaseReconciler(temp_db.db_path, feed_url=feed_url).reconcile(
        actor="test", payload=feed
    )
    assert canonical_id
    assert temp_db.list_released_duplicate_candidates(feed_url) == []
    assert temp_db.get_episode_by_id(pending_id)["editorial_disposition"] == "active"


def test_archive_duplicate_episode_record_requires_identical_content_and_audits(temp_db):
    canonical_id, _ = temp_db.upsert_episode({
        "guest_name": "Original Guest",
        "guest_email": "original@example.com",
        "episode_title": "One Shared Episode",
        "published_title": "One Shared Episode",
        "release_date": "2021-08-03",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "transcript_text": "Identical episode transcript.",
    })
    duplicate_id, _ = temp_db.upsert_episode({
        "guest_name": "Corrupted Guest",
        "guest_email": "corrupted@example.com",
        "episode_title": "One Shared Episode",
        "published_title": "One Shared Episode",
        "release_date": "2021-08-03T08:00:00Z",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "transcript_text": "Identical episode transcript.",
    })
    wrong_transcript_id, _ = temp_db.upsert_episode({
        "guest_name": "Different Guest",
        "guest_email": "different@example.com",
        "episode_title": "One Shared Episode",
        "published_title": "One Shared Episode",
        "release_date": "2021-08-03T08:00:00Z",
        "release_status": "released",
        "production_status": "released",
        "promotion_status": "released",
        "transcript_text": "Different transcript.",
    })
    import pytest

    duplicate = temp_db.get_episode_by_id(duplicate_id)
    with pytest.raises(ValueError, match="transcript"):
        temp_db.archive_duplicate_episode_record(
            episode_id=wrong_transcript_id,
            row_version=temp_db.get_episode_by_id(wrong_transcript_id)["row_version"],
            canonical_id=canonical_id, actor="operator",
        )
    with pytest.raises(ValueError, match="changed"):
        temp_db.archive_duplicate_episode_record(
            episode_id=duplicate_id, row_version=int(duplicate["row_version"]) + 1,
            canonical_id=canonical_id, actor="operator",
        )
    archived = temp_db.archive_duplicate_episode_record(
        episode_id=duplicate_id, row_version=duplicate["row_version"],
        canonical_id=canonical_id, actor="operator", reason="Legacy duplicate import.",
    )
    assert archived["editorial_disposition"] == "archive"
    assert temp_db.get_episode_by_id(canonical_id)["editorial_disposition"] == "active"
    events = temp_db.list_audit_events("episode", duplicate_id)
    assert any(
        event["event_type"] == "duplicate_archived"
        and event["source"] == "duplicate_remediation"
        and f"episode {canonical_id}" in event["reason"]
        for event in events
    )
