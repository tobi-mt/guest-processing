from guest_database_manager.algorithm_playbook import (
    ARCHETYPES, WEEKLY_MIX, first_hour_priority, preflight_package,
)


def test_preflight_package_rewards_specific_curiosity_and_rejects_rage_bait():
    good = preflight_package(
        hook="Why rest feels harder after burnout",
        subtitle="A practical guide to rebuilding energy without guilt",
        key_points=[
            "Recovery often needs quieter boundaries before bigger goals.",
            "Small daily resets can restore attention faster than one long break.",
            "Naming what drains you makes rest specific and easier to protect.",
        ],
        reflection_question="Which boundary would give you the most breathing room this week?",
        archetype="reference_monograph",
        platform="instagram",
    )
    bad = preflight_package(
        hook="You won't believe how this idiot destroyed everything",
        subtitle="You won't believe how this idiot destroyed everything",
        key_points=["Bad"],
        reflection_question="",
        platform="instagram",
    )
    assert good["passed"] is True
    assert good["negative_signal_risk"] is False
    assert good["score"] >= 70
    assert bad["passed"] is False
    assert bad["negative_signal_risk"] is True
    assert bad["fixes"]


def test_first_hour_priority_weights_saves_and_penalises_negative_feedback():
    strong = first_hour_priority(saves=80, replies=20, shares=15, dwell=40, likes=100, negative_feedback=0)
    hollow = first_hour_priority(saves=0, replies=0, shares=0, dwell=0, likes=200, negative_feedback=3)
    assert strong > hollow


def test_weekly_mix_contains_all_three_archetypes():
    assert set(WEEKLY_MIX) == set(ARCHETYPES)
    assert WEEKLY_MIX["reference_monograph"] == 1
    assert WEEKLY_MIX["live_debate_stance"] == 2
    assert WEEKLY_MIX["insider_receipt"] == 1
