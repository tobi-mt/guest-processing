"""Explainable guest decision-support scoring for the Mirror Talk dashboard."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable
from urllib.parse import urlsplit

from guest_database_manager.production_governance import classify_focus


MIRROR_TALK_KEYWORDS = (
    "healing",
    "hope",
    "purpose",
    "faith",
    "reflection",
    "resilience",
    "growth",
    "transformation",
    "mental",
    "wellbeing",
    "well-being",
    "story",
    "honesty",
    "community",
    "meaning",
    "soul",
    "relationship",
    "family",
    "legacy",
    "identity",
)

LOW_EFFORT_PHRASES = (
    "n/a",
    "none",
    "not sure",
    "anything",
    "whatever",
    "test",
)

PROMOTIONAL_PHRASES = (
    "book a call",
    "buy now",
    "sales funnel",
    "lead generation",
    "seo",
    "guest post",
    "backlink",
    "crypto",
    "casino",
)

WORLDVIEW_CAUTION_PHRASES = (
    "witchcraft",
    "occult",
    "tarot",
    "manifestation",
    "law of attraction",
    "new age",
    "crystal healing",
    "channeling",
    "mediumship",
    "psychic",
    "spell work",
)

VALUES_FRICTION_PHRASES = (
    "anything goes",
    "my truth only",
    "no right or wrong",
    "do whatever feels good",
    "fame at all costs",
    "success at any cost",
    "controversy sells",
)


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _normalize_text(value: Any) -> str:
    return _clean_text(value).casefold()


def _word_count(value: Any) -> int:
    return len([word for word in _clean_text(value).split() if word])


def _contains_any(text: str, phrases: Iterable[str]) -> bool:
    normalized = _normalize_text(text)
    return any(phrase in normalized for phrase in phrases)


def _keyword_matches(text: str, keywords: Iterable[str]) -> list[str]:
    normalized = _normalize_text(text)
    return [keyword for keyword in keywords if keyword in normalized]


def _theme_tokens(guest: Dict[str, Any]) -> set[str]:
    """Extract lightweight thematic tokens from a guest profile."""
    fields = [
        guest.get("background"),
        guest.get("profession"),
        guest.get("passionate_topics"),
        guest.get("message_takeaway"),
        guest.get("core_values"),
        guest.get("additional_info"),
    ]
    tokens: set[str] = set()
    for field in fields:
        for raw_token in _clean_text(field).replace(",", " ").replace(".", " ").split():
            token = raw_token.strip(" -_/").casefold()
            if len(token) >= 5:
                tokens.add(token)
    return tokens


def _website_host(value: Any) -> str:
    text = _clean_text(value)
    if not text:
        return ""
    normalized = text if "://" in text else f"https://{text}"
    try:
        host = urlsplit(normalized).netloc.casefold()
    except ValueError:
        return ""
    return re.sub(r"^www\.", "", host)


def _identity_conflict_signals(
    guest: Dict[str, Any],
    all_guests: Iterable[Dict[str, Any]],
    index: Dict[str, Dict[str, list[str]]] | None = None,
) -> Dict[str, Any]:
    """Detect suspicious shared-email and shared-domain patterns across guest records.

    ``index`` is an optional lookup built once by :func:`_build_identity_index`.
    Passing it turns the per-guest scan into O(1) lookups during bulk enrichment.
    """
    current_name = _normalize_text(guest.get("full_name") or guest.get("name"))
    current_email = _normalize_text(guest.get("email"))
    current_host = _website_host(guest.get("website"))
    email_conflicts: list[str] = []
    host_conflicts: list[str] = []

    if index is not None:
        email_conflicts = [
            name for name in index["by_email"].get(current_email, [])
            if _normalize_text(name) != current_name
        ][:3]
        host_conflicts = [
            name for name in index["by_host"].get(current_host, [])
            if _normalize_text(name) != current_name
        ][:3]
        return {
            "email_conflicts": email_conflicts,
            "host_conflicts": host_conflicts,
        }

    for other in all_guests:
        other_name = _normalize_text(other.get("full_name") or other.get("name"))
        if not other_name or other_name == current_name:
            continue
        if current_email and _normalize_text(other.get("email")) == current_email:
            email_conflicts.append(_clean_text(other.get("full_name") or other.get("name")))
        if current_host and _website_host(other.get("website")) == current_host:
            host_conflicts.append(_clean_text(other.get("full_name") or other.get("name")))

    return {
        "email_conflicts": email_conflicts[:3],
        "host_conflicts": host_conflicts[:3],
    }


def _build_identity_index(all_guests: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, list[str]]]:
    """Index guest names by normalized email and website host once per enrichment run."""
    index: Dict[str, Dict[str, list[str]]] = {"by_email": {}, "by_host": {}}
    for other in all_guests:
        name = _clean_text(other.get("full_name") or other.get("name"))
        if not name:
            continue
        email = _normalize_text(other.get("email"))
        if email:
            index["by_email"].setdefault(email, []).append(name)
        host = _website_host(other.get("website"))
        if host:
            index["by_host"].setdefault(host, []).append(name)
    return index


def _build_accepted_index(
    accepted_history: Iterable[Dict[str, Any]],
) -> list[tuple[str, set[str]]]:
    """Precompute accepted-guest name and theme tokens once per enrichment run."""
    entries: list[tuple[str, set[str]]] = []
    for accepted_guest in accepted_history:
        accepted_name = _clean_text(accepted_guest.get("full_name") or accepted_guest.get("name"))
        if not accepted_name:
            continue
        entries.append((accepted_name, _theme_tokens(accepted_guest)))
    return entries


def _accepted_history_signal(
    guest: Dict[str, Any],
    accepted_history: Iterable[Dict[str, Any]],
    index: list[tuple[str, set[str]]] | None = None,
) -> Dict[str, Any]:
    """Compare a guest with previously accepted guests using only stored profile themes."""
    current_name = _normalize_text(guest.get("full_name") or guest.get("name"))
    current_tokens = _theme_tokens(guest)
    if not current_tokens:
        return {"bonus": 0.0, "reason": "", "matches": []}

    if index is None:
        index = _build_accepted_index(accepted_history)

    ranked_matches: list[tuple[int, str]] = []
    for accepted_name, accepted_tokens in index:
        if not accepted_name or _normalize_text(accepted_name) == current_name:
            continue
        overlap = current_tokens.intersection(accepted_tokens)
        if len(overlap) >= 2:
            ranked_matches.append((len(overlap), accepted_name))

    ranked_matches.sort(key=lambda item: (-item[0], item[1].casefold()))
    top_matches = [name for _, name in ranked_matches[:3]]
    if not top_matches:
        return {"bonus": 0.0, "reason": "", "matches": []}

    strongest_overlap = ranked_matches[0][0]
    bonus = min(10.0, 2.5 * strongest_overlap)
    if len(top_matches) == 1:
        reason = f"shares themes with a guest you previously accepted ({top_matches[0]})"
    else:
        reason = f"shares themes with guests you previously accepted ({', '.join(top_matches[:2])})"
    return {"bonus": bonus, "reason": reason, "matches": top_matches}


def _build_signals(score: float, strengths: list[str], cautions: list[str], matched_keywords: list[str]) -> list[Dict[str, str]]:
    """Build compact UI signals from the score and explanation."""
    signals: list[Dict[str, str]] = []
    if score >= 75:
        signals.append({"label": "Strong Fit", "tone": "good"})
    elif score >= 55:
        signals.append({"label": "Promising", "tone": "good"})
    elif score < 35:
        signals.append({"label": "High Risk", "tone": "warning"})

    if matched_keywords:
        signals.append({"label": "Mirror Talk Fit", "tone": "good"})
    if any("complete" in reason or "thoughtful" in reason for reason in strengths):
        signals.append({"label": "Thoughtful Intake", "tone": "good"})
    if any("missing email" in reason for reason in cautions):
        signals.append({"label": "Missing Email", "tone": "warning"})
    if any("too brief" in reason or "low-effort" in reason for reason in cautions):
        signals.append({"label": "Thin Answers", "tone": "warning"})
    if any("promotional" in reason or "spam" in reason for reason in cautions):
        signals.append({"label": "Promotional Risk", "tone": "warning"})
    if any("worldview" in reason or "faith" in reason or "values" in reason for reason in cautions):
        signals.append({"label": "Worldview Caution", "tone": "warning"})
    if any("agency" in reason or "shared inbox" in reason or "website domain is shared" in reason for reason in cautions):
        signals.append({"label": "Identity Check", "tone": "warning"})
    return signals[:4]


def build_strategic_guest_scorecard(guest: Dict[str, Any]) -> Dict[str, Any]:
    """Score the six producer-review dimensions without inventing audience evidence."""
    background = " ".join(_clean_text(guest.get(key)) for key in ("background", "life_experiences", "motivation"))
    listener_value = " ".join(_clean_text(guest.get(key)) for key in ("passionate_topics", "message_takeaway"))
    depth = " ".join(_clean_text(guest.get(key)) for key in ("core_values", "additional_info", "favorite_quote"))
    public_credibility = " ".join(_clean_text(guest.get(key)) for key in ("profession", "podcast_experience"))
    matched = _keyword_matches(" ".join((background, listener_value, depth)), MIRROR_TALK_KEYWORDS)
    dimensions = {
        "transformation_story": min(100, _word_count(background) * 2.5),
        "audience_relevance": min(100, 20 + len(set(matched)) * 12) if listener_value else 0,
        "expertise_credibility": min(100, _word_count(public_credibility) * 3 + (20 if guest.get("website") else 0)),
        "emotional_depth": min(100, _word_count(depth) * 2.5 + _word_count(guest.get("message_takeaway"))),
        # Presence proves a distribution route, not audience size or willingness.
        "distribution_potential": (35 if guest.get("social_media_handles") else 0) + (25 if guest.get("website") else 0),
        "originality": min(100, len(_theme_tokens(guest)) * 4),
    }
    dimensions["distribution_potential"] = min(80, dimensions["distribution_potential"])
    weights = {
        "transformation_story": 25,
        "audience_relevance": 20,
        "expertise_credibility": 15,
        "emotional_depth": 15,
        "distribution_potential": 15,
        "originality": 10,
    }
    editorial_keys = tuple(key for key in weights if key != "distribution_potential")
    editorial_weight = sum(weights[key] for key in editorial_keys)
    editorial_score = round(sum(dimensions[key] * weights[key] for key in editorial_keys) / editorial_weight, 1)
    distribution_score = round(dimensions["distribution_potential"], 1)
    gaps = []
    if dimensions["transformation_story"] < 50:
        gaps.append("Transformation story needs more first-person evidence.")
    if dimensions["distribution_potential"] < 50:
        gaps.append("Distribution capacity or willingness is not yet evidenced.")
    if dimensions["emotional_depth"] < 50:
        gaps.append("Emotional depth needs human review.")
    return {
        "score": editorial_score,
        "editorial_score": editorial_score,
        "distribution_planning_score": distribution_score,
        "dimensions": {key: {"score": round(value, 1), "weight_pct": weights[key]} for key, value in dimensions.items()},
        "booking_band": "exceptional" if editorial_score >= 85 else "eligible" if editorial_score >= 70 else "below_threshold",
        "minimum_booking_score": 70,
        "distribution_affects_editorial_eligibility": False,
        "evidence_gaps": gaps,
        "advisory_only": True,
        "model_version": "mirror-talk-strategic-guest-v1",
    }


def score_guest(
    guest: Dict[str, Any],
    accepted_history: Iterable[Dict[str, Any]] | None = None,
    all_guests: Iterable[Dict[str, Any]] | None = None,
    *,
    identity_index: Dict[str, Dict[str, list[str]]] | None = None,
    accepted_index: list[tuple[str, set[str]]] | None = None,
) -> Dict[str, Any]:
    """Return an explainable recommendation payload for a single guest.

    Passing ``identity_index``/``accepted_index`` is optional and only affects
    performance for bulk callers; results are identical to the full scan.
    """
    background = _clean_text(guest.get("background"))
    profession = _clean_text(guest.get("profession"))
    passionate_topics = _clean_text(guest.get("passionate_topics"))
    message_takeaway = _clean_text(guest.get("message_takeaway"))
    podcast_experience = _clean_text(guest.get("podcast_experience"))
    additional_info = _clean_text(guest.get("additional_info"))
    core_values = _clean_text(guest.get("core_values"))
    favorite_quote = _clean_text(guest.get("favorite_quote"))
    faith = _clean_text(guest.get("faith") or guest.get("faith_practice"))
    alignment = _clean_text(guest.get("alignment"))
    website = _clean_text(guest.get("website"))
    social_handles = _clean_text(guest.get("social_media_handles"))
    email = _clean_text(guest.get("email"))

    long_form_blocks = [
        background,
        profession,
        passionate_topics,
        message_takeaway,
        additional_info,
        core_values,
    ]
    combined_long_form = "\n".join(block for block in long_form_blocks if block)
    combined_profile = "\n".join(
        block
        for block in [
            background,
            profession,
            passionate_topics,
            message_takeaway,
            additional_info,
            core_values,
            favorite_quote,
            faith,
            alignment,
            podcast_experience,
        ]
        if block
    )

    score = 0.0
    strengths: list[str] = []
    cautions: list[str] = []

    total_long_words = sum(_word_count(block) for block in long_form_blocks)
    answered_long_fields = sum(1 for block in long_form_blocks if _word_count(block) >= 8)

    score += min(total_long_words / 3.5, 30)
    if answered_long_fields >= 4 and total_long_words >= 70:
        score += 16
        strengths.append("shared a complete, thoughtful intake")
    elif answered_long_fields >= 2:
        score += 8
        strengths.append("gave enough context to review meaningfully")
    else:
        score -= 14
        cautions.append("answers are too brief to assess with confidence")

    matched_keywords = _keyword_matches(combined_profile, MIRROR_TALK_KEYWORDS)
    if matched_keywords:
        score += min(18, 4 + len(set(matched_keywords)) * 2)
        strengths.append("themes align well with Mirror Talk conversations")
    else:
        cautions.append("clear Mirror Talk thematic fit is not obvious yet")

    if website:
        score += 5
        strengths.append("has a website or public home base")
    if social_handles:
        score += 4
        strengths.append("has public social presence for promotion")
    if podcast_experience:
        score += 5
        strengths.append("appears comfortable with interviews or speaking")
    if email:
        score += 4
    else:
        score -= 16
        cautions.append("missing email will slow outreach and booking")

    if _contains_any(combined_long_form, LOW_EFFORT_PHRASES):
        score -= 10
        cautions.append("some answers feel low-effort or placeholder-like")

    if _contains_any(combined_profile, PROMOTIONAL_PHRASES):
        score -= 16
        cautions.append("language reads more promotional than conversational")

    worldview_text = "\n".join(block for block in [passionate_topics, core_values, faith, alignment, additional_info, favorite_quote] if block)
    worldview_cues = _keyword_matches(worldview_text, WORLDVIEW_CAUTION_PHRASES)
    values_friction_cues = _keyword_matches(worldview_text, VALUES_FRICTION_PHRASES)
    if worldview_cues:
        score -= min(18, 8 + len(set(worldview_cues)) * 2)
        cautions.append("worldview or spiritual framing may sit outside Mirror Talk's faith-sensitive tone")
    if values_friction_cues:
        score -= min(14, 6 + len(set(values_friction_cues)) * 2)
        cautions.append("stated values may be out of step with the reflective, grounded tone you usually want")
    normalized_alignment = _normalize_text(alignment)
    if normalized_alignment.startswith("no"):
        score -= 8
        cautions.append("the guest does not currently see a clear fit with Mirror Talk's soulful conversation style")
    normalized_faith = _normalize_text(faith)
    if normalized_faith.startswith("yes"):
        score += 3
        strengths.append("has a clearly stated spiritual or faith practice")

    if _word_count(background) < 10 and _word_count(profession) < 10:
        score -= 8
        cautions.append("personal and professional background is still too thin")

    if not passionate_topics:
        score -= 8
        cautions.append("discussion themes are not clearly defined")
    if not message_takeaway:
        score -= 6
        cautions.append("listener takeaway is not clearly stated")

    accepted_history_signal = _accepted_history_signal(guest, accepted_history or [], index=accepted_index)
    if accepted_history_signal["bonus"] > 0:
        score += accepted_history_signal["bonus"]
        strengths.append(accepted_history_signal["reason"])

    identity_conflicts = _identity_conflict_signals(guest, all_guests or [], index=identity_index)
    if identity_conflicts["email_conflicts"]:
        score -= 8
        cautions.append("same email appears on other guest records, which may indicate an agency or shared inbox submission")
    if identity_conflicts["host_conflicts"]:
        score -= 4
        cautions.append("the website domain is shared across multiple guest names, so identity should be confirmed carefully")

    score = max(0.0, min(100.0, round(score, 1)))

    if score >= 58:
        suggested_decision = "approve"
        recommendation_label = "Strong Approve"
        confidence = "high"
    elif score >= 50:
        suggested_decision = "review"
        recommendation_label = "Promising Review"
        confidence = "medium"
    elif score >= 35:
        suggested_decision = "review"
        recommendation_label = "Needs Human Review"
        confidence = "medium"
    else:
        suggested_decision = "decline"
        recommendation_label = "Likely Decline"
        confidence = "high" if len(cautions) >= 2 else "medium"

    summary: str
    if suggested_decision == "approve":
        summary = "Strong fit for a meaningful Mirror Talk conversation."
    elif suggested_decision == "decline":
        summary = "Current intake does not yet make a strong enough case."
    else:
        summary = "Worth a human look, but not yet a clear yes."

    return {
        "score": score,
        "suggested_decision": suggested_decision,
        "recommendation_label": recommendation_label,
        "confidence": confidence,
        "summary": summary,
        "strengths": strengths[:3],
        "cautions": cautions[:3],
        "signals": _build_signals(score, strengths, cautions, matched_keywords),
        "accepted_guest_matches": accepted_history_signal["matches"],
        "identity_flags": identity_conflicts,
        "model_version": "mirror-talk-intake-v1",
        "advisory_only": True,
        "source_fields": [
            "application answers",
            "public guest research" if guest.get("guest_research") else "application answers only",
            "historical accepted guest patterns",
        ],
        "research_freshness": guest.get("guest_research_updated_at") or "not enriched",
        "strategic_scorecard": build_strategic_guest_scorecard(guest),
        "focus_classification": classify_focus(guest),
    }


def enrich_guests_with_recommendations(guests: Iterable[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Attach decision-support payloads to guest records."""
    guest_list = list(guests)
    accepted_history = [
        guest for guest in guest_list
        if _normalize_text(guest.get("email_status")) == "accepted"
    ]
    identity_index = _build_identity_index(guest_list)
    accepted_index = _build_accepted_index(accepted_history)
    enriched: list[Dict[str, Any]] = []
    for guest in guest_list:
        recommendation = score_guest(
            guest,
            accepted_history=accepted_history,
            all_guests=guest_list,
            identity_index=identity_index,
            accepted_index=accepted_index,
        )
        enriched_guest = dict(guest)
        enriched_guest["decision_support"] = recommendation
        enriched.append(enriched_guest)
    return enriched


