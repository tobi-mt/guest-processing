"""Safe, evidence-led content amplification opportunities.

The engine watches verified reach evidence, identifies episodes worth pushing,
and prepares platform-specific drafts with tracked links. It never publishes,
schedules, contacts a guest, or buys reach on its own.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape as html_escape
from io import BytesIO
import os
from pathlib import Path
import sqlite3
from statistics import median
import textwrap
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from PIL import Image, ImageDraw, ImageFont

from guest_database_manager.db_connection import connect_database
from guest_database_manager.episode_planner import build_episode_copy_assist
from guest_database_manager.podcast_insights import PodcastInsights


def _text(value: Any) -> str:
    return str(value or "").strip()


def _retry_locked(operation: Callable[[], Any], *, attempts: int = 4) -> Any:
    """Retry a short SQLite write when another worker briefly holds the write lock."""
    for attempt in range(attempts):
        try:
            return operation()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == attempts - 1:
                raise
            time.sleep(0.4 * (attempt + 1))
    return None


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


def _redirect_link(base_url: str, *, episode_id: int, platform: str) -> str:
    """Return a first-party redirect that logs the click before forwarding."""
    base = _text(base_url).rstrip("/")
    if not base:
        return ""
    query = urlencode({
        "episode": episode_id,
        "platform": platform,
        "campaign": f"amplify_episode_{episode_id}",
    })
    return f"{base}/r/amplify?{query}"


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

    def episode_record(self, episode_id: int) -> Optional[Dict[str, Any]]:
        return self._episode_records([int(episode_id)]).get(int(episode_id))

    @staticmethod
    def episode_destination(record: Dict[str, Any]) -> str:
        return _text(record.get("public_episode_url")) or _text(record.get("show_notes_url"))

    def record_click(
        self,
        *,
        episode_id: int,
        platform: str,
        campaign: str,
        destination: str,
        referrer: str = "",
    ) -> None:
        """Persist one first-party amplification click without storing personal data."""
        with connect_database(self.db_path) as conn:
            conn.execute(
                """INSERT INTO amplification_clicks
                   (episode_id, platform, campaign, destination, referrer)
                   VALUES (?, ?, ?, ?, ?)""",
                (int(episode_id), _text(platform)[:40], _text(campaign)[:120], _text(destination)[:2000], _text(referrer)[:500]),
            )
            conn.commit()

    def performance(self) -> Dict[str, Any]:
        """Return first-party click attribution by platform and campaign."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                """SELECT platform, campaign, episode_id, COUNT(*) AS clicks,
                          MAX(clicked_at) AS last_click_at
                   FROM amplification_clicks
                   GROUP BY platform, campaign, episode_id
                   ORDER BY clicks DESC, platform"""
            ).fetchall()]
            totals = [dict(row) for row in conn.execute(
                """SELECT platform, COUNT(*) AS clicks
                   FROM amplification_clicks GROUP BY platform ORDER BY clicks DESC"""
            ).fetchall()]
        by_episode: Dict[int, Dict[str, int]] = {}
        for row in rows:
            episode_id = int(row["episode_id"])
            by_episode.setdefault(episode_id, {})[str(row["platform"])] = int(row["clicks"])
        return {
            "by_platform": totals,
            "by_episode": by_episode,
            "rows": rows,
            "total_clicks": sum(int(row["clicks"]) for row in totals),
        }

    def quote_card_png(self, episode_id: int) -> bytes:
        """Build a 1080×1080 PNG quote card suitable for Instagram upload."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        title = _text(record.get("published_title")) or _text(record.get("episode_title")) or "Mirror Talk"
        guest = _text(record.get("guest_name")) or "A Soulful Conversation"
        quote = _text(record.get("published_description")) or _text(record.get("topic")) or "A conversation worth carrying forward."
        quote = " ".join(quote.split())[:220]
        category = _text(record.get("category")) or "Mirror Talk"
        image = Image.new("RGB", (1080, 1080), "#1a120d")
        draw = ImageDraw.Draw(image)
        draw.rectangle((72, 72, 1008, 1008), outline="#c43d00", width=3)
        title_font = self._card_font(28)
        guest_font = self._card_font(52, bold=True)
        quote_font = self._card_font(48)
        footer_font = self._card_font(26)
        draw.text((112, 132), f"MIRROR TALK · {category.upper()[:60]}", fill="#c43d00", font=title_font)
        draw.text((112, 220), guest[:80], fill="#f4eadf", font=guest_font)
        y = 340
        for line in textwrap.wrap(f"“{quote}”", width=30)[:8]:
            draw.text((112, y), line, fill="#fff7ee", font=quote_font)
            y += 64
        draw.text((112, 900), title[:90], fill="#f4eadf", font=footer_font)
        draw.text((112, 958), "SOULFUL CONVERSATIONS FOR CLARITY & GROWTH", fill="#c43a00", font=title_font)
        output = BytesIO()
        image.save(output, format="PNG", optimize=True)
        return output.getvalue()

    @staticmethod
    def _card_font(size: int, *, bold: bool = False):
        candidates = (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold
            else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        )
        for path in candidates:
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()

    def quote_card_svg(self, episode_id: int) -> str:
        """Build a simple, on-brand quote card SVG from verified episode metadata."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        title = _text(record.get("published_title")) or _text(record.get("episode_title")) or "Mirror Talk"
        guest = _text(record.get("guest_name")) or "A Soulful Conversation"
        quote = _text(record.get("published_description")) or _text(record.get("topic")) or "A conversation worth carrying forward."
        quote = " ".join(quote.split())[:220]
        category = _text(record.get("category")) or "Mirror Talk"
        title = html_escape(title[:120])
        guest = html_escape(guest[:80])
        quote = html_escape(quote)
        category = html_escape(category[:60])
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1080" viewBox="0 0 1080 1080" role="img" aria-label="Mirror Talk quote card for {title}">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#1a120d"/>
      <stop offset="1" stop-color="#3a1a0c"/>
    </linearGradient>
  </defs>
  <rect width="1080" height="1080" fill="url(#bg)"/>
  <rect x="72" y="72" width="936" height="936" rx="42" fill="none" stroke="#c43d00" stroke-width="3"/>
  <text x="112" y="170" fill="#c43d00" font-family="Georgia, serif" font-size="30" letter-spacing="6">MIRROR TALK · {category.upper()}</text>
  <text x="112" y="300" fill="#f4eadf" font-family="Georgia, serif" font-size="54" font-weight="bold">{guest}</text>
  <foreignObject x="112" y="360" width="856" height="430">
    <div xmlns="http://www.w3.org/1999/xhtml" style="font-family:Georgia,serif;font-size:52px;line-height:1.18;color:#fff7ee;">“{quote}”</div>
  </foreignObject>
  <text x="112" y="900" fill="#f4eadf" font-family="Georgia, serif" font-size="36">{title}</text>
  <text x="112" y="958" fill="#c43a00" font-family="Helvetica, Arial, sans-serif" font-size="26" letter-spacing="3">SOULFUL CONVERSATIONS FOR CLARITY &amp; GROWTH</text>
</svg>"""

    @staticmethod
    def publishing_webhook_configured() -> bool:
        return bool(os.environ.get("MIRROR_TALK_AMPLIFICATION_WEBHOOK_URL", "").strip())

    @staticmethod
    def bundle_social_configured() -> bool:
        return bool(
            os.environ.get("BUNDLE_SOCIAL_API_KEY", "").strip()
            and os.environ.get("BUNDLE_SOCIAL_TEAM_ID", "").strip()
        )

    @staticmethod
    def autopublish_settings() -> Dict[str, Any]:
        enabled = os.environ.get(
            "MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_ENABLED", "false"
        ).strip().lower() == "true"
        raw_platforms = os.environ.get(
            "MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS",
            "linkedin,x,instagram,facebook,threads,bluesky",
        )
        platforms = [
            item.strip().lower()
            for item in raw_platforms.split(",")
            if item.strip().lower() in {
                "linkedin", "x", "instagram", "facebook", "threads", "bluesky",
                "youtube", "tiktok", "reddit", "newsletter",
            }
        ]
        try:
            min_score = int(float(os.environ.get("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_MIN_SCORE", "85")))
        except (TypeError, ValueError):
            min_score = 85
        try:
            daily_limit = int(float(os.environ.get("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_DAILY_LIMIT", "2")))
        except (TypeError, ValueError):
            daily_limit = 2
        webhook_configured = ContentAmplification.publishing_webhook_configured()
        bundle_configured = ContentAmplification.bundle_social_configured()
        return {
            "enabled": enabled,
            "allowed_platforms": platforms,
            "min_score": max(0, min(100, min_score)),
            "daily_limit": max(1, min(10, daily_limit)),
            "webhook_configured": webhook_configured,
            "bundle_social_configured": bundle_configured,
            "publishing_configured": webhook_configured or bundle_configured,
        }

    def queue_auto_publish(
        self,
        opportunities: list[dict[str, Any]],
        *,
        allowed_platforms: list[str],
        min_score: int = 85,
        daily_limit: int = 2,
    ) -> Dict[str, int]:
        """Queue high-confidence drafts for the publishing worker, idempotently."""
        allowed = [
            platform for platform in allowed_platforms
            if platform in {
                "linkedin", "x", "instagram", "facebook", "threads", "bluesky",
                "newsletter",
            }
        ]
        if not allowed:
            return {"queued": 0, "skipped": 0}
        with connect_database(self.db_path) as conn:
            used_today = int(conn.execute(
                "SELECT COUNT(*) FROM amplification_posts WHERE DATE(created_at) = DATE('now')"
            ).fetchone()[0])
            remaining = max(0, int(daily_limit) - used_today)
            queued = 0
            skipped = 0
            for item in sorted(opportunities, key=lambda value: -int(value.get("score") or 0)):
                if remaining <= 0:
                    break
                if int(item.get("score") or 0) < int(min_score):
                    continue
                episode_id = int(item.get("episode_id") or 0)
                campaign = f"amplify_episode_{episode_id}"
                for platform in allowed:
                    if remaining <= 0:
                        break
                    text = _text((item.get("drafts") or {}).get(platform))
                    if not text:
                        skipped += 1
                        continue
                    tracked_link = _text((item.get("tracked_links") or {}).get(platform))
                    idempotency_key = f"amplify:{episode_id}:{platform}:{campaign}"
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO amplification_posts
                           (episode_id, platform, campaign, text, tracked_link, idempotency_key, status)
                           VALUES (?, ?, ?, ?, ?, ?, 'queued')""",
                        (episode_id, platform, campaign, text, tracked_link, idempotency_key),
                    )
                    if cursor.rowcount:
                        queued += 1
                        remaining -= 1
                    else:
                        skipped += 1
            conn.commit()
        return {"queued": queued, "skipped": skipped}

    def claim_due_posts(self, *, limit: int = 5) -> list[Dict[str, Any]]:
        """Atomically claim queued posts for the publishing worker."""
        claimed: list[Dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT * FROM amplification_posts
                   WHERE status = 'queued'
                     AND (next_attempt_at IS NULL OR next_attempt_at <= CURRENT_TIMESTAMP)
                   ORDER BY id LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
            for row in rows:
                cursor = conn.execute(
                    "UPDATE amplification_posts SET status = 'sending' WHERE id = ? AND status = 'queued'",
                    (int(row["id"]),),
                )
                if cursor.rowcount:
                    claimed.append(dict(row))
            conn.commit()
        return claimed

    def record_external_post(
        self,
        *,
        episode_id: int,
        platform: str,
        text: str,
        idempotency_key: str,
        provider: str,
        provider_status: str,
        provider_post_id: str = "",
        provider_permalink: str = "",
    ) -> None:
        """Persist a human-approved post so engagement can be tracked later."""
        with connect_database(self.db_path) as conn:
            conn.execute(
                """INSERT OR IGNORE INTO amplification_posts
                   (episode_id, platform, campaign, text, tracked_link, idempotency_key,
                    status, attempts, sent_at, provider, provider_status,
                    provider_post_id, provider_permalink)
                   VALUES (?, ?, ?, ?, '', ?, 'sent', 0, CURRENT_TIMESTAMP, ?, ?, ?, ?)""",
                (
                    int(episode_id),
                    str(platform),
                    f"amplify_episode_{int(episode_id)}",
                    _text(text),
                    _text(idempotency_key)[:200],
                    _text(provider)[:80],
                    _text(provider_status)[:40],
                    _text(provider_post_id)[:200],
                    _text(provider_permalink)[:1000],
                ),
            )
            conn.commit()

    def mark_post_sent(
        self,
        post_id: int,
        *,
        provider: str = "",
        provider_status: str = "",
        provider_post_id: str = "",
        provider_permalink: str = "",
    ) -> None:
        def write() -> None:
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE amplification_posts
                       SET status = 'sent', sent_at = CURRENT_TIMESTAMP, last_error = '',
                           provider = ?, provider_status = ?, provider_post_id = ?, provider_permalink = ?
                       WHERE id = ?""",
                    (
                        _text(provider)[:80],
                        _text(provider_status)[:40],
                        _text(provider_post_id)[:200],
                        _text(provider_permalink)[:1000],
                        int(post_id),
                    ),
                )
                conn.commit()
        _retry_locked(write)

    def mark_post_failed(
        self,
        post_id: int,
        *,
        error: str,
        attempts: int,
        next_attempt_at: Optional[str],
        terminal: bool,
        provider_status: str = "",
    ) -> None:
        def write() -> None:
            with connect_database(self.db_path) as conn:
                conn.execute(
                    """UPDATE amplification_posts
                       SET status = ?, attempts = ?, last_error = ?, next_attempt_at = ?, provider_status = ?
                       WHERE id = ?""",
                    (
                        "failed" if terminal else "queued",
                        int(attempts),
                        _text(error)[:500],
                        next_attempt_at,
                        _text(provider_status)[:40],
                        int(post_id),
                    ),
                )
                conn.commit()
        _retry_locked(write)

    def recent_posts_for_reconciliation(self, *, limit: int = 10) -> list[Dict[str, Any]]:
        """Return accepted posts whose provider outcome still needs confirmation."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            return [dict(row) for row in conn.execute(
                """SELECT * FROM amplification_posts
                   WHERE status = 'sent'
                     AND (provider_status = '' OR provider_status NOT IN ('POSTED', 'ERROR'))
                   ORDER BY id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()]

    def update_post_provider(
        self,
        post_id: int,
        *,
        provider_status: str,
        provider_post_id: str = "",
        provider_permalink: str = "",
        error: str = "",
    ) -> None:
        """Reconcile a locally accepted post with the provider's final outcome."""
        status = _text(provider_status).upper()

        def write() -> None:
            with connect_database(self.db_path) as conn:
                if status == "ERROR":
                    conn.execute(
                        """UPDATE amplification_posts
                           SET status = 'failed', provider_status = 'ERROR', last_error = ?, provider_permalink = ''
                           WHERE id = ?""",
                        (_text(error)[:500], int(post_id)),
                    )
                elif status == "POSTED":
                    conn.execute(
                        """UPDATE amplification_posts
                           SET status = 'sent', provider_status = 'POSTED', provider_post_id = ?,
                               provider_permalink = ?, last_error = ''
                           WHERE id = ?""",
                        (_text(provider_post_id)[:200], _text(provider_permalink)[:1000], int(post_id)),
                    )
                else:
                    conn.execute(
                        "UPDATE amplification_posts SET provider_status = ? WHERE id = ?",
                        (status[:40], int(post_id)),
                    )
                conn.commit()
        _retry_locked(write)

    def publish_status(self) -> Dict[str, Any]:
        """Return queue counts and recent publishing attempts for operators."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            counts = {
                str(row["status"]): int(row["count"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS count FROM amplification_posts GROUP BY status"
                ).fetchall()
            }
            recent = [dict(row) for row in conn.execute(
                """SELECT id, episode_id, platform, status, attempts, last_error, created_at, sent_at,
                          provider, provider_status, provider_post_id, provider_permalink
                   FROM amplification_posts ORDER BY id DESC LIMIT 8"""
            ).fetchall()]
        return {"counts": counts, "recent": recent, "total": sum(counts.values())}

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
        facebook = (
            f"{summary}\n\n"
            f"{activity_line}\n\n"
            f"Listen here: {links.get('facebook') or 'Mirror Talk Podcast'}\n\n{hashtags}"
        )
        threads = (
            f"{title}{category_line}\n\n"
            f"{summary}\n\n"
            f"Listen: {links.get('threads') or 'Mirror Talk Podcast'}"
        )
        bluesky = (
            f"{title}{category_line}\n\n"
            f"{summary[:180]}\n\n"
            f"{links.get('bluesky') or 'Mirror Talk Podcast'}"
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
            "facebook": facebook.strip(),
            "threads": threads.strip(),
            "bluesky": bluesky.strip(),
            "newsletter": newsletter.strip(),
            "youtube": youtube.strip(),
            "guest_co_promotion": guest_kit.strip(),
        }

    def opportunities(
        self,
        *,
        limit: int = 8,
        dashboard: Optional[Dict[str, Any]] = None,
        public_base_url: str = "",
    ) -> Dict[str, Any]:
        """Return ranked, human-reviewable amplification opportunities."""
        dashboard = dashboard if dashboard is not None else self.insights.dashboard()
        click_performance = self.performance()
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
                platform: (
                    _redirect_link(public_base_url, episode_id=episode_id, platform=platform)
                    or _tracked_link(base_link, platform=platform, episode_id=episode_id)
                )
                for platform in (
                    "linkedin", "instagram", "x", "facebook", "threads", "bluesky",
                    "newsletter", "youtube", "guest",
                )
            }
            click_by_platform = click_performance["by_episode"].get(episode_id, {})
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
                "clicks": click_by_platform,
                "click_total": sum(click_by_platform.values()),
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
            "performance": click_performance,
            "best_platform": (
                click_performance["by_platform"][0]
                if click_performance.get("by_platform") else None
            ),
            "publishing_webhook_configured": self.publishing_webhook_configured(),
            "bundle_social_configured": self.bundle_social_configured(),
            "publishing_configured": self.autopublish_settings()["publishing_configured"],
            "autopublish": self.autopublish_settings(),
            "publish_status": self.publish_status(),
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
