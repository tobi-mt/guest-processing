"""Safe, evidence-led content amplification opportunities.

The engine watches verified reach evidence, identifies episodes worth pushing,
and prepares platform-specific drafts with tracked links. It never publishes,
schedules, contacts a guest, or buys reach on its own.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from guest_database_manager.db_connection import connect_database
from guest_database_manager.episode_planner import build_episode_copy_assist
from guest_database_manager.podcast_insights import PodcastInsights


def _text(value: Any) -> str:
    return str(value or "").strip()


def _tracked_link(url: str, *, platform: str, episode_id: int) -> str:
    """Add first-party UTM parameters without changing the destination."""
    base = _text(url)
    if not base:
        return ""
    try:
        parts = urlsplit(base)
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({
        "utm_source": platform,
        "utm_medium": "social",
        "utm_campaign": f"amplify_episode_{episode_id}",
        "utm_content": "reach_engine",
    })
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


class ContentAmplification:
    """Read-only opportunity scoring and human-approved promotion drafts."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        reach_proof_factory: Optional[Callable[[], Dict[str, Any]]] = None,
    ):
        self.db_path = str(db_path)
        self.insights = PodcastInsights(db_path)
        self.reach_proof_factory = reach_proof_factory

    def _reach_proof(self) -> Dict[str, Any]:
        if not self.reach_proof_factory:
            return {}
        try:
            proof = self.reach_proof_factory() or {}
        except Exception:
            return {}
        return proof if isinstance(proof, dict) else {}

    def _episode_records(self, episode_ids: list[int]) -> Dict[int, Dict[str, Any]]:
        if not episode_ids:
            return {}
        placeholders = ",".join("?" for _ in episode_ids)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                f"""SELECT id, guest_name, guest_email, topic, category, episode_title,
                           published_title, working_title, public_episode_url, show_notes_url,
                           release_date, release_status, transcript_text, published_description
                    FROM episodes WHERE id IN ({placeholders})""",
                episode_ids,
            ).fetchall()
        return {int(row["id"]): dict(row) for row in rows}

    @staticmethod
    def _category_medians(performance: list[dict[str, Any]]) -> tuple[Dict[str, float], float]:
        grouped: Dict[str, list[float]] = {}
        all_values: list[float] = []
        for item in performance:
            if item.get("measurement_status") != "measured" or item.get("activity") is None:
                continue
            if not item.get("release_date"):
                continue
            value = float(item.get("activity") or 0)
            all_values.append(value)
            category = _text(item.get("category"))
            if category:
                grouped.setdefault(category, []).append(value)
        medians = {category: median(values) for category, values in grouped.items() if values}
        return medians, median(all_values) if all_values else 0.0

    @staticmethod
    def _drafts(
        episode: Dict[str, Any],
        copy_assist: Dict[str, Any],
        *,
        title: str,
        guest_name: str,
        category: str,
        activity: Optional[float],
        median_activity: float,
        links: Dict[str, str],
    ) -> Dict[str, str]:
        summary = _text(copy_assist.get("summary")) or f"{guest_name or 'A guest'} joins Mirror Talk for a thoughtful conversation."
        social = _text(copy_assist.get("social_caption")) or summary
        newsletter = _text(copy_assist.get("newsletter_blurb")) or summary
        quote = _text(copy_assist.get("quote_pull"))
        category_line = f" on {category.lower()}" if category else ""
        activity_line = (
            f"Measured lifetime reach so far: {int(activity):,} downloads, plays or views."
            if activity is not None else "Episode-level reach is still being measured."
        )
        median_line = (
            f"Category median: {int(median_activity):,}." if median_activity else ""
        )
        hashtags = "#MirrorTalk #SoulfulConversations #Podcast"
        if category:
            hashtags += " #" + "".join(part for part in category.title() if part.isalnum())
        linkedin = (
            f"{summary}\n\n"
            f"Why this conversation matters now: it gives listeners a grounded way to think about "
            f"{category.lower() if category else 'the human questions behind the work'} without reducing the guest to a slogan.\n\n"
            f"{activity_line} {median_line}\n\n"
            f"If this topic is close to your work, listen here: {links.get('linkedin') or 'Mirror Talk Podcast'}"
        )
        instagram = (
            f"{social}\n\n"
            f"• {quote or 'A conversation about the part of the story that rarely gets airtime.'}\n"
            f"• Practical insight for {category.lower() if category else 'real life'}\n"
            f"• A slower, more honest conversation\n\n"
            f"Listen via the link in bio or here: {links.get('instagram') or 'Mirror Talk Podcast'}\n\n{hashtags}"
        )
        x_thread = (
            f"{title}{category_line}\n\n"
            f"{summary}\n\n"
            f"Listen: {links.get('x') or 'Mirror Talk Podcast'}"
        )
        youtube = (
            f"Title: {title}\n\n"
            f"Description:\n{summary}\n\n"
            f"{activity_line}\n\n"
            f"Mirror Talk: Soulful Conversations explores faith, resilience, purpose, relationships, healing, and personal growth through honest, human conversations.\n\n"
            f"Listen or watch: {links.get('youtube') or 'Mirror Talk Podcast'}"
        )
        guest_kit = (
            f"Guest co-promotion kit for {guest_name or 'our guest'}:\n\n"
            f"Short caption: {social}\n\n"
            f"Newsletter blurb: {newsletter}\n\n"
            f"Link: {links.get('guest') or 'Mirror Talk Podcast'}\n\n"
            "Suggested ask: share the episode with one sentence about why the conversation mattered to you."
        )
        return {
            "linkedin": linkedin.strip(),
            "instagram": instagram.strip(),
            "x": x_thread.strip(),
            "newsletter": newsletter.strip(),
            "youtube": youtube.strip(),
            "guest_co_promotion": guest_kit.strip(),
        }

    def opportunities(
        self,
        *,
        limit: int = 8,
        dashboard: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Return ranked, human-reviewable amplification opportunities."""
        dashboard = dashboard if dashboard is not None else self.insights.dashboard()
        performance = [
            item for item in (dashboard.get("episode_performance") or [])
            if item.get("release_date")
        ]
        category_medians, global_median = self._category_medians(performance)
        records = self._episode_records([
            int(item.get("episode_id") or 0) for item in performance if item.get("episode_id")
        ])
        now = datetime.now(timezone.utc)
        opportunities: list[dict[str, Any]] = []
        for item in performance:
            episode_id = int(item.get("episode_id") or 0)
            record = records.get(episode_id, {})
            if not record:
                continue
            release_date = self._parse_date(item.get("release_date"))
            age_days = max(0, (now - release_date).days) if release_date else None
            measured = item.get("measurement_status") == "measured" and item.get("activity") is not None
            activity = float(item.get("activity") or 0) if measured else None
            category = _text(item.get("category") or record.get("category"))
            category_median = float(category_medians.get(category) or global_median or 0)
            relative = (activity / category_median) if activity is not None and category_median else None
            providers = len(item.get("providers") or [])
            title = _text(item.get("title")) or _text(record.get("published_title")) or _text(record.get("episode_title"))
            guest_name = _text(record.get("guest_name"))

            score, action, reason = 30, "Maintain and monitor", "No urgent amplification signal yet."
            if not measured:
                score, action = 52, "Verify episode-level measurement"
                reason = "No provider has returned episode-level rows yet, so promotion cannot be measured reliably."
            elif age_days is not None and age_days <= 90 and relative is not None and relative < 0.7:
                score, action = 90, "Repromote the fresh episode"
                reason = (
                    f"Released {age_days} days ago and tracking below its category median "
                    f"({int(activity):,} vs {int(category_median):,})."
                )
            elif age_days is not None and age_days > 180 and relative is not None and relative >= 1.3:
                score, action = 87, "Re-amplify an evergreen winner"
                reason = (
                    f"Still outperforming its category median after {age_days} days "
                    f"({int(activity):,} vs {int(category_median):,})."
                )
            elif relative is not None and relative >= 1.2:
                score, action = 80, "Amplify while momentum is high"
                reason = (
                    f"Tracking {int(relative * 100)}% of its category median with {providers} measured provider"
                    f"{'s' if providers != 1 else ''}."
                )
            elif providers <= 1 and activity is not None and relative is not None and relative >= 0.9:
                score, action = 72, "Cross-post to an underused platform"
                reason = "Performing near its category median but measured on only one provider."
            elif age_days is not None and age_days > 365 and relative is not None and relative < 0.6:
                score, action = 56, "Refresh the episode package"
                reason = "Older episode is underperforming; improve show notes, title, and clips before reposting."

            if score < 52:
                continue
            copy_assist = build_episode_copy_assist({
                **record,
                "guest_name": guest_name,
                "episode_title": title,
                "category": category,
                "transcript_text": _text(record.get("transcript_text")),
            })
            base_link = (
                _text(record.get("public_episode_url"))
                or _text(record.get("show_notes_url"))
            )
            tracked_links = {
                platform: _tracked_link(base_link, platform=platform, episode_id=episode_id)
                for platform in ("linkedin", "instagram", "x", "newsletter", "youtube", "guest")
            }
            opportunities.append({
                "episode_id": episode_id,
                "title": title,
                "guest_name": guest_name,
                "category": category,
                "release_date": item.get("release_date"),
                "age_days": age_days,
                "activity": activity,
                "category_median": category_median or None,
                "relative_to_median": round(relative, 2) if relative is not None else None,
                "providers": item.get("providers") or [],
                "provider_count": providers,
                "measurement_status": item.get("measurement_status"),
                "score": score,
                "action": action,
                "reason": reason,
                "tracked_links": tracked_links,
                "drafts": self._drafts(
                    record,
                    copy_assist,
                    title=title,
                    guest_name=guest_name,
                    category=category,
                    activity=activity,
                    median_activity=category_median,
                    links=tracked_links,
                ),
            })
        opportunities.sort(key=lambda item: (-item["score"], item["title"]))
        return {
            "generated_at": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "mode": "advisory_human_approved",
            "guardrails": {
                "publishes_automatically": False,
                "schedules_posts_automatically": False,
                "contacts_guests_automatically": False,
                "buys_reach": False,
                "requires_human_approval": True,
            },
            "reach_proof": self._reach_proof(),
            "opportunities": opportunities[: max(1, min(20, int(limit)))],
        }

    @staticmethod
    def _parse_date(value: Any) -> Optional[datetime]:
        text = _text(value)
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
