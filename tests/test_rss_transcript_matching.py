import sqlite3

from guest_database_manager.rss_release_reconciliation import RSSReleaseReconciler


FEED_HEADER = """<?xml version="1.0"?>
<rss xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel>"""
FEED_FOOTER = "</channel></rss>"


def _fetch_returning(text, calls=None):
    def fetch(self, source, **kwargs):
        if calls is not None:
            calls.append(dict(source))
        return text, ("c" * 64)
    return fetch


def test_exact_title_wins_over_guest_name_date_heuristic_and_imports_transcript(monkeypatch, temp_db):
    episode_id, _ = temp_db.upsert_episode({
        "guest_name": "Repeat Guest",
        "episode_title": "Benefits Episode",
        "release_status": "released",
        "release_date": "2026-09-21",
    })
    feed = FEED_HEADER + """
      <item><guid>exact-benefits</guid><title>Benefits Episode</title>
        <pubDate>Mon, 21 Sep 2026 04:00:00 GMT</pubDate>
        <podcast:transcript url="https://cdn.example.com/benefits.srt" type="application/x-subrip"/>
      </item>
      <item><guid>other-repeat-guest</guid><title>Repeat Guest: Other Episode</title>
        <pubDate>Sun, 20 Sep 2026 04:00:00 GMT</pubDate>
      </item>
    """ + FEED_FOOTER
    monkeypatch.setattr(
        RSSReleaseReconciler,
        "fetch_transcript",
        _fetch_returning("Exact title transcript wins."),
    )
    result = RSSReleaseReconciler(temp_db.db_path, feed_url="https://example.com/feed.xml").reconcile(
        actor="rss-release-automation", payload=feed, apply_lifecycle=True
    )
    assert result["counts"].get("auto_linked") == 1
    assert result["transcript_imports"] == 1
    assert temp_db.get_episode_by_id(episode_id)["transcript_text"] == "Exact title transcript wins."
    with sqlite3.connect(temp_db.db_path) as conn:
        rows = {
            row[0]: (row[1], row[2])
            for row in conn.execute(
                """SELECT f.guid, r.status, r.reason
                   FROM rss_feed_items f JOIN rss_release_reconciliations r ON r.rss_item_id = f.id"""
            )
        }
    assert rows["exact-benefits"][0] == "auto_linked"
    assert rows["other-repeat-guest"][0] == "unmatched"
    assert "exact-title" in rows["other-repeat-guest"][1]


def test_closest_exact_title_feed_item_imports_transcript_when_republished(monkeypatch, temp_db):
    episode_id, _ = temp_db.upsert_episode({
        "guest_name": "Peace Guest",
        "episode_title": "Peace Episode",
        "release_status": "released",
        "release_date": "2026-09-03",
    })
    feed = FEED_HEADER + """
      <item><guid>peace-original</guid><title>Peace Episode</title>
        <pubDate>Thu, 03 Sep 2026 03:00:00 GMT</pubDate>
        <podcast:transcript url="https://cdn.example.com/peace-original.srt" type="application/x-subrip"/>
      </item>
      <item><guid>peace-republished</guid><title>Peace Episode</title>
        <pubDate>Thu, 10 Sep 2026 03:00:00 GMT</pubDate>
        <podcast:transcript url="https://cdn.example.com/peace-republished.srt" type="application/x-subrip"/>
      </item>
    """ + FEED_FOOTER
    calls = []
    monkeypatch.setattr(
        RSSReleaseReconciler,
        "fetch_transcript",
        _fetch_returning("Canonical closest transcript.", calls),
    )
    result = RSSReleaseReconciler(temp_db.db_path, feed_url="https://example.com/feed.xml").reconcile(
        actor="rss-release-automation", payload=feed, apply_lifecycle=True
    )
    assert result["transcript_imports"] == 1
    assert len(calls) == 1
    assert calls[0]["url"] == "https://cdn.example.com/peace-original.srt"
    assert temp_db.get_episode_by_id(episode_id)["transcript_text"] == "Canonical closest transcript."
    with sqlite3.connect(temp_db.db_path) as conn:
        rows = {
            row[0]: row[1]
            for row in conn.execute(
                """SELECT f.guid, r.status FROM rss_feed_items f
                   JOIN rss_release_reconciliations r ON r.rss_item_id = f.id"""
            )
        }
    assert rows["peace-original"] == "auto_linked"
    assert rows["peace-republished"] == "review_required"


