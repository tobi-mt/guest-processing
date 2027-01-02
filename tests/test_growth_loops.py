from guest_database_manager.growth_loops import GrowthLoops


def test_default_loops_are_registered(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()

    names = {loop["name"] for loop in loops.overview()["loops"]}

    assert names == {
        "social_timing", "recommendations", "episode_planning",
        "podcast_reach", "amplification",
    }


def test_signals_feed_the_domain_counter(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.record_signal(domain="social", entity_type="post", entity_id=1, metric="score", value=1.2)
    loops.record_signal(domain="reach", entity_type="episode", entity_id=2, metric="downloads", value=50)

    overview = loops.overview()

    assert overview["signals"]["social"] == 1
    assert overview["signals"]["reach"] == 1


def test_social_timing_loop_learns_a_slot_after_enough_samples(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    for index in range(4):
        loops.record_signal(
            domain="social", entity_type="post", entity_id=index, metric="score",
            value=1.6, arm="bluesky|1|10", source="bluesky",
            meta={"measured": True},
        )

    result = loops.run_cycle()

    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["status"] == "ok"
    assert social["slots_updated"] == 1
    overview = loops.overview()
    decision = next(d for d in overview["recent_decisions"] if d["loop"] == "social_timing")
    assert decision["action"] == "slot_score_updated"

    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        row = conn.execute(
            "SELECT learned, samples FROM social_time_slots WHERE platform='bluesky' AND weekday=1 AND hour=10"
        ).fetchone()
    assert abs(row[0] - 1.6) < 0.001
    assert row[1] == 4


def test_loop_needs_minimum_samples_before_changing_a_slot(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    loops.record_signal(
        domain="social", entity_type="post", entity_id=1, metric="score",
        value=1.9, arm="bluesky|2|11", source="bluesky",
        meta={"measured": True},
    )

    result = loops.run_cycle()

    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["slots_updated"] == 0


def test_paused_loop_is_skipped_and_logged(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()

    loops.set_status("social_timing", "paused", actor="tester")
    result = loops.run_cycle()

    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["status"] == "skipped"
    assert social["reason"] == "paused"
    assert loops.overview()["recent_decisions"][0]["action"] == "paused"


def test_overview_reports_guardrails(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    overview = loops.overview()

    assert overview["guardrails"] == {
        "auto_ad_spend": False, "auto_reply": False, "reversible": True, "requires_evidence": True,
    }


def test_run_if_due_skips_when_recently_run(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.run_cycle()

    again = loops.run_if_due(every_hours=6.0)

    assert again["status"] == "skipped"


def test_recommendations_loop_reads_recorded_outcomes(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    episode_id, _ = temp_db.upsert_episode(
        {"guest_name": "Garth Delikan", "episode_title": "x", "release_date": "2026-12-15", "release_status": "scheduled"}
    )
    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO recommendation_outcomes
               (episode_id, outcome_type, value, actor, source, idempotency_key, occurred_at)
               VALUES (?, 'accepted', 1, 'tester', 'test', 'k1', datetime('now'))""",
            (episode_id,),
        )
        conn.execute(
            """INSERT INTO recommendation_outcomes
               (episode_id, outcome_type, value, actor, source, idempotency_key, occurred_at)
               VALUES (?, 'booked', 1, 'tester', 'test', 'k2', datetime('now'))""",
            (episode_id,),
        )
        conn.commit()

    result = loops.run_cycle()

    loop = next(item for item in result["results"] if item["loop"] == "recommendations")
    assert loop["status"] == "ok"
    assert loop["outcomes"]["accepted"] == 1
    assert loop["outcomes"]["booked"] == 1
    assert loops.overview()["signals"]["recommendation"] >= 2


def test_reach_loop_reads_metrics_audience_and_clicks(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    episode_id, _ = temp_db.upsert_episode(
        {"guest_name": "Garth Delikan", "episode_title": "x", "release_date": "2026-12-15", "release_status": "scheduled"}
    )
    from guest_database_manager.db_connection import connect_database

    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO growth_metric_observations
               (provider, metric_name, metric_value, unit, period_start, period_end,
                source_reference, source_hash, observation_key, idempotency_key, actor)
               VALUES ('spotify', 'downloads', 120, 'count', date('now'), date('now'),
                       'test-ref', 'hash-1', 'ok1', 'ik1', 'tester')"""
        )
        conn.execute(
            """INSERT INTO social_audience_snapshots (platform, account, snapshot_date, followers, source)
               VALUES ('instagram', 'mirrortalk.podcast', date('now'), 4200, 'test')"""
        )
        conn.execute(
            """INSERT INTO amplification_clicks (episode_id, platform, campaign, destination, clicked_at)
               VALUES (?, 'linkedin', 'campaign', 'listen', datetime('now'))""",
            (episode_id,),
        )
        conn.commit()

    result = loops.run_cycle()

    reach = next(item for item in result["results"] if item["loop"] == "podcast_reach")
    assert reach["status"] == "ok"
    assert reach["signals_recorded"] >= 3
    assert loops.overview()["signals"]["reach"] >= 3


def test_overview_reports_alerts_for_loops_without_signals(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    overview = loops.overview()
    types = {alert["type"] for alert in overview["alerts"]}
    assert "no_signals" in types


def test_social_timing_ignores_signals_without_measured_engagement(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    for index in range(4):
        loops.record_signal(
            domain="social", entity_type="post", entity_id=index, metric="score",
            value=1.6, arm="bluesky|1|10", source="bluesky",
        )

    result = loops.run_cycle()

    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["slots_updated"] == 0
    assert social["decisions"] == 0


def test_social_timing_logs_arm_preference_after_minimum_measured_samples(temp_db):
    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    for index in range(3):
        loops.record_signal(
            domain="social", entity_type="amplification_post", entity_id=index, metric="score",
            value=0.4, arm="bluesky|1|10", source="meta_graph",
            meta={"measured": True, "copy_arm": "editorial"},
        )
        loops.record_signal(
            domain="social", entity_type="amplification_post", entity_id=index + 10, metric="score",
            value=0.8, arm="bluesky|1|10", source="meta_graph",
            meta={"measured": True, "copy_arm": "curiosity"},
        )

    result = loops.run_cycle()

    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["preferred_arms"]["copy_arm"] == "curiosity"
    overview = loops.overview()
    decision = next(
        item for item in overview["recent_decisions"]
        if item["action"] == "experiment_arm_preference"
    )
    assert decision["loop"] == "social_timing"
    assert decision["after"]["preferred"] == "curiosity"


def test_social_timing_reverts_a_preference_when_another_arm_clearly_wins(temp_db):
    import json as _json
    from guest_database_manager.db_connection import connect_database

    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    with connect_database(temp_db.db_path) as conn:
        conn.execute(
            "UPDATE growth_loops SET settings_json=? WHERE name='social_timing'",
            (_json.dumps({"preferred_arms": {"copy_arm": "curiosity"}}),),
        )
        conn.commit()
    for index in range(4):
        loops.record_signal(
            domain="social", entity_type="amplification_post", entity_id=index, metric="score",
            value=0.5, arm="bluesky|1|10", source="meta_graph",
            meta={"measured": True, "copy_arm": "curiosity"},
        )
        loops.record_signal(
            domain="social", entity_type="amplification_post", entity_id=index + 10, metric="score",
            value=1.2, arm="bluesky|1|10", source="meta_graph",
            meta={"measured": True, "copy_arm": "editorial"},
        )
    result = loops.run_cycle()
    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["preferred_arms"]["copy_arm"] == "editorial"
    overview = loops.overview()
    reverted = next(
        (item for item in overview["recent_decisions"]
         if item["action"] == "experiment_arm_preference_reverted"),
        None,
    )
    assert reverted is not None
    assert reverted["before"]["preferred"] == "curiosity"
    assert reverted["after"]["preferred"] == "editorial"


def test_amplification_loop_turns_click_to_listen_conversion_into_a_decision(temp_db):
    from guest_database_manager.db_connection import connect_database

    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    episode_id, _ = temp_db.upsert_episode({
        "guest_name": "Funnel Guest", "episode_title": "Funnel",
        "release_date": "2026-12-20", "release_status": "released",
    })
    with connect_database(temp_db.db_path) as conn:
        for platform, clicks, listens in (("threads", 20, 12), ("facebook", 20, 2)):
            campaign = f"amplify_episode_{episode_id}"
            for index in range(clicks):
                conn.execute(
                    """INSERT INTO amplification_clicks
                       (episode_id, platform, campaign, destination, clicked_at,
                        is_bot, is_unique)
                       VALUES (?, ?, ?, 'https://example.com/listen', CURRENT_TIMESTAMP, 0, 1)""",
                    (episode_id, platform, campaign),
                )
                conn.execute(
                    """INSERT INTO funnel_events
                       (event_type, episode_id, platform, campaign, target, visitor_hash,
                        is_bot, is_unique)
                       VALUES ('landing_view', ?, ?, ?, '', ?, 0, 1)""",
                    (episode_id, platform, campaign, f"{platform}-{index}"),
                )
            for index in range(listens):
                conn.execute(
                    """INSERT INTO funnel_events
                       (event_type, episode_id, platform, campaign, target, visitor_hash,
                        is_bot, is_unique)
                       VALUES ('listen_click', ?, ?, ?, 'player', ?, 0, 1)""",
                    (episode_id, platform, campaign, f"{platform}-listen-{index}"),
                )
        conn.commit()
    result = loops.run_cycle()
    amplification = next(item for item in result["results"] if item["loop"] == "amplification")
    assert amplification["status"] == "ok"
    assert amplification["decisions"] >= 1
    assert amplification["platform_rates"]["threads"]["listen_rate_pct"] == 60.0
    assert amplification["platform_rates"]["facebook"]["listen_rate_pct"] == 10.0
    overview = loops.overview()
    decision = next(
        item for item in overview["recent_decisions"]
        if item["action"] == "platform_conversion_preference"
    )
    assert decision["after"]["preferred"] == "threads"
    assert decision["after"]["deprioritized"] == "facebook"


def test_alerts_surface_failed_deliveries_queue_and_blocked_posts(temp_db):
    from guest_database_manager.db_connection import connect_database

    loops = GrowthLoops(temp_db.db_path)
    episode_id, _ = temp_db.upsert_episode({
        "guest_name": "Alert Guest", "episode_title": "Alert",
        "release_date": "2026-12-20", "release_status": "released",
    })
    with connect_database(temp_db.db_path) as conn:
        clip_id = conn.execute(
            """INSERT INTO social_clips
               (source_filename, initials, guest_name, episode_id, topic, duration_seconds,
                status, review_status)
               VALUES ('AG - Alert.mp4', 'AG', 'Alert Guest', ?, 'Alert', 30, 'ready', 'ok')""",
            (episode_id,),
        ).lastrowid
        post_id = conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key, last_error)
               VALUES (?, 'instagram', 'Caption', CURRENT_TIMESTAMP, 'failed', 'alert-failed',
                       'Publishing was interrupted')""",
            (clip_id,),
        ).lastrowid
        posted_id = conn.execute(
            """INSERT INTO social_clip_posts
               (clip_id, platform, text, scheduled_for, status, idempotency_key)
               VALUES (?, 'instagram', 'Posted caption', CURRENT_TIMESTAMP, 'posted', 'alert-posted')""",
            (clip_id,),
        ).lastrowid
        conn.execute(
            """INSERT INTO social_clip_post_deliveries
               (clip_post_id, account_id, platform, account_label, status, error, attempts,
                next_attempt_at)
               VALUES (?, 99, 'instagram', '@thereelconvos', 'failed',
                       'Buffer rate limit reached; retry later.', 1, CURRENT_TIMESTAMP)""",
            (posted_id,),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, provider_status)
               VALUES (?, 'linkedin', ?, 'Held', 'alert-held', 'queued', 'HELD')""",
            (episode_id, f"amplify_episode_{episode_id}"),
        )
        conn.execute(
            """INSERT INTO amplification_posts
               (episode_id, platform, campaign, text, idempotency_key, status, provider_status)
               VALUES (?, 'substack', ?, 'Step up', 'alert-stepup', 'queued', 'STEP_UP')""",
            (episode_id, f"amplify_episode_{episode_id}"),
        )
        conn.commit()
    types = {alert["type"] for alert in loops.overview()["alerts"]}
    assert {"delivery_failed", "queue_failure", "publishing_blocked", "provider_rate_limited"}.issubset(types)


def test_cta_experiment_reads_signup_outcomes_from_funnel_events(temp_db):
    from guest_database_manager.db_connection import connect_database

    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    episode_id, _ = temp_db.upsert_episode({
        "guest_name": "CTA Guest", "episode_title": "CTA",
        "release_date": "2026-12-20", "release_status": "released",
    })
    with connect_database(temp_db.db_path) as conn:
        for index, arm in enumerate(
            ["listen_only"] * 4 + ["subscribe_alerts"] * 4
        ):
            conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, idempotency_key, status,
                    provider_status, cta_arm, sent_at)
                   VALUES (?, 'threads', ?, 'Caption', ?, 'sent', 'POSTED', ?,
                           datetime('now', '-1 hour'))""",
                (episode_id, f"amplify_episode_{episode_id}", f"cta-{index}", arm),
            )
        for index in range(2):
            conn.execute(
                """INSERT INTO funnel_events
                   (event_type, episode_id, platform, campaign, target, visitor_hash,
                    is_bot, is_unique, metadata_json)
                   VALUES ('email_signup', ?, 'email', ?, 'listen-page', ?, 0, 1, ?)""",
                (
                    episode_id, f"amplify_episode_{episode_id}", f"visitor-{index}",
                    '{"cta_arm": "subscribe_alerts", "subscriber_new": true}',
                ),
            )
        conn.commit()
    result = loops.run_cycle()
    social = next(item for item in result["results"] if item["loop"] == "social_timing")
    assert social["cta_experiment"]["signups"]["subscribe_alerts"] == 2
    assert social["cta_experiment"]["exposures"] == {"listen_only": 4, "subscribe_alerts": 4}
    assert social["preferred_arms"]["cta_arm"] == "subscribe_alerts"
