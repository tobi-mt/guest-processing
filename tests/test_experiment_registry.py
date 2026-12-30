from guest_database_manager.experiment_registry import ExperimentRegistry


def test_registry_assignment_is_deterministic_and_persisted(temp_db):
    registry = ExperimentRegistry(temp_db.db_path)
    first = registry.assign("cta-test", "post", 42, ["listen_only", "subscribe_alerts"])
    second = registry.assign("cta-test", "post", 42, ["listen_only", "subscribe_alerts"])
    assert first["arm"] == second["arm"]
    assert first["arm"] in {"listen_only", "subscribe_alerts"}


def test_registry_d7_evaluation_requires_samples_then_promotes_clear_winner(temp_db):
    registry = ExperimentRegistry(temp_db.db_path)
    small = registry.evaluate_window(
        "cta-test", window="d7", platform="x",
        observations=[{"platform": "x", "arm": "a", "score": 1.5}, {"platform": "x", "arm": "b", "score": 0.5}],
    )
    assert small["decision"] == "collect_more"
    observations = (
        [{"platform": "x", "arm": "a", "score": value} for value in (1.4, 1.5, 1.6, 1.5, 1.7)]
        + [{"platform": "x", "arm": "b", "score": value} for value in (0.7, 0.8, 0.6, 0.75, 0.65)]
    )
    result = registry.evaluate_window("cta-test", window="d7", platform="x", observations=observations)
    assert result["decision"] == "promote"
    assert result["candidate_arm"] == "a"
    assert result["confidence_low"] > 0
    assert registry.latest_evaluations("cta-test")[0]["window"] == "d7"


def test_registry_evaluation_is_per_platform(temp_db):
    registry = ExperimentRegistry(temp_db.db_path)
    observations = (
        [{"platform": "x", "arm": "a", "score": value} for value in (1.4, 1.5, 1.6, 1.5, 1.7)]
        + [{"platform": "linkedin", "arm": "a", "score": 0.1}, {"platform": "linkedin", "arm": "b", "score": 2.0}]
    )
    result = registry.evaluate_window("cross", window="d28", platform="x", observations=observations)
    assert result["platform"] == "x"
    assert result["decision"] == "collect_more"  # only one arm present on X


def test_growth_loop_evaluates_d7_per_platform_and_promotes_clear_arm(temp_db):
    from datetime import datetime, timedelta, timezone
    from guest_database_manager.growth_loops import GrowthLoops

    episode_id, _ = temp_db.upsert_episode({"guest_name": "Experiment Guest", "episode_title": "Experiment"})
    sent = (datetime.now(timezone.utc) - timedelta(days=8)).strftime("%Y-%m-%d %H:%M:%S")
    today = datetime.now(timezone.utc).date().isoformat()
    with temp_db._connect() as conn:
        for index in range(5):
            for arm, likes, saves in (("editorial", 40, 20), ("curiosity", 5, 1)):
                cursor = conn.execute(
                    """INSERT INTO amplification_posts
                       (episode_id, platform, campaign, text, tracked_link, idempotency_key,
                        status, sent_at, copy_arm)
                       VALUES (?, 'x', 'exp', 'text', '', ?, 'sent', ?, ?)""",
                    (episode_id, f"exp-{arm}-{index}", sent, arm),
                )
                conn.execute(
                    """INSERT INTO social_post_engagement
                       (amplification_post_id, episode_id, platform, permalink, platform_post_id,
                        captured_date, impressions, likes, comments, shares, saves, source, error_code)
                       VALUES (?, ?, 'x', 'https://x.com/i/status/1', ?, ?, 1000, ?, 2, 1, ?, 'x_api', '')""",
                    (cursor.lastrowid, episode_id, f"p-{arm}-{index}", today, likes, saves),
                )
        conn.commit()

    loops = GrowthLoops(temp_db.db_path)
    loops.ensure_defaults()
    summary = loops._evaluate_social_experiment_registry()
    assert summary["promotions"] >= 1
    assert any(item.get("decision") == "promote" and item.get("platform") == "x" for item in summary["latest"])
    with temp_db._connect() as conn:
        import json
        settings = json.loads(conn.execute("SELECT settings_json FROM growth_loops WHERE name='social_timing'").fetchone()[0])
    assert settings["preferred_arms"]["copy_arm"] == "editorial"
    assert ExperimentRegistry(temp_db.db_path).latest_evaluations("social:copy_arm")[0]["window"] == "d7"


def test_growth_loop_counts_one_latest_snapshot_per_post_window(temp_db):
    from datetime import datetime, timedelta, timezone
    from guest_database_manager.growth_loops import GrowthLoops
    from guest_database_manager.experiment_registry import ExperimentRegistry

    episode_id, _ = temp_db.upsert_episode({"guest_name": "Snap Guest", "episode_title": "Snap"})
    sent = (datetime.now(timezone.utc) - timedelta(days=12)).strftime("%Y-%m-%d %H:%M:%S")
    with temp_db._connect() as conn:
        for arm in ("editorial", "curiosity"):
            cursor = conn.execute(
                """INSERT INTO amplification_posts
                   (episode_id, platform, campaign, text, tracked_link, idempotency_key, status, sent_at, copy_arm)
                   VALUES (?, 'x', 'exp', 'text', '', ?, 'sent', ?, ?)""",
                (episode_id, f"snap-{arm}", sent, arm),
            )
            post_id = cursor.lastrowid
            for days_after in (3, 4, 5, 6, 7, 8, 9, 10):
                captured = (datetime.now(timezone.utc) - timedelta(days=12 - days_after)).date().isoformat()
                conn.execute(
                    """INSERT INTO social_post_engagement
                       (amplification_post_id, episode_id, platform, permalink, platform_post_id,
                        captured_date, impressions, likes, saves, source, error_code)
                       VALUES (?, ?, 'x', 'https://x.com/i/status/1', ?, ?, 1000, 10, 5, 'x_api', '')
                       ON CONFLICT(amplification_post_id, captured_date) DO NOTHING""",
                    (post_id, episode_id, f"{arm}-{days_after}", captured),
                )
        conn.commit()
    GrowthLoops(temp_db.db_path)._evaluate_social_experiment_registry()
    eval_row = ExperimentRegistry(temp_db.db_path).latest_evaluations("social:copy_arm")[0]
    assert eval_row["window"] == "d7"
    assert eval_row["sample_size"] == 2  # one per post, not one per daily snapshot
    assert eval_row["decision"] == "collect_more"