def test_archived_duplicate_does_not_block_active_episode_transcript_import(monkeypatch, temp_db):
    active_id, _ = temp_db.upsert_episode({
        "guest_name": "Heart Guest",
        "episode_title": "Heal Your Heart",
        "release_status": "released",
        "release_date": "2026-06-30",
    })
    with sqlite3.connect(temp_db.db_path) as conn:
        archived_id = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, working_title, published_title,
                release_status, production_status, promotion_status, release_date,
                editorial_disposition, source_type)
               VALUES ('Heart Guest', 'heart@example.com', 'Heal Your Heart', 'Heal Your Heart',
                       'Heal Your Heart', 'released', 'released', 'released', '2026-06-30',
                       'archive', 'release_queue')"""
        ).lastrowid
        conn.commit()
    feed = FEED_HEADER + """
      <item><guid>heal-heart</guid><title>Heal Your Heart</title>
        <pubDate>Tue, 30 Jun 2026 03:00:00 GMT</pubDate>
        <podcast:transcript url="https://cdn.example.com/heart.srt" type="application/x-subrip"/>
      </item>
    """ + FEED_FOOTER
    monkeypatch.setattr(
        RSSReleaseReconciler,
        "fetch_transcript",
        _fetch_returning("Active episode transcript."),
    )
    result = RSSReleaseReconciler(temp_db.db_path, feed_url="https://example.com/feed.xml").reconcile(
        actor="rss-release-automation", payload=feed, apply_lifecycle=True
    )
    assert result["counts"].get("auto_linked") == 1
    assert result["transcript_imports"] == 1
    assert temp_db.get_episode_by_id(active_id)["transcript_text"] == "Active episode transcript."
    assert not temp_db.get_episode_by_id(archived_id)["transcript_text"]


def test_active_duplicate_with_one_existing_transcript_fills_the_missing_one(monkeypatch, temp_db):
    with sqlite3.connect(temp_db.db_path) as conn:
        missing_id = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, working_title, published_title,
                release_status, production_status, promotion_status, release_date,
                editorial_disposition, source_type)
               VALUES ('Riccardi Guest', 'riccardi@example.com', 'Places of Worship', 'Places of Worship',
                       'Places of Worship', 'released', 'released', 'released', '2026-10-20',
                       'active', 'release_queue')"""
        ).lastrowid
        existing_id = conn.execute(
            """INSERT INTO episodes
               (guest_name, guest_email, episode_title, working_title, published_title,
                release_status, production_status, promotion_status, release_date,
                editorial_disposition, source_type, transcript_text)
               VALUES ('Riccardi Guest', 'riccardi@example.com', 'Places of Worship', 'Places of Worship',
                       'Places of Worship', 'released', 'released', 'released', '2026-10-20',
                       'active', 'release_queue', 'Existing transcript already stored.')"""
        ).lastrowid
        conn.commit()
    feed = FEED_HEADER + """
      <item><guid>places-worship</guid><title>Places of Worship</title>
        <pubDate>Tue, 20 Oct 2026 03:00:00 GMT</pubDate>
        <podcast:transcript url="https://cdn.example.com/worship.srt" type="application/x-subrip"/>
      </item>
    """ + FEED_FOOTER
    monkeypatch.setattr(
        RSSReleaseReconciler,
        "fetch_transcript",
        _fetch_returning("Transcript copied to the unresolved duplicate."),
    )
    result = RSSReleaseReconciler(temp_db.db_path, feed_url="https://example.com/feed.xml").reconcile(
        actor="rss-release-automation", payload=feed, apply_lifecycle=True
    )
    assert result["counts"].get("auto_linked") == 1
    assert result["transcript_imports"] == 1
    assert temp_db.get_episode_by_id(missing_id)["transcript_text"] == "Transcript copied to the unresolved duplicate."
    assert temp_db.get_episode_by_id(existing_id)["transcript_text"] == "Existing transcript already stored."


