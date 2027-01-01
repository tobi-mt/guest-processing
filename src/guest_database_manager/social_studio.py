"""Dedicated Social Studio: clip library, release-window scheduling, and publishing.

Media lives in Bundle.social; this database stores only metadata and Bundle upload
and post identifiers. Short clips are posted one per day from an episode's release
date through the following Monday, across the connected platforms.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from guest_database_manager.db_connection import connect_database
from guest_database_manager.scheduling_intelligence import (
    audience_profile,
    audience_timezone,
    choose_best_slot,
    release_window as shared_release_window,
    to_utc,
)
from guest_database_manager.social_text import clean_post_text, plain_line, refresh_public_links

DEFAULT_PUBLIC_BASE = "https://go.mirrortalkpodcast.com"


def _public_base() -> str:
    return os.environ.get("MIRROR_TALK_PUBLIC_URL", "").strip().rstrip("/") or DEFAULT_PUBLIC_BASE


LISTEN_FALLBACK = "https://mirrortalkpodcast.com/listen/"

ACTIVE_PLATFORMS = (
    "instagram", "tiktok", "youtube", "facebook", "threads", "linkedin", "bluesky", "x",
)
PLATFORM_LIMITS = {
    "instagram": 2200, "tiktok": 2200, "youtube": 5000, "facebook": 63206,
    "threads": 500, "linkedin": 3000, "bluesky": 300, "x": 280,
}
LINK_IN_BIO_PLATFORMS = {"instagram", "tiktok"}
# A clip can enter the daily queue up to the longest Short/Reel ceiling.
MAX_CLIP_SECONDS = 180.0
# Hard API ceilings per platform. Facebook Reels stops at 90 seconds.
PLATFORM_MAX_SECONDS = {
    "instagram": 180.0, "tiktok": 600.0, "youtube": 180.0, "facebook": 90.0,
    "threads": 300.0, "linkedin": 900.0, "bluesky": 180.0, "x": 140.0,
}
TRIM_SAFETY_SECONDS = 2.0
MIN_TRIM_SECONDS = 20.0


def trim_target(duration_seconds: float, platform: str) -> Optional[float]:
    """Seconds to cut for a platform, or None when the full clip fits."""
    limit = PLATFORM_MAX_SECONDS.get(platform)
    duration = float(duration_seconds or 0)
    if not limit or duration <= limit:
        return None
    return round(max(MIN_TRIM_SECONDS, limit - TRIM_SAFETY_SECONDS), 2)


class SocialStudioError(ValueError):
    """A clip or schedule request is not valid."""


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _hashtag(value: str) -> str:
    return "#" + "".join(character for character in str(value or "").title() if character.isalnum())


class SocialStudio:
    """Manage short clips and their daily platform posts."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    # ------------------------------------------------------------- clip library
    def import_clips(self, rows: Iterable[Dict[str, Any]], *, actor: str) -> Dict[str, Any]:
        imported = 0
        skipped = 0
        with connect_database(self.db_path) as conn:
            for row in rows:
                filename = _clean(row.get("source_filename"))
                topic = _clean(row.get("topic"))
                if not filename or not topic:
                    skipped += 1
                    continue
                duration = float(row.get("duration_seconds") or 0)
                if duration <= 0:
                    skipped += 1
                    continue
                episode_id = row.get("episode_id")
                if episode_id in (None, "") and _clean(row.get("guest_name")):
                    match = conn.execute(
                        """SELECT id FROM episodes WHERE lower(guest_name)=lower(?)
                           ORDER BY release_date DESC LIMIT 1""",
                        (_clean(row.get("guest_name")),),
                    ).fetchone()
                    episode_id = int(match[0]) if match else None
                conn.execute(
                    """INSERT INTO social_clips
                       (source_filename, initials, guest_name, episode_id, topic,
                        duration_seconds, width, height, size_bytes, bundle_upload_id,
                        status, last_error, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', CURRENT_TIMESTAMP)
                       ON CONFLICT(source_filename) DO UPDATE SET
                         initials=excluded.initials,
                         guest_name=excluded.guest_name,
                         episode_id=excluded.episode_id,
                         topic=excluded.topic,
                         duration_seconds=excluded.duration_seconds,
                         width=excluded.width,
                         height=excluded.height,
                         size_bytes=excluded.size_bytes,
                         bundle_upload_id=CASE
                           WHEN excluded.bundle_upload_id != '' THEN excluded.bundle_upload_id
                           ELSE social_clips.bundle_upload_id END,
                         status=CASE
                           WHEN excluded.bundle_upload_id != '' OR social_clips.bundle_upload_id != ''
                             THEN 'ready' ELSE social_clips.status END,
                         updated_at=CURRENT_TIMESTAMP""",
                    (
                        filename,
                        _clean(row.get("initials")).upper()[:8],
                        _clean(row.get("guest_name"))[:200],
                        int(episode_id) if episode_id not in (None, "") else None,
                        topic[:300],
                        duration,
                        int(row["width"]) if row.get("width") else None,
                        int(row["height"]) if row.get("height") else None,
                        int(row["size_bytes"]) if row.get("size_bytes") else None,
                        _clean(row.get("bundle_upload_id"))[:200],
                        "ready" if _clean(row.get("bundle_upload_id")) else "local",
                    ),
                )
                imported += 1
            conn.commit()
        return {"imported": imported, "skipped": skipped, "actor": actor}

    def get_clip(self, clip_id: int) -> Optional[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            row = conn.execute("SELECT * FROM social_clips WHERE id=?", (int(clip_id),)).fetchone()
        return dict(row) if row else None

    def library(self, *, limit: int = 300) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            clips = [dict(row) for row in conn.execute(
                """SELECT c.id, c.source_filename, c.initials, c.guest_name, c.episode_id,
                          c.topic, c.duration_seconds, c.width, c.height, c.size_bytes,
                          c.bundle_upload_id, c.status, c.last_error,
                          c.review_status, c.match_confidence, c.created_at,
                          e.published_title, e.episode_title, e.release_date,
                          (SELECT COUNT(*) FROM social_clip_posts p
                           WHERE p.clip_id = c.id AND p.status IN ('scheduled','sending')) AS scheduled_count,
                          (SELECT COUNT(*) FROM social_clip_posts p
                           WHERE p.clip_id = c.id AND p.status = 'scheduled'
                             AND p.last_error LIKE 'Holding %') AS held_count,
                          (SELECT COUNT(*) FROM social_clip_posts p
                           WHERE p.clip_id = c.id AND p.status = 'posted') AS posted_count,
                          (SELECT COUNT(*) FROM social_clip_posts p
                           WHERE p.clip_id = c.id AND p.status = 'failed') AS failed_count,
                          (SELECT MIN(p.scheduled_for) FROM social_clip_posts p
                           WHERE p.clip_id = c.id AND p.status IN ('scheduled','sending')
                             AND p.last_error NOT LIKE 'Holding %') AS next_post_at
                   FROM social_clips c
                   LEFT JOIN episodes e ON e.id = c.episode_id
                   ORDER BY CASE WHEN c.review_status='archive' THEN 1 ELSE 0 END,
                            c.guest_name COLLATE NOCASE, c.id
                   LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()]
            queue = [dict(row) for row in conn.execute(
                """SELECT p.id, p.clip_id, p.platform, p.status, p.scheduled_for, p.text,
                          p.provider_permalink, p.last_error, c.guest_name, c.topic,
                          c.duration_seconds
                   FROM social_clip_posts p
                   JOIN social_clips c ON c.id = p.clip_id
                   WHERE p.status IN ('scheduled','sending','posted','failed')
                   ORDER BY p.scheduled_for DESC, p.id DESC
                   LIMIT 200"""
            ).fetchall()]
            queue_ids = [int(post["id"]) for post in queue]
            deliveries: Dict[int, list[Dict[str, Any]]] = {}
            if queue_ids:
                placeholders = ",".join("?" for _ in queue_ids)
                for row in conn.execute(
                    f"""SELECT clip_post_id, account_id, account_label, status, error,
                               provider, provider_post_id, provider_permalink, attempts,
                               next_attempt_at
                        FROM social_clip_post_deliveries
                        WHERE clip_post_id IN ({placeholders})
                        ORDER BY id""",
                    queue_ids,
                ).fetchall():
                    deliveries.setdefault(int(row["clip_post_id"]), []).append(dict(row))
            for post in queue:
                post["deliveries"] = deliveries.get(int(post["id"]), [])
        by_guest: Dict[str, int] = {}
        for clip in clips:
            key = clip.get("guest_name") or clip.get("initials") or "Unassigned"
            by_guest[key] = by_guest.get(key, 0) + 1
        return {
            "clips": clips,
            "queue": queue,
            "guests": dict(sorted(by_guest.items())),
            "platforms": list(ACTIVE_PLATFORMS),
            "stats": {
                "clips": len(clips),
                "ready": sum(1 for clip in clips if clip["status"] == "ready"),
                "local": sum(1 for clip in clips if clip["status"] == "local"),
                "scheduled": sum(1 for post in queue if post["status"] == "scheduled"),
                "posted": sum(1 for post in queue if post["status"] == "posted"),
                "failed": sum(1 for post in queue if post["status"] == "failed"),
                "short_clips": sum(1 for clip in clips if float(clip["duration_seconds"] or 0) <= MAX_CLIP_SECONDS),
                "active": sum(1 for clip in clips if (clip.get("review_status") or "ok") == "ok"),
                "archived": sum(1 for clip in clips if (clip.get("review_status") or "ok") == "archive"),
            },
        }

    # --------------------------------------------------------------- captions
    def _episode_context(self, conn: Any, clip: Dict[str, Any]) -> Dict[str, Any]:
        episode_id = clip.get("episode_id")
        if not episode_id:
            return {}
        row = conn.execute(
            """SELECT id, guest_name, published_title, working_title, episode_title,
                      release_date, public_episode_url, show_notes_url, category
               FROM episodes WHERE id=?""",
            (int(episode_id),),
        ).fetchone()
        return dict(row) if row else {}

    def clip_drafts(self, clip: Dict[str, Any], *, variant: str = "") -> Dict[str, str]:
        guest = plain_line(clip.get("guest_name"))
        topic = plain_line(clip.get("topic")) or "A soulful conversation"
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            episode = self._episode_context(conn, clip)
        category = plain_line(episode.get("category"))
        episode_id = int(clip.get("episode_id") or 0)
        tags = ["#MirrorTalk", "#SoulfulConversations"]
        if category:
            tags.append(_hashtag(category))
        guest_line = f"with {guest}" if guest else "A Mirror Talk conversation"
        link = f"{_public_base()}/l/{episode_id}/{{platform}}" if episode_id else LISTEN_FALLBACK

        drafts: Dict[str, str] = {}
        for platform in PLATFORM_LIMITS:
            platform_tags = " ".join(tags[: (4 if platform in {"instagram", "tiktok"} else 3)])
            if platform in LINK_IN_BIO_PLATFORMS:
                cta = (
                    "Full conversation — link in bio."
                    if variant == "short_cta"
                    else "🎧 Listen to the full conversation — link in bio."
                )
                text = (
                    f"“{topic}”\n\n"
                    f"{guest_line}\n\n"
                    f"{cta}\n\n"
                    f"{platform_tags}"
                )
            elif platform == "youtube":
                text = (
                    f"{topic}\n\n"
                    f"{guest_line}. Watch the full conversation on Mirror Talk.\n\n"
                    f"Listen or watch: {link.format(platform='youtube')}\n\n"
                    "Mirror Talk: Soulful Conversations explores faith, resilience, purpose, "
                    "relationships, healing, and personal growth through honest, human conversations."
                )
            elif platform == "x":
                suffix = f" Listen: {link.format(platform='x')}"
                prefix = f"“{topic}” — {guest_line}." if guest else f"“{topic}”."
                room = max(24, PLATFORM_LIMITS["x"] - len(suffix))
                if len(prefix) > room:
                    prefix = prefix[: max(1, room - 1)].rstrip(" ,;:—-") + "…"
                text = prefix + suffix
            elif platform == "bluesky":
                suffix = f" {link.format(platform=platform)}"
                prefix = f"{topic} {guest_line}"
                text = (prefix[: max(0, PLATFORM_LIMITS[platform] - len(suffix))].rstrip() + suffix)
                text = (text[: max(0, 300 - 12)].rstrip() + " #MirrorTalk")[:300]
            else:
                text = (
                    f"“{topic}”\n\n"
                    f"{guest_line}\n\n"
                    f"Listen: {link.format(platform=platform)}\n\n"
                    f"{platform_tags}"
                )
            drafts[platform] = clean_post_text(text)[: PLATFORM_LIMITS[platform]].strip()
        drafts["youtube_title"] = plain_line(f"{topic} | {guest} | Mirror Talk")[:100]
        return drafts

    # -------------------------------------------------------------- scheduling
    @staticmethod
    def release_window(release_day: date) -> list[date]:
        """One post per day from release through the following Monday."""
        return shared_release_window(release_day)

    def schedule_clip(
        self,
        clip_id: int,
        *,
        platforms: Iterable[str],
        scheduled_for: datetime,
        actor: str,
        captions: Optional[Dict[str, str]] = None,
        allow_local_media: bool = False,
    ) -> Dict[str, Any]:
        requested = [platform for platform in platforms if platform in PLATFORM_LIMITS]
        if not requested:
            raise SocialStudioError("Choose at least one supported platform.")
        if scheduled_for.tzinfo is None:
            scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            clip = conn.execute("SELECT * FROM social_clips WHERE id=?", (int(clip_id),)).fetchone()
            if not clip:
                raise SocialStudioError("Clip not found.")
            clip = dict(clip)
            if not _clean(clip.get("bundle_upload_id")) and not allow_local_media:
                raise SocialStudioError("This clip has not been uploaded to Bundle.social yet.")
            created = []
            day_key = scheduled_for.strftime("%Y%m%d")
            for platform in requested:
                arm = (
                    "short_cta" if (int(clip_id) + len(platform)) % 2 == 0 else "long_cta"
                ) if platform in LINK_IN_BIO_PLATFORMS else "default"
                drafts = self.clip_drafts(clip, variant=arm)
                text = clean_post_text((captions or {}).get(platform)) or drafts.get(platform, "")
                if not text:
                    continue
                key = f"clip:{clip_id}:{platform}:{day_key}"
                # A cancelled post may still hold this slot key; release it first.
                conn.execute(
                    """UPDATE social_clip_posts
                       SET idempotency_key = idempotency_key || ':cancelled:' || id
                       WHERE idempotency_key = ? AND status = 'cancelled'""",
                    (key,),
                )
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO social_clip_posts
                       (clip_id, platform, text, scheduled_for, status, idempotency_key,
                        trim_to_seconds, experiment_arm)
                       VALUES (?, ?, ?, ?, 'scheduled', ?, ?, ?)""",
                    (int(clip_id), platform, text[: PLATFORM_LIMITS.get(platform, 2200)],
                     scheduled_for.isoformat(), key,
                     trim_target(float(clip.get("duration_seconds") or 0), platform), arm),
                )
                if cursor.rowcount:
                    created.append({"id": cursor.lastrowid, "platform": platform, "scheduled_for": scheduled_for.isoformat()})
            conn.execute(
                """UPDATE social_clips SET scheduled_count=(
                       SELECT COUNT(*) FROM social_clip_posts
                       WHERE clip_id=? AND status IN ('scheduled','sending','posted')) WHERE id=?""",
                (int(clip_id), int(clip_id)),
            )
            conn.commit()
        return {"clip_id": int(clip_id), "created": created, "requested": requested, "actor": actor}

    def schedule_release_window(
        self,
        *,
        guest_name: str,
        platforms: Iterable[str],
        start_date: Optional[date] = None,
        actor: str,
    ) -> Dict[str, Any]:
        """Assign the guest's next short clips one per day through the following Monday.

        Each platform gets its own confidence-aware best local hour from the
        shared scheduling model, converted to UTC. This is the same model used
        by automatic clip intake, so manual booking cannot silently bypass
        learned timing.
        """
        requested = [str(platform).strip().lower() for platform in platforms]
        requested = [platform for platform in dict.fromkeys(requested) if platform in PLATFORM_LIMITS]
        if not requested:
            raise SocialStudioError("Choose at least one supported platform.")
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            episode = conn.execute(
                """SELECT id, guest_name, release_date FROM episodes
                   WHERE lower(guest_name)=lower(?) ORDER BY release_date DESC LIMIT 1""",
                (_clean(guest_name),),
            ).fetchone()
            if not episode:
                raise SocialStudioError("No episode found for this guest.")
            release_day = start_date or date.fromisoformat(str(episode["release_date"])[:10])
            window = self.release_window(release_day)
            clips = [dict(row) for row in conn.execute(
                """SELECT * FROM social_clips
                   WHERE episode_id=? AND duration_seconds <= ? AND bundle_upload_id != ''
                     AND id NOT IN (SELECT clip_id FROM social_clip_posts WHERE status IN ('scheduled','sending'))
                   ORDER BY id LIMIT ?""",
                (int(episode["id"]), MAX_CLIP_SECONDS, len(window)),
            ).fetchall()]
            plan: list[tuple[Dict[str, Any], date, str, datetime, Dict[str, Any]]] = []
            profile = audience_profile(conn)
            local_tz = audience_timezone(conn)
            for clip, post_day in zip(clips, window):
                same_day = int(conn.execute(
                    """SELECT COUNT(DISTINCT p.clip_id) FROM social_clip_posts p
                       JOIN social_clips c ON c.id = p.clip_id
                       WHERE lower(c.guest_name)=lower(?)
                         AND substr(p.scheduled_for, 1, 10)=?
                         AND p.status IN ('scheduled', 'sending', 'posted')""",
                    (str(episode["guest_name"]), post_day.isoformat()),
                ).fetchone()[0] or 0)
                for index, platform in enumerate(requested):
                    slot = choose_best_slot(conn, platform, post_day)
                    hour = (int(slot["hour"]) + 6 * same_day) % 24
                    moment = to_utc(post_day, hour, offset_minutes=index * 7, tz=local_tz)
                    plan.append((clip, post_day, platform, moment, slot))
        if not clips:
            raise SocialStudioError("No unscheduled short clips are ready for this guest.")
        created_by_clip: Dict[int, Dict[str, Any]] = {}
        timing_plan: list[Dict[str, Any]] = []
        for clip, post_day, platform, moment, slot in plan:
            result = self.schedule_clip(
                int(clip["id"]), platforms=[platform], scheduled_for=moment, actor=actor
            )
            entry = created_by_clip.setdefault(
                int(clip["id"]),
                {"clip_id": int(clip["id"]), "date": post_day.isoformat(), "posts": []},
            )
            entry["posts"].extend(result.get("created") or [])
            timing_plan.append({
                "clip_id": int(clip["id"]),
                "date": post_day.isoformat(),
                "platform": platform,
                "scheduled_for": moment.isoformat(),
                "local_hour": int(slot["hour"]),
                "source": slot["source"],
                "confidence": slot["confidence"],
                "samples": int(slot.get("samples") or 0),
            })
        created = list(created_by_clip.values())
        return {
            "guest": episode["guest_name"],
            "release_date": release_day.isoformat(),
            "window": [day.isoformat() for day in window],
            "clips_scheduled": len(created),
            "created": created,
            "timing_plan": timing_plan,
            "audience_profile": profile,
            "audience_timezone": str(local_tz),
            "actor": actor,
        }

    def retime_pending_slots(
        self,
        *,
        only_after: Optional[datetime] = None,
        limit: int = 500,
    ) -> Dict[str, Any]:
        """Re-align future scheduled posts to the current learned/prior slot model."""
        now = datetime.now(timezone.utc)
        threshold = only_after or (now + timedelta(minutes=10))
        if threshold.tzinfo is None:
            threshold = threshold.replace(tzinfo=timezone.utc)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            profile = audience_profile(conn)
            local_tz = audience_timezone(conn)
            rows = [dict(row) for row in conn.execute(
                """SELECT p.id, p.clip_id, p.platform, p.scheduled_for, c.guest_name
                   FROM social_clip_posts p
                   JOIN social_clips c ON c.id = p.clip_id
                   WHERE p.status='scheduled' AND p.scheduled_for > ?
                   ORDER BY p.id LIMIT ?""",
                (threshold.astimezone(timezone.utc).isoformat(), max(1, int(limit))),
            ).fetchall()]
            groups: Dict[tuple[int, str], list[Dict[str, Any]]] = {}
            for row in rows:
                scheduled_at = str(row.get("scheduled_for") or "")
                try:
                    local_posted = datetime.fromisoformat(scheduled_at).astimezone(local_tz)
                    day_key = local_posted.date().isoformat()
                except ValueError:
                    day_key = scheduled_at[:10]
                groups.setdefault((int(row["clip_id"]), day_key), []).append(row)
            updated = []
            for (clip_id, day_text), group in groups.items():
                try:
                    post_day = date.fromisoformat(day_text)
                except ValueError:
                    continue
                platform_order = list(PLATFORM_LIMITS)
                group.sort(key=lambda item: (
                    platform_order.index(str(item["platform"]))
                    if str(item["platform"]) in platform_order else len(platform_order),
                    int(item["id"]),
                ))
                for index, row in enumerate(group):
                    platform = str(row["platform"]).lower()
                    if platform not in PLATFORM_LIMITS:
                        continue
                    slot = choose_best_slot(conn, platform, post_day)
                    moment = to_utc(
                        post_day, int(slot["hour"]), offset_minutes=index * 7, tz=local_tz
                    )
                    if moment <= now + timedelta(minutes=5):
                        continue
                    current_text = str(row.get("scheduled_for") or "")
                    try:
                        current = datetime.fromisoformat(current_text)
                        if current.tzinfo is None:
                            current = current.replace(tzinfo=timezone.utc)
                    except ValueError:
                        current = None
                    if current is not None and abs((moment - current.astimezone(timezone.utc)).total_seconds()) < 60:
                        continue
                    conn.execute(
                        "UPDATE social_clip_posts SET scheduled_for=? WHERE id=? AND status='scheduled'",
                        (moment.isoformat(), int(row["id"])),
                    )
                    updated.append({
                        "id": int(row["id"]),
                        "clip_id": clip_id,
                        "platform": platform,
                        "from": current_text,
                        "to": moment.isoformat(),
                        "source": slot["source"],
                        "confidence": slot["confidence"],
                    })
            conn.commit()
        return {
            "checked": len(rows),
            "updated": len(updated),
            "changes": updated[:100],
            "timezone": str(local_tz),
            "audience_profile": profile,
        }

    # --------------------------------------------------------------- publishing
    def claim_due_posts(self, *, limit: int = 20) -> list[Dict[str, Any]]:
        # Never publish a stale backlog in one burst: overdue scheduled posts are
        # moved to fresh estimated slots before due posts are claimed.
        self.reschedule_missed_posts()
        now = datetime.now(timezone.utc).isoformat()
        claimed: list[Dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT p.*, c.bundle_upload_id, c.guest_name, c.topic,
                          c.duration_seconds, c.episode_id
                   FROM social_clip_posts p
                   JOIN social_clips c ON c.id = p.clip_id
                   WHERE p.status='scheduled' AND p.scheduled_for <= ?
                     AND (p.next_attempt_at IS NULL OR p.next_attempt_at <= ?)
                   ORDER BY p.scheduled_for, p.id LIMIT ?""",
                (now, now, max(1, int(limit))),
            ).fetchall()
            for row in rows:
                cursor = conn.execute(
                    """UPDATE social_clip_posts
                       SET status='sending', attempts=attempts+1,
                           next_attempt_at=datetime('now', '+15 minutes')
                       WHERE id=? AND status='scheduled'""",
                    (int(row["id"]),),
                )
                if cursor.rowcount:
                    claimed.append(dict(row))
            conn.commit()
        return claimed

    def recover_stale_sending_posts(self, *, limit: int = 50) -> int:
        """Requeue clip posts whose worker lease expired without a confirmed result."""
        recovered = 0
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT id, attempts FROM social_clip_posts
                   WHERE status='sending'
                     AND (next_attempt_at IS NULL
                          OR datetime(next_attempt_at) <= CURRENT_TIMESTAMP)
                   ORDER BY id LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
            for row in rows:
                attempts = int(row["attempts"] or 0)
                if attempts >= 3:
                    conn.execute(
                        """UPDATE social_clip_posts
                           SET status='failed', next_attempt_at=NULL,
                               last_error='Publishing was interrupted before the provider confirmed the result. Requeue this post after checking the channel.'
                           WHERE id=? AND status='sending'""",
                        (int(row["id"]),),
                    )
                else:
                    conn.execute(
                        """UPDATE social_clip_posts
                           SET status='scheduled', next_attempt_at=CURRENT_TIMESTAMP,
                               last_error='Publishing was interrupted; retrying safely.'
                           WHERE id=? AND status='sending'""",
                        (int(row["id"]),),
                    )
                recovered += 1
            conn.commit()
        return recovered

    def staging_needs(self, *, within_hours: int = 36) -> list[Dict[str, Any]]:
        """Scheduled posts close enough to need media staged before publishing."""
        cutoff = (datetime.now(timezone.utc) + timedelta(hours=max(1, int(within_hours)))).isoformat()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT p.id AS post_id, p.platform, p.scheduled_for, p.trim_to_seconds,
                          c.id AS clip_id, c.source_filename, c.source_path, c.duration_seconds
                   FROM social_clip_posts p
                   JOIN social_clips c ON c.id = p.clip_id
                   WHERE p.status='scheduled' AND p.scheduled_for <= ?
                   ORDER BY p.scheduled_for, p.id""",
                (cutoff,),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_handed_off(self, post_id: int, *, reference: str = "") -> None:
        """Park a post that an external publisher accepted, without reposting it."""
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_clip_posts
                   SET status='handed_off',
                       handed_off_at=CURRENT_TIMESTAMP,
                       provider_post_id=?,
                       last_error=''
                   WHERE id=?""",
                (_clean(reference)[:200], int(post_id)),
            )
            conn.commit()

    def completed_clips(self) -> list[Dict[str, Any]]:
        """Active clips whose posts have all been published or handed off."""
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT c.id, c.source_filename
                   FROM social_clips c
                   WHERE c.review_status = 'ok'
                     AND EXISTS (
                       SELECT 1 FROM social_clip_posts p
                       WHERE p.clip_id = c.id AND p.status IN ('posted', 'handed_off')
                     )
                     AND NOT EXISTS (
                       SELECT 1 FROM social_clip_posts p
                       WHERE p.clip_id = c.id
                         AND p.status NOT IN ('posted', 'handed_off', 'cancelled')
                     )
                   ORDER BY c.id"""
            ).fetchall()
        return [dict(row) for row in rows]

    def posts_needing_metrics(self, *, limit: int = 10) -> list[Dict[str, Any]]:
        """Posted clips within the 14-day measurement window needing a fresh read.

        Unlearned posts go first so new timing evidence is never starved by
        daily refreshes of already-measured posts.
        """
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT p.id, p.platform, p.provider, p.provider_post_id, p.sent_at, p.experiment_arm,
                          p.metric_score, p.metrics_at, p.metrics_attempted_at,
                          p.metrics_retry_at, p.metrics_error, p.slot_learned_at,
                          c.guest_name, c.topic
                   FROM social_clip_posts p
                   JOIN social_clips c ON c.id = p.clip_id
                   WHERE p.status='posted'
                     AND p.provider_post_id != ''
                     AND p.sent_at IS NOT NULL
                     AND p.sent_at <= datetime('now', '-6 hours')
                     AND p.sent_at >= datetime('now', '-14 days')
                     AND (p.metrics_retry_at IS NULL
                          OR datetime(p.metrics_retry_at) <= CURRENT_TIMESTAMP)
                     AND (
                           p.metrics_at IS NULL
                           OR p.metrics_at <= datetime('now', '-1 day')
                           OR p.metrics_error != ''
                     )
                   ORDER BY CASE WHEN p.slot_learned_at IS NULL THEN 0 ELSE 1 END,
                            COALESCE(p.metrics_attempted_at, '1970-01-01 00:00:00'),
                            p.sent_at
                   LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_slot_learned(self, post_id: int) -> None:
        """Record that a post's one independent timing observation was captured."""
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_clip_posts
                   SET slot_learned_at = COALESCE(slot_learned_at, CURRENT_TIMESTAMP)
                   WHERE id=?""",
                (int(post_id),),
            )
            conn.commit()

    def record_metrics(
        self, post_id: int, *, likes: int, reposts: int, replies: int, score: float
    ) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_clip_posts
                   SET metric_likes=?, metric_reposts=?, metric_replies=?,
                       metric_score=?, metrics_at=CURRENT_TIMESTAMP,
                       metrics_attempted_at=CURRENT_TIMESTAMP,
                       metrics_retry_at=NULL, metrics_error=''
                   WHERE id=?""",
                (int(likes), int(reposts), int(replies), round(float(score), 4), int(post_id)),
            )
            conn.commit()

    def mark_metrics_attempt(
        self, post_id: int, *, error: str = "", retry_minutes: int = 15
    ) -> None:
        """Record a metrics refresh attempt and schedule the next one without starving peers."""
        minutes = max(1, int(retry_minutes))
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_clip_posts
                   SET metrics_attempted_at=CURRENT_TIMESTAMP,
                       metrics_error=?,
                       metrics_retry_at=datetime('now', ?)
                   WHERE id=?""",
                (str(error or "").strip()[:500], f"+{minutes} minutes", int(post_id)),
            )
            conn.commit()

    def clip_has_pending_posts(self, clip_id: int) -> bool:
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                """SELECT COUNT(*) FROM social_clip_posts
                   WHERE clip_id=? AND status IN ('scheduled', 'sending')""",
                (int(clip_id),),
            ).fetchone()
        return bool(row and row[0])

    def mark_posted(
        self, post_id: int, *, provider_post_id: str = "",
        provider_permalink: str = "", provider: str = "",
    ) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_clip_posts
                   SET status='posted', sent_at=CURRENT_TIMESTAMP, next_attempt_at=NULL,
                       last_error='',
                       provider_post_id=?, provider_permalink=?, provider=CASE
                         WHEN ? != '' THEN ? ELSE provider END
                   WHERE id=?""",
                (
                    _clean(provider_post_id)[:200], _clean(provider_permalink)[:1000],
                    _clean(provider)[:80], _clean(provider)[:80], int(post_id),
                ),
            )
            conn.commit()

    def mark_failed(
        self, post_id: int, *, error: str, terminal: bool = False, attempts: int = 1
    ) -> None:
        next_attempt = (
            datetime.now(timezone.utc) + timedelta(minutes=15 * max(1, int(attempts)))
        ).isoformat()
        with connect_database(self.db_path) as conn:
            conn.execute(
                "UPDATE social_clip_posts SET status=?, last_error=?, next_attempt_at=? WHERE id=?",
                (
                    "failed" if terminal else "scheduled",
                    _clean(error)[:500],
                    next_attempt,
                    int(post_id),
                ),
            )
            conn.commit()

    def record_post_deliveries(self, post_id: int, deliveries: list[Dict[str, Any]]) -> None:
        """Persist per-account clip delivery outcomes so partial failures retry safely."""
        if not deliveries:
            return
        with connect_database(self.db_path) as conn:
            for item in deliveries:
                account_id = item.get("account_id")
                attempts = int(item.get("attempts") or 0)
                next_attempt = item.get("next_attempt_at")
                if next_attempt is None and item.get("status") == "failed" and attempts < 3:
                    next_attempt = (
                        datetime.now(timezone.utc) + timedelta(minutes=15 * max(1, attempts))
                    ).replace(microsecond=0).isoformat()
                conn.execute(
                    """INSERT INTO social_clip_post_deliveries
                       (clip_post_id, account_id, platform, account_label, provider,
                        provider_post_id, provider_permalink, status, error, attempts,
                        next_attempt_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                       ON CONFLICT(clip_post_id, account_id) DO UPDATE SET
                         platform=excluded.platform,
                         account_label=excluded.account_label,
                         provider=excluded.provider,
                         provider_post_id=excluded.provider_post_id,
                         provider_permalink=CASE
                           WHEN excluded.provider_permalink != '' THEN excluded.provider_permalink
                           ELSE social_clip_post_deliveries.provider_permalink END,
                         status=excluded.status,
                         error=excluded.error,
                         attempts=excluded.attempts,
                         next_attempt_at=excluded.next_attempt_at,
                         updated_at=CURRENT_TIMESTAMP""",
                    (
                        int(post_id),
                        int(account_id) if account_id is not None else None,
                        _clean(item.get("platform"))[:40],
                        _clean(item.get("account_label"))[:120],
                        _clean(item.get("provider"))[:80],
                        _clean(item.get("provider_post_id"))[:200],
                        _clean(item.get("provider_permalink"))[:1000],
                        _clean(item.get("status"))[:20] or "posted",
                        _clean(item.get("error"))[:500],
                        attempts,
                        next_attempt,
                    ),
                )
            conn.commit()

    def list_post_deliveries(self, post_id: int) -> list[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT * FROM social_clip_post_deliveries
                   WHERE clip_post_id = ? ORDER BY id""",
                (int(post_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    def due_failed_deliveries(self, *, limit: int = 10) -> list[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT d.*, p.clip_id, p.platform AS post_platform,
                          p.text AS post_text, p.status AS post_status
                   FROM social_clip_post_deliveries d
                   JOIN social_clip_posts p ON p.id = d.clip_post_id
                   WHERE d.status = 'failed'
                     AND d.attempts < 3
                     AND p.status = 'posted'
                     AND (d.next_attempt_at IS NULL
                          OR datetime(d.next_attempt_at) <= CURRENT_TIMESTAMP)
                   ORDER BY d.id LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def retry_delivery(self, post_id: int, *, account_id: Optional[int] = None) -> Dict[str, Any]:
        """Make failed per-account clip deliveries due for the worker again."""
        with connect_database(self.db_path) as conn:
            params: list[Any] = [int(post_id)]
            sql = """UPDATE social_clip_post_deliveries
                     SET attempts=0, next_attempt_at=CURRENT_TIMESTAMP, error='',
                         updated_at=CURRENT_TIMESTAMP
                     WHERE clip_post_id=? AND status='failed'"""
            if account_id is not None:
                sql += " AND account_id=?"
                params.append(int(account_id))
            cursor = conn.execute(sql, params)
            conn.commit()
            return {"post_id": int(post_id), "queued": int(cursor.rowcount or 0)}

    def record_delivery_metrics(self, post_id: int, rows: list[Dict[str, Any]]) -> None:
        """Persist per-account clip engagement snapshots for learning and reporting."""
        if not rows:
            return
        captured_date = datetime.now(timezone.utc).date().isoformat()
        with connect_database(self.db_path) as conn:
            for item in rows:
                conn.execute(
                    """INSERT INTO social_clip_delivery_metrics
                       (clip_post_id, delivery_id, platform, account_id, account_label,
                        provider, provider_post_id, captured_date, impressions, views,
                        likes, comments, shares, saves, score, raw_json, source, error,
                        captured_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                       ON CONFLICT(clip_post_id, account_id, captured_date) DO UPDATE SET
                         delivery_id=excluded.delivery_id,
                         platform=excluded.platform,
                         account_label=excluded.account_label,
                         provider=excluded.provider,
                         provider_post_id=excluded.provider_post_id,
                         impressions=excluded.impressions,
                         views=excluded.views,
                         likes=excluded.likes,
                         comments=excluded.comments,
                         shares=excluded.shares,
                         saves=excluded.saves,
                         score=excluded.score,
                         raw_json=excluded.raw_json,
                         source=excluded.source,
                         error=excluded.error,
                         captured_at=CURRENT_TIMESTAMP""",
                    (
                        int(post_id),
                        int(item["delivery_id"]) if item.get("delivery_id") is not None else None,
                        _clean(item.get("platform"))[:40],
                        int(item.get("account_id") or 0),
                        _clean(item.get("account_label"))[:120],
                        _clean(item.get("provider"))[:80],
                        _clean(item.get("provider_post_id"))[:200],
                        str(item.get("captured_date") or captured_date)[:10],
                        item.get("impressions"),
                        item.get("views"),
                        item.get("likes"),
                        item.get("comments"),
                        item.get("shares"),
                        item.get("saves"),
                        float(item.get("score") if item.get("score") is not None else 0.2),
                        json.dumps(item.get("raw") or {}, ensure_ascii=False)[:4000],
                        _clean(item.get("source"))[:80],
                        _clean(item.get("error"))[:500],
                    ),
                )
            conn.commit()

    def finish_delivery(
        self,
        delivery_id: int,
        *,
        status: str,
        error: str = "",
        attempts: int = 0,
        next_attempt_at: Optional[str] = None,
        provider: str = "",
        provider_post_id: str = "",
        provider_permalink: str = "",
    ) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_clip_post_deliveries
                   SET status = ?, error = ?, attempts = ?, next_attempt_at = ?,
                       provider = CASE WHEN ? != '' THEN ? ELSE provider END,
                       provider_post_id = CASE WHEN ? != '' THEN ? ELSE provider_post_id END,
                       provider_permalink = CASE WHEN ? != '' THEN ? ELSE provider_permalink END,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (
                    _clean(status)[:20] or "failed",
                    _clean(error)[:500],
                    int(attempts),
                    next_attempt_at,
                    _clean(provider)[:80], _clean(provider)[:80],
                    _clean(provider_post_id)[:200], _clean(provider_post_id)[:200],
                    _clean(provider_permalink)[:1000], _clean(provider_permalink)[:1000],
                    int(delivery_id),
                ),
            )
            conn.commit()

    def hold_post(self, post_id: int, *, error: str, retry_minutes: int = 60) -> None:
        """Return a claimed post to the queue without burning retry attempts."""
        next_attempt = (
            datetime.now(timezone.utc) + timedelta(minutes=max(1, int(retry_minutes)))
        ).replace(microsecond=0).isoformat()
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_clip_posts
                   SET status='scheduled',
                       attempts=CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END,
                       last_error=?, next_attempt_at=?
                   WHERE id=? AND status='sending'""",
                (_clean(error)[:500], next_attempt, int(post_id)),
            )
            conn.commit()

    def _reschedule_clip_post_rows(
        self,
        conn: Any,
        rows: list[Dict[str, Any]],
        *,
        now: datetime,
        threshold: datetime,
        force_place: bool = False,
        key_tag: str = "rescheduled",
        audit_event: str = "",
        audit_reason: str = "",
        actor: str = "autonomous-release",
    ) -> int:
        """Place missed/held posts on open learned slots without displacing work."""
        if not rows:
            return 0
        local_tz = audience_timezone(conn)
        candidate_ids = {int(row["id"]) for row in rows}
        occupied: set[tuple[str, str]] = set()
        for row in conn.execute(
            """SELECT id, platform, scheduled_for FROM social_clip_posts
               WHERE status IN ('scheduled', 'sending')
                 AND scheduled_for IS NOT NULL"""
        ).fetchall():
            if int(row["id"]) in candidate_ids:
                continue
            try:
                moment = datetime.fromisoformat(
                    str(row["scheduled_for"]).replace("Z", "+00:00")
                )
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                occupied.add((
                    str(row["platform"] or "").lower(),
                    moment.astimezone(local_tz).date().isoformat(),
                ))
            except (TypeError, ValueError):
                continue

        scheduled_times: Dict[int, Optional[datetime]] = {}
        for row in rows:
            raw = str(row.get("scheduled_for") or "")
            try:
                moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                scheduled_times[int(row["id"])] = moment.astimezone(timezone.utc)
            except (TypeError, ValueError):
                scheduled_times[int(row["id"])] = None
        ordered = sorted(
            rows,
            key=lambda item: (
                scheduled_times[int(item["id"])] or datetime.min.replace(tzinfo=timezone.utc),
                int(item["id"]),
            ),
        )
        for row in ordered:
            moment = scheduled_times[int(row["id"])]
            if moment is None or (moment > threshold and not force_place):
                platform = str(row.get("platform") or "").lower()
                occupied.add((platform, moment.astimezone(local_tz).date().isoformat()))

        placed = 0
        for row in ordered:
            post_id = int(row["id"])
            platform = str(row.get("platform") or "").lower()
            original = scheduled_times[post_id]
            if (
                not force_place
                and (original is None or original > threshold)
            ):
                cursor = conn.execute(
                    """UPDATE social_clip_posts
                       SET next_attempt_at=NULL, last_error=''
                       WHERE id=? AND status='scheduled'""",
                    (post_id,),
                )
                placed += int(cursor.rowcount or 0)
                continue
            day = now.astimezone(local_tz).date()
            slot: Optional[Dict[str, Any]] = None
            moment: Optional[datetime] = None
            for _ in range(60):
                if (platform, day.isoformat()) in occupied:
                    day += timedelta(days=1)
                    continue
                candidate_slot = choose_best_slot(conn, platform, day)
                candidate_moment = to_utc(
                    day, int(candidate_slot["hour"]),
                    offset_minutes=7, tz=local_tz,
                )
                if candidate_moment > threshold:
                    slot = candidate_slot
                    moment = candidate_moment
                    break
                day += timedelta(days=1)
            if slot is None or moment is None:
                continue
            key = (
                f"clip:{int(row['clip_id'])}:{platform}:"
                f"{moment.astimezone(local_tz).strftime('%Y%m%d')}:"
                f"{key_tag}:{post_id}"
            )
            cursor = conn.execute(
                """UPDATE social_clip_posts
                   SET scheduled_for=?, idempotency_key=?, attempts=0,
                       next_attempt_at=NULL, last_error=''
                   WHERE id=? AND status='scheduled'""",
                (moment.isoformat(), key, post_id),
            )
            if not cursor.rowcount:
                continue
            occupied.add((platform, day.isoformat()))
            placed += 1
            if audit_event:
                after = {
                    "status": "scheduled",
                    "from": original.isoformat() if original is not None else "",
                    "to": moment.isoformat(),
                    "scheduled_for": moment.isoformat(),
                    "slot_source": str(slot.get("source") or ""),
                    "slot_confidence": slot.get("confidence"),
                }
                conn.execute(
                    """INSERT INTO audit_events
                       (entity_type, entity_id, event_type, actor, source, reason,
                        before_json, after_json)
                       VALUES ('social_clip_post', ?, ?, ?, 'social_studio', ?, ?, ?)""",
                    (
                        str(post_id), audit_event,
                        str(actor or "autonomous-release")[:120],
                        audit_reason[:500],
                        json.dumps(row, ensure_ascii=False, sort_keys=True, default=str),
                        json.dumps(after, ensure_ascii=False, sort_keys=True, default=str),
                    ),
                )
        return placed

    def release_holds(
        self,
        platform: str,
        *,
        actor: str = "autonomous-release",
    ) -> int:
        """Release held posts when access returns, rescheduling missed slots.

        Future holds keep their planned estimated slot. Holds whose original
        slot has already passed are moved to the next open day at that
        platform's current learned/prior posting hour instead of publishing
        immediately in a burst. Existing scheduled posts are never displaced,
        and each platform keeps at most one rescheduled post per local day.
        """
        platform = _clean(platform).lower()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                """SELECT * FROM social_clip_posts
                   WHERE platform=? AND status='scheduled'
                     AND last_error LIKE 'Holding %'
                   ORDER BY scheduled_for, id""",
                (platform,),
            ).fetchall()]
            placed = self._reschedule_clip_post_rows(
                conn, rows, now=now, threshold=now + timedelta(minutes=10),
                key_tag="held-rescheduled",
                audit_event="hold_rescheduled",
                audit_reason="Platform access returned; rescheduled to the next available estimated slot.",
                actor=actor,
            )
            conn.commit()
            return placed

    def reschedule_missed_posts(
        self,
        *,
        grace_minutes: int = 10,
        limit: int = 500,
        actor: str = "autonomous-missed",
    ) -> int:
        """Move every overdue scheduled clip post to its next open learned slot.

        Posts due within the worker's normal cadence are left alone so they can
        publish on time. Anything older than the grace window was missed (worker
        outage, rate limit, stale schedule) and is spread into future estimated
        slots one per platform per day instead of publishing in a burst.
        """
        now = datetime.now(timezone.utc).replace(microsecond=0)
        cutoff = (now - timedelta(minutes=max(1, int(grace_minutes)))).isoformat()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                """SELECT * FROM social_clip_posts
                   WHERE status='scheduled'
                     AND COALESCE(last_error, '') NOT LIKE 'Holding %'
                     AND scheduled_for <= ?
                   ORDER BY scheduled_for, id
                   LIMIT ?""",
                (cutoff, max(1, int(limit))),
            ).fetchall()]
            placed = self._reschedule_clip_post_rows(
                conn, rows, now=now, threshold=now + timedelta(minutes=10),
                key_tag="missed-rescheduled",
                audit_event="missed_rescheduled",
                audit_reason="Original posting slot passed while publishing was unavailable; rescheduled to the next available estimated slot.",
                actor=actor,
            )
            conn.commit()
            return placed

    def requeue_failed_posts(
        self,
        *,
        actor: str,
        post_ids: Optional[list[int]] = None,
        platforms: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        """Requeue failed clip posts safely, dedupe duplicates, and reschedule future slots.

        A failed platform group keeps one canonical post, cancels duplicate failed
        attempts, and moves the canonical row to the next available day for that
        platform using the shared learned slot model. Existing scheduled posts
        are never displaced, so a reconnected channel does not receive a burst.
        """
        selected_ids = {int(value) for value in (post_ids or []) if str(value).strip().isdigit()}
        selected_platforms = {
            _clean(value).lower() for value in (platforms or []) if _clean(value)
        }
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                "SELECT * FROM social_clip_posts WHERE status='failed' ORDER BY scheduled_for, id"
            ).fetchall()]
            if selected_ids:
                rows = [row for row in rows if int(row["id"]) in selected_ids]
            if selected_platforms:
                rows = [
                    row for row in rows
                    if str(row.get("platform") or "").lower() in selected_platforms
                ]
            if not rows:
                return {
                    "requeued": [], "cancelled": [],
                    "counts": {"requeued": 0, "cancelled": 0, "skipped": 0},
                }
            active_pairs = {
                (int(row["clip_id"]), str(row["platform"] or "").lower())
                for row in conn.execute(
                    """SELECT clip_id, platform FROM social_clip_posts
                       WHERE status IN ('scheduled', 'sending', 'posted')"""
                ).fetchall()
            }
            grouped: Dict[tuple[int, str], list[Dict[str, Any]]] = {}
            for row in rows:
                pair = (int(row["clip_id"]), str(row.get("platform") or "").lower())
                grouped.setdefault(pair, []).append(row)
            requeued: list[Dict[str, Any]] = []
            cancelled: list[Dict[str, Any]] = []
            skipped: list[Dict[str, Any]] = []
            affected_clips: set[int] = set()

            def audit(row: Dict[str, Any], event_type: str, reason: str, after: Dict[str, Any]) -> None:
                conn.execute(
                    """INSERT INTO audit_events
                       (entity_type, entity_id, event_type, actor, source, reason, before_json, after_json)
                       VALUES ('social_clip_post', ?, ?, ?, 'social_studio', ?, ?, ?)""",
                    (
                        str(int(row["id"])), str(event_type), str(actor or "operator")[:120],
                        str(reason)[:500],
                        json.dumps(row, ensure_ascii=False, sort_keys=True, default=str),
                        json.dumps(after, ensure_ascii=False, sort_keys=True, default=str),
                    ),
                )

            def cancel(row: Dict[str, Any], reason: str) -> None:
                edited = conn.execute(
                    """UPDATE social_clip_posts
                       SET status='cancelled', next_attempt_at=NULL, last_error=?
                       WHERE id=? AND status='failed'""",
                    (_clean(reason)[:500], int(row["id"])),
                )
                if edited.rowcount:
                    cancelled.append({
                        "id": int(row["id"]), "clip_id": int(row["clip_id"]),
                        "platform": str(row["platform"]), "reason": reason,
                    })
                    audit(row, "cancelled_duplicate", reason, {"status": "cancelled"})
                    affected_clips.add(int(row["clip_id"]))

            platform_candidates: Dict[str, list[Dict[str, Any]]] = {}
            for pair, group in grouped.items():
                group.sort(key=lambda row: (str(row.get("scheduled_for") or ""), int(row["id"])))
                canonical = group[-1]
                if pair in active_pairs:
                    for row in group:
                        cancel(
                            row,
                            "Superseded: this clip already has a scheduled or published post on this platform.",
                        )
                    continue
                for row in group[:-1]:
                    cancel(
                        row,
                        f"Duplicate failed attempt; superseded by requeued post #{int(canonical['id'])}.",
                    )
                platform_candidates.setdefault(pair[1], []).append(canonical)

            local_tz = audience_timezone(conn)
            now = datetime.now(timezone.utc)
            today_local = now.astimezone(local_tz).date()
            occupied: set[tuple[str, str]] = set()
            for row in conn.execute(
                """SELECT platform, scheduled_for FROM social_clip_posts
                   WHERE status IN ('scheduled', 'sending') AND scheduled_for IS NOT NULL"""
            ).fetchall():
                try:
                    moment = datetime.fromisoformat(str(row["scheduled_for"]).replace("Z", "+00:00"))
                    if moment.tzinfo is None:
                        moment = moment.replace(tzinfo=timezone.utc)
                    occupied.add((
                        str(row["platform"] or "").lower(),
                        moment.astimezone(local_tz).date().isoformat(),
                    ))
                except (TypeError, ValueError):
                    continue

            for platform, candidates in platform_candidates.items():
                if platform not in PLATFORM_LIMITS:
                    for row in candidates:
                        skipped.append({
                            "id": int(row["id"]), "platform": platform,
                            "reason": "Platform is not supported for clip scheduling.",
                        })
                    continue
                candidates.sort(key=lambda row: (
                    str(row.get("scheduled_for") or ""), int(row["clip_id"]), int(row["id"])
                ))
                day = today_local
                for row in candidates:
                    slot = None
                    moment = None
                    for _ in range(60):
                        if (platform, day.isoformat()) in occupied:
                            day += timedelta(days=1)
                            continue
                        candidate_slot = choose_best_slot(conn, platform, day)
                        candidate_moment = to_utc(
                            day, int(candidate_slot["hour"]),
                            offset_minutes=7, tz=local_tz,
                        )
                        if candidate_moment > now + timedelta(minutes=10):
                            slot = candidate_slot
                            moment = candidate_moment
                            break
                        day += timedelta(days=1)
                    if slot is None or moment is None:
                        skipped.append({
                            "id": int(row["id"]), "platform": platform,
                            "reason": "No future slot was available.",
                        })
                        continue
                    key = (
                        f"clip:{int(row['clip_id'])}:{platform}:"
                        f"{moment.astimezone(local_tz).strftime('%Y%m%d')}:requeued:{int(row['id'])}"
                    )
                    edited = conn.execute(
                        """UPDATE social_clip_posts
                           SET status='scheduled', attempts=0, next_attempt_at=NULL,
                               last_error='', provider='', provider_post_id='',
                               provider_permalink='', scheduled_for=?, idempotency_key=?
                           WHERE id=? AND status='failed'""",
                        (moment.isoformat(), key, int(row["id"])),
                    )
                    if not edited.rowcount:
                        skipped.append({
                            "id": int(row["id"]), "platform": platform,
                            "reason": "Post was no longer failed.",
                        })
                        continue
                    occupied.add((platform, day.isoformat()))
                    entry = {
                        "id": int(row["id"]),
                        "clip_id": int(row["clip_id"]),
                        "platform": platform,
                        "scheduled_for": moment.isoformat(),
                        "slot_source": str(slot.get("source") or ""),
                        "slot_confidence": slot.get("confidence"),
                        "trim_to_seconds": row.get("trim_to_seconds"),
                    }
                    requeued.append(entry)
                    audit(
                        row, "requeued",
                        "Requeued failed post and rescheduled to the next available learned slot.",
                        {"status": "scheduled", **entry},
                    )
                    affected_clips.add(int(row["clip_id"]))
                    day += timedelta(days=1)
            for clip_id in affected_clips:
                conn.execute(
                    """UPDATE social_clips SET scheduled_count=(
                           SELECT COUNT(*) FROM social_clip_posts
                           WHERE clip_id=? AND status IN ('scheduled', 'sending', 'posted')) WHERE id=?""",
                    (int(clip_id), int(clip_id)),
                )
            conn.commit()
        return {
            "requeued": requeued,
            "cancelled": cancelled,
            "skipped": skipped,
            "counts": {
                "requeued": len(requeued),
                "cancelled": len(cancelled),
                "skipped": len(skipped),
            },
        }

    def requeue_failed_post(self, post_id: int, *, actor: str) -> Dict[str, Any]:
        """Requeue one failed post onto the next open learned slot with an audit trail."""
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            row = conn.execute(
                "SELECT * FROM social_clip_posts WHERE id=?", (int(post_id),)
            ).fetchone()
            if not row:
                raise SocialStudioError("Post not found.")
            if str(row["status"]) != "failed":
                raise SocialStudioError("Only failed posts can be requeued.")
            conn.execute(
                """UPDATE social_clip_posts
                   SET status='scheduled', attempts=0, next_attempt_at=NULL, last_error='',
                       provider_post_id='', provider_permalink=''
                   WHERE id=? AND status='failed'""",
                (int(post_id),),
            )
            fresh = dict(conn.execute(
                "SELECT * FROM social_clip_posts WHERE id=?", (int(post_id),)
            ).fetchone())
            placed = self._reschedule_clip_post_rows(
                conn, [fresh], now=now_dt, threshold=now_dt + timedelta(minutes=10),
                force_place=True, key_tag="requeued", actor=actor,
            )
            if not placed:
                raise SocialStudioError("No future posting slot is available for this post.")
            updated = conn.execute(
                "SELECT scheduled_for FROM social_clip_posts WHERE id=?", (int(post_id),)
            ).fetchone()
            scheduled_for = str(updated["scheduled_for"])
            conn.execute(
                """INSERT INTO audit_events
                   (entity_type, entity_id, event_type, actor, source, reason, before_json, after_json)
                   VALUES ('social_clip_post', ?, 'requeued', ?, 'social_studio', ?, ?, ?)""",
                (
                    str(int(post_id)), str(actor or "operator")[:120],
                    "Manual requeue of failed post onto the next open learned slot",
                    json.dumps(dict(row), ensure_ascii=False, sort_keys=True, default=str),
                    json.dumps({"status": "scheduled", "scheduled_for": scheduled_for}, ensure_ascii=False, sort_keys=True),
                ),
            )
            conn.commit()
        return {
            "id": int(post_id),
            "status": "scheduled",
            "platform": str(row["platform"]),
            "scheduled_for": scheduled_for,
        }

    def refresh_public_links(self, public_base_url: str = "") -> int:
        """Point unpublished clip captions at the configured public origin."""
        base = _clean(public_base_url) or _public_base()
        legacy = "guest-processing-production.up.railway.app"
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT id, text FROM social_clip_posts
                   WHERE status IN ('scheduled', 'failed') AND text LIKE ?""",
                (f"%{legacy}%",),
            ).fetchall()
            changed = 0
            for row in rows:
                updated = refresh_public_links(row["text"], base)
                if updated == row["text"]:
                    continue
                cursor = conn.execute(
                    """UPDATE social_clip_posts SET text=?
                       WHERE id=? AND status IN ('scheduled', 'failed')""",
                    (updated, int(row["id"])),
                )
                changed += int(cursor.rowcount or 0)
            conn.commit()
        return changed

    def recent_posted(self, *, limit: int = 20) -> list[Dict[str, Any]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = conn.execute(
                """SELECT * FROM social_clip_posts
                   WHERE status='posted' AND provider_permalink=''
                   ORDER BY id DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_provider(
        self, post_id: int, *, provider_post_id: str = "", provider_permalink: str = ""
    ) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute(
                "UPDATE social_clip_posts SET provider_post_id=?, provider_permalink=? WHERE id=?",
                (_clean(provider_post_id)[:200], _clean(provider_permalink)[:1000], int(post_id)),
            )
            conn.commit()

    def cancel_post(self, post_id: int, *, actor: str) -> None:
        with connect_database(self.db_path) as conn:
            conn.execute(
                """UPDATE social_clip_posts
                   SET status='cancelled',
                       idempotency_key=idempotency_key || ':cancelled:' || id
                   WHERE id=? AND status='scheduled'""",
                (int(post_id),),
            )
            conn.commit()
