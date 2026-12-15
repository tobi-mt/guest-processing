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