def test_reassigned_imported_feed_item_fills_the_newly_linked_missing_episode(monkeypatch, temp_db):
    missing_id, _ = temp_db.upsert_episode({
        "guest_name": "Duplicate Guest",
        "episode_title": "Reassigned Transcript Episode",
        "release_status": "released",
        "release_date": "2026-10-20",
    })
    existing_id, _ = temp_db.upsert_episode({
        "guest_name": "Duplicate Guest",
        "episode_title": "Reassigned Transcript Episode",
        "release_status": "released",
        "release_date": "2026-10-20",
        "transcript_text": "Transcript already stored on the other duplicate.",
    })
    feed = FEED_HEADER + """
      <item><guid>reassigned-transcript</guid><title>Reassigned Transcript Episode</title>
        <pubDate>Tue, 20 Oct 2026 03:00:00 GMT</pubDate>
        <podcast:transcript url="https://cdn.example.com/reassigned.srt" type="application/x-subrip"/>
      </item>
    """ + FEED_FOOTER
    reconciler = RSSReleaseReconciler(temp_db.db_path, feed_url="https://example.com/feed.xml")
    # Simulate a previous run that linked/imported the feed item against the
    # duplicate that already had a transcript.
    reconciler.reconcile(actor="rss-release-automation", payload=feed, apply_lifecycle=True)
    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            "UPDATE rss_feed_items SET transcript_status = 'imported', transcript_content_hash = ? WHERE guid = 'reassigned-transcript'",
            ("d" * 64,),
        )
        conn.execute(
            "UPDATE rss_release_reconciliations SET episode_id = ? WHERE rss_item_id = (SELECT id FROM rss_feed_items WHERE guid = 'reassigned-transcript')",
            (existing_id,),
        )
        conn.execute("UPDATE episodes SET transcript_text = '' WHERE id = ?", (missing_id,))
        conn.commit()
    monkeypatch.setattr(
        RSSReleaseReconciler,
        "fetch_transcript",
        _fetch_returning("Re-fetched transcript for the reassigned episode."),
    )
    result = reconciler.reconcile(actor="rss-release-automation", payload=feed, apply_lifecycle=True)
    assert result["transcript_imports"] == 1
    assert temp_db.get_episode_by_id(missing_id)["transcript_text"] == "Re-fetched transcript for the reassigned episode."


def test_shared_release_day_coguest_records_link_to_one_canonical_episode(temp_db):
    first_id, _ = temp_db.upsert_episode({
        "guest_name": "Ruth Ajibodu",
        "guest_email": "ruth@example.com",
        "episode_title": "The Ajibodus: Actively Developing",
        "published_title": "The Ajibodus: Actively Developing",
        "release_status": "released",
        "release_date": "2021-01-12",
        "production_status": "released",
        "promotion_status": "released",
        "source_type": "released_archive",
        "transcript_text": "Shared co-guest episode transcript.",
    })
    second_id, _ = temp_db.upsert_episode({
        "guest_name": "Praise Ajibodu",
        "guest_email": "praise@example.com",
        "episode_title": "The Ajibodus: Actively Developing",
        "published_title": "The Ajibodus: Actively Developing",
        "release_status": "released",
        "release_date": "2021-01-12T10:00:00Z",
        "production_status": "released",
        "promotion_status": "released",
        "source_type": "released_archive",
        "transcript_text": "Shared co-guest episode transcript.",
    })
    feed = FEED_HEADER + """
      <item><guid>ajibodus</guid><title>The Ajibodus: Actively Developing</title>
        <pubDate>Tue, 12 Jan 2021 10:00:00 GMT</pubDate>
      </item>
    """ + FEED_FOOTER
    preview = RSSReleaseReconciler(
        temp_db.db_path, feed_url="https://example.com/feed.xml"
    ).preview(feed)
    match = preview["matches"][0]
    assert match["status"] == "auto_linked"
    assert match["episode_id"] == min(first_id, second_id)
    assert preview["counts"] == {"auto_linked": 1}