def build_guest_recommendation_stats(guests: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Summarize dashboard decision-support metrics."""
    guest_list = list(guests)
    if not guest_list:
        return {
            "strong_fits": 0,
            "review_queue": 0,
            "high_risk": 0,
            "average_score": 0,
        }

    strong_fits = 0
    review_queue = 0
    high_risk = 0
    total_score = 0.0

    for guest in guest_list:
        support = guest.get("decision_support") or score_guest(guest)
        total_score += float(support.get("score") or 0)
        decision = support.get("suggested_decision")
        score = float(support.get("score") or 0)
        if decision == "approve":
            strong_fits += 1
        elif decision == "decline" or score < 35:
            high_risk += 1
        else:
            review_queue += 1

    return {
        "strong_fits": strong_fits,
        "review_queue": review_queue,
        "high_risk": high_risk,
        "average_score": round(total_score / len(guest_list)),
    }


def evaluate_guest_recommendations(guests: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Evaluate advisory scores against explicit historical decisions by band."""
    decided = [
        guest for guest in guests
        if _normalize_text(guest.get("email_status")) in {"accepted", "rejected", "declined"}
        and isinstance(guest.get("decision_support"), dict)
    ]
    bands = ((0, 34), (35, 49), (50, 57), (58, 100))
    precision = []
    disagreements = 0
    for lower, upper in bands:
        rows = [guest for guest in decided if lower <= float(guest["decision_support"].get("score", 0)) <= upper]
        accepted = sum(1 for guest in rows if _normalize_text(guest.get("email_status")) == "accepted")
        precision.append(
            {
                "band": f"{lower}-{upper}",
                "count": len(rows),
                "acceptance_precision": round(accepted / len(rows), 3) if rows else None,
            }
        )
        disagreements += sum(
            1 for guest in rows
            if (guest["decision_support"].get("suggested_decision") == "approve")
            != (_normalize_text(guest.get("email_status")) == "accepted")
        )
    return {
        "model_version": "mirror-talk-intake-v1",
        "evaluated_decisions": len(decided),
        "precision_by_score_band": precision,
        "disagreement_count": disagreements,
        "override_rate": round(disagreements / len(decided), 3) if decided else None,
        "calibration_status": "insufficient_sample" if len(decided) < 30 else "monitor",
    }
