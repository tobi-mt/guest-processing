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
