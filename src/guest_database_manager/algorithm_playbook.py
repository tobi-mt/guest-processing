"""Attention-science playbook for autonomous social content packages.

Distils the two field guides in ``social_media_algorithms`` into deterministic,
testable preflight checks. The playbook never fabricates claims; it only scores
the structure and clarity of an already source-grounded content package.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable

# Structural archetypes from the algorithm field guide. The weekly mix rotates
# all three instead of repeating a single template until format fatigue sets in.
ARCHETYPES: dict[str, dict[str, Any]] = {
    "reference_monograph": {
        "label": "Reference monograph / visual field guide",
        "purpose": "High bookmark intent, high dwell time, 48-72h shelf life",
        "formats": ("carousel", "document", "newsletter", "youtube"),
        "weekly_slots": 1,
    },
    "live_debate_stance": {
        "label": "Specific stance inside a live conversation",
        "purpose": "Replies, quotes, early velocity, 6-18h shelf life",
        "formats": ("x", "threads", "linkedin", "bluesky"),
        "weekly_slots": 2,
    },
    "insider_receipt": {
        "label": "First-hand data, proof or behind-the-scenes receipt",
        "purpose": "Dark-social shares, trust, follows, 24-48h shelf life",
        "formats": ("instagram", "tiktok", "youtube", "linkedin"),
        "weekly_slots": 1,
    },
}

WEEKLY_MIX = {
    "reference_monograph": 1,
    "live_debate_stance": 2,
    "insider_receipt": 1,
}

SIGNAL_WEIGHTS = {
    "save": 5.0,
    "reply": 4.0,
    "share": 4.5,
    "dwell": 3.0,
    "quote": 3.5,
    "like": 1.0,
    "negative_feedback": -8.0,
}

NEGATIVE_SIGNAL_PATTERNS = (
    r"\b(you won'?t believe|shocking|destroyed|owned|humiliated|rage|scam|idiot|stupid|hate)\b",
)

CLICKBAIT_PATTERNS = (
    r"\b(this one trick|doctors hate|secret they don'?t want|guaranteed|miracle)\b",
)


def _words(value: Any) -> list[str]:
    return re.findall(r"[A-Za-z0-9’'-]+", str(value or ""))


def _has_number(value: str) -> bool:
    return bool(re.search(r"\d", value or ""))


def preflight_package(
    *,
    hook: Any,
    subtitle: Any,
    key_points: Iterable[Any] = (),
    reflection_question: Any = "",
    archetype: str = "reference_monograph",
    platform: str = "",
) -> Dict[str, Any]:
    """Return an explainable 0-100 preflight score and concrete fixes.

    Principles applied:
    - first frame must be readable in ~2 seconds (short, concrete hook)
    - curiosity gap without clickbait or rage bait (negative-signal guardrail)
    - specific facts/numbers beat generic superlatives
    - three meaningful chunks on slides (working-memory capacity)
    - save-worthy utility + a clear response prompt
    - platform/archetype fit and format-fatigue rotation metadata
    """
    hook_text = " ".join(str(hook or "").split())
    subtitle_text = " ".join(str(subtitle or "").split())
    points = [" ".join(str(point or "").split()) for point in key_points if str(point or "").strip()]
    question_text = " ".join(str(reflection_question or "").split())
    hook_words = _words(hook_text)
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool, weight: int, fix: str) -> None:
        checks.append({"name": name, "passed": bool(passed), "weight": weight, "fix": "" if passed else fix})

    add("hook_short_enough_for_two_seconds", 3 <= len(hook_words) <= 10, 18,
        "Keep the hook between 3 and 10 words so frame one is readable in about two seconds.")
    add("hook_is_specific", bool(re.search(r"\d", hook_text) or subtitle_text) or len(hook_words) >= 6, 12,
        "Add a concrete detail or clarifying subtitle instead of a generic promise.")
    add("hook_creates_curiosity_gap", bool(re.search(r"[?:]|how|why|what|when|before|after|without|instead", hook_text, re.I)), 12,
        "Open a clear information gap with a specific tension, question or contrast.")
    add("no_clickbait_or_rage_bait", not any(re.search(pattern, hook_text, re.I) for pattern in (*CLICKBAIT_PATTERNS, *NEGATIVE_SIGNAL_PATTERNS)), 16,
        "Remove hype, insults and rage-bait wording; they trigger mutes/hides and decay reach.")
    add("subtitle_adds_new_information", bool(subtitle_text) and subtitle_text.casefold() not in hook_text.casefold(), 10,
        "Use the subtitle to add new context rather than repeat the hook.")
    add("three_useful_chunks", len(points) == 3 and all(len(_words(point)) >= 6 for point in points), 14,
        "Provide exactly three complete, useful key points (one idea per slide).")
    add("points_are_specific", any(_has_number(point) for point in points) or any(len(_words(point)) >= 10 for point in points), 8,
        "Prefer concrete, specific sentences over generalities.")
    add("clear_response_prompt", question_text.endswith("?") and len(_words(question_text)) >= 4, 10,
        "End with one specific open question that invites replies or saves.")

    score = sum(check["weight"] for check in checks if check["passed"])
    negative_risk = not next(check for check in checks if check["name"] == "no_clickbait_or_rage_bait")["passed"]
    profile = ARCHETYPES.get(archetype, ARCHETYPES["reference_monograph"])
    platform_fit = (not platform) or (platform.lower() in profile["formats"])
    if platform and not platform_fit:
        score = max(0, score - 8)
    return {
        "score": score,
        "passed": score >= 70 and not negative_risk,
        "negative_signal_risk": negative_risk,
        "archetype": archetype if archetype in ARCHETYPES else "reference_monograph",
        "archetype_label": profile["label"],
        "shelf_life": profile["purpose"],
        "platform_fit": platform_fit,
        "checks": checks,
        "fixes": [check["fix"] for check in checks if not check["passed"]],
        "principles": [
            "earn_the_stop", "first_hour_velocity", "dwell_time", "save_share_utility",
            "curiosity_gap", "chunking", "negative_signal_guardrail", "format_fatigue_rotation",
        ],
    }


def first_hour_priority(*, saves: int = 0, replies: int = 0, shares: int = 0, dwell: float = 0.0,
                        likes: int = 0, negative_feedback: int = 0) -> float:
    """Weighted early-signal score; negative feedback is subtracted, not ignored."""
    return round(
        float(saves) * SIGNAL_WEIGHTS["save"]
        + float(replies) * SIGNAL_WEIGHTS["reply"]
        + float(shares) * SIGNAL_WEIGHTS["share"]
        + float(dwell) * SIGNAL_WEIGHTS["dwell"]
        + float(likes) * SIGNAL_WEIGHTS["like"]
        + float(negative_feedback) * SIGNAL_WEIGHTS["negative_feedback"],
        3,
    )
