"""Automatic clip intake: watch-station matching, guest weeks, and best-time slots.

A local agent fingerprints new files and posts only metadata here; the server
matches each clip to a guest and episode, then schedules it at the learned best
time for each platform. Media itself is staged separately and removed after use.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from guest_database_manager.buffer_social import (
    BufferPublisher,
    buffer_credentials_from_provider_app,
)
from guest_database_manager.db_connection import connect_database
from guest_database_manager.scheduling_intelligence import (
    AUDIENCE_TZ_ENV,
    BEST_TIME_PRIORS,
    DEFAULT_AUDIENCE_TZ,
    audience_timezone,
    choose_best_slot,
    rebuild_slot_model,
    release_window,
    timing_insights as build_timing_insights,
    to_utc,
)
from guest_database_manager.social_studio import (
    ACTIVE_PLATFORMS,
    MAX_CLIP_SECONDS,
    SocialStudio,
)
from guest_database_manager.social_providers import ProviderAppStore

__all__ = [
    "AUDIENCE_TZ_ENV",
    "BEST_TIME_PRIORS",
    "DEFAULT_AUDIENCE_TZ",
    "audience_timezone",
    "release_window",
]

GUEST_INITIALS = {
    "BB": "Ben Barbic",
    "BC": "Beatty Carmichael",
    "CH": "Cristine Hull",
    "DA": "Dale Atkinson",
    "EB": "Eric Brotman",
    "GD": "Garth Delikan",
    "JB": "Justin Buonomo",
    "KL": "Kris Land",
    "JGH": "John Graham Harper",
    "KA": "Kelsey Aida",
    "MO": "Meredith Oke",
    "MS": "Marty Simon",
    "PAF": "Paige Arnof-Fenn",
    "RR": "Richard Riccardi",
    "SP": "Srini Pillay",
    "TC": "Teesha Carter",
    "XB": "Xenia Brandstetter",
}

# Local audience hours and slot selection live in scheduling_intelligence.py so
# the automatic ingest path and the manual release-window path use one model.
CONFIDENCE_AUTO = 0.8
# One clip per day is the target; a second cut is allowed when a guest has more
# clips than release days.
MAX_POSTS_PER_GUEST_DAY = 2
# Serialise day assignment so two passes can never book the same day twice.
_SCHEDULE_LOCK = threading.Lock()


class SocialIngestError(ValueError):
    """A clip could not be accepted."""


def content_hash(path: str | Path, *, sample_bytes: int = 1024 * 1024) -> str:
    """Fingerprint a file quickly: size plus head and tail so renames still match."""
    file_path = Path(path)
    size = file_path.stat().st_size
    digest = hashlib.sha256(str(size).encode())
    with file_path.open("rb") as handle:
        digest.update(handle.read(sample_bytes))
        if size > sample_bytes:
            handle.seek(max(sample_bytes, size - sample_bytes))
            digest.update(handle.read(sample_bytes))
    return digest.hexdigest()


def parse_initials(filename: str) -> str:
    stem = Path(str(filename or "")).stem
    prefix = stem.split(" - ", 1)[0].strip()
    cleaned = "".join(character for character in prefix.upper() if character.isalpha())
    return cleaned if 1 <= len(cleaned) <= 6 else ""


def parse_topic(filename: str) -> str:
    stem = Path(str(filename or "")).stem
    _, _, topic = stem.partition(" - ")
    return " ".join((topic or stem).replace("_", " ").split()).strip()


class SocialIngest:
    """Match new clips to guests and schedule them at the best time."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        self.studio = SocialStudio(self.db_path)
        self._buffer_platforms_cache: Optional[tuple[float, list[str]]] = None

    def _buffer_platforms(self) -> list[str]:
        """Channels connected through Buffer that can receive video clips."""
        if not BufferPublisher.enabled():
            return []
        now = time.monotonic()
        if self._buffer_platforms_cache and now - self._buffer_platforms_cache[0] < 60:
            return list(self._buffer_platforms_cache[1])
        platforms: list[str] = []
        try:
            credentials = buffer_credentials_from_provider_app(
                ProviderAppStore(self.db_path).get("buffer")
            )
            if credentials:
                channels = BufferPublisher(credentials).channel_platforms()
                platforms = [
                    name for name in ACTIVE_PLATFORMS
                    if name in {"x", "tiktok"} and name in channels
                ]
        except Exception:
            platforms = []
        self._buffer_platforms_cache = (now, list(platforms))
        return platforms

    # ------------------------------------------------------------------ intake
    def ingest(
        self,
        items: Iterable[Dict[str, Any]],
        *,
        actor: str,
        auto_schedule: bool = True,
        platforms: Optional[Iterable[str]] = None,
        active_hashes: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        results = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            for item in items:
                try:
                    results.append(self._ingest_one(conn, item, actor=actor))
                except SocialIngestError as exc:
                    results.append({"status": "rejected", "reason": str(exc), "filename": item.get("filename")})
            conn.commit()
        archived = 0
        if active_hashes is not None:
            archived = self.sync_active_set(active_hashes)
        if auto_schedule:
            for result in results:
                if result.get("status") != "registered" or not result.get("clip_id"):
                    continue
                try:
                    result["schedule"] = self.schedule_clip(
                        int(result["clip_id"]), actor=actor, platforms=platforms
                    )
                except Exception as exc:  # one bad clip must not fail the whole batch
                    result["schedule"] = {"status": "error", "reason": str(exc)[:200]}
        accepted = sum(1 for result in results if result.get("status") == "registered")
        duplicates = sum(1 for result in results if result.get("status") == "duplicate")
        return {
            "accepted": accepted,
            "duplicates": duplicates,
            "rejected": len(results) - accepted - duplicates,
            "archived": archived,
            "results": results,
            "actor": actor,
        }

    def _ingest_one(self, conn: sqlite3.Connection, item: Dict[str, Any], *, actor: str) -> Dict[str, Any]:
        filename = " ".join(str(item.get("filename") or "").split())
        if not filename:
            raise SocialIngestError("A filename is required.")
        try:
            duration = float(item.get("duration_seconds") or 0)
        except (TypeError, ValueError):
            raise SocialIngestError("The clip duration is not valid.") from None
        fingerprint = str(item.get("content_hash") or "").strip()
        if not fingerprint:
            raise SocialIngestError("A content fingerprint is required.")

        existing = conn.execute(
            "SELECT id FROM social_clips WHERE content_hash=? LIMIT 1", (fingerprint,)
        ).fetchone()
        if existing:
            conn.execute(
                """INSERT OR IGNORE INTO social_ingest_events
                   (content_hash, source_filename, source_path, status, reason, clip_id)
                   VALUES (?, ?, ?, 'duplicate', 'This clip was already imported.', ?)""",
                (fingerprint, filename, str(item.get("path") or ""), int(existing["id"])),
            )
            return {"status": "duplicate", "filename": filename, "clip_id": int(existing["id"])}

        if duration > MAX_CLIP_SECONDS:
            conn.execute(
                """INSERT OR IGNORE INTO social_ingest_events
                   (content_hash, source_filename, source_path, status, reason)
                   VALUES (?, ?, ?, 'rejected', ?)""",
                (fingerprint, filename, str(item.get("path") or ""), "Longer than 90 seconds."),
            )
            raise SocialIngestError("Longer than 3 minutes; longer videos stay out of the daily queue.")

        initials = str(item.get("initials") or parse_initials(filename)).upper()
        topic = " ".join(str(item.get("topic") or parse_topic(filename)).split())
        guest, confidence = self._match_guest(conn, initials, item)
        episode = self._match_episode(conn, guest) if guest else None

        review = "ok"
        if not guest:
            review = "needs_review"
            confidence = 0.0
        if not episode:
            review = "needs_review"
            confidence = min(confidence, 0.7)

        conn.execute(
            """INSERT INTO social_clips
               (source_filename, initials, guest_name, episode_id, topic, duration_seconds,
                width, height, size_bytes, content_hash, source_path, status,
                match_confidence, review_status, last_error, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'local', ?, ?, '', CURRENT_TIMESTAMP)
               ON CONFLICT(source_filename) DO UPDATE SET
                 initials=excluded.initials,
                 guest_name=excluded.guest_name,
                 episode_id=excluded.episode_id,
                 topic=excluded.topic,
                 duration_seconds=excluded.duration_seconds,
                 width=excluded.width,
                 height=excluded.height,
                 size_bytes=excluded.size_bytes,
                 content_hash=excluded.content_hash,
                 source_path=excluded.source_path,
                 match_confidence=excluded.match_confidence,
                 review_status=excluded.review_status,
                 updated_at=CURRENT_TIMESTAMP""",
            (
                filename,
                initials[:8],
                guest[:200],
                int(episode["id"]) if episode else None,
                topic[:300],
                duration,
                int(item["width"]) if item.get("width") else None,
                int(item["height"]) if item.get("height") else None,
                int(item["size_bytes"]) if item.get("size_bytes") else None,
                fingerprint[:64],
                str(item.get("path") or "")[:500],
                round(confidence, 3),
                review,
            ),
        )
        row = conn.execute(
            "SELECT id FROM social_clips WHERE source_filename=?", (filename,)
        ).fetchone()
        if not row:
            raise SocialIngestError("The clip could not be saved.")
        clip_id = int(row["id"])
        conn.execute(
            """INSERT OR IGNORE INTO social_ingest_events
               (content_hash, source_filename, source_path, status, reason, clip_id)
               VALUES (?, ?, ?, 'registered', ?, ?)""",
            (
                fingerprint,
                filename,
                str(item.get("path") or ""),
                f"Matched {guest or 'unmapped guest'} ({confidence:.0%}).",
                clip_id,
            ),
        )
        return {
            "status": "registered",
            "filename": filename,
            "clip_id": clip_id,
            "guest": guest,
            "episode_id": int(episode["id"]) if episode else None,
            "confidence": round(confidence, 3),
            "review_status": review,
        }

    @staticmethod
    def _match_guest(conn: sqlite3.Connection, initials: str, item: Dict[str, Any]) -> tuple[str, float]:
        explicit = " ".join(str(item.get("guest_name") or "").split())
        if explicit:
            row = conn.execute(
                "SELECT guest_name FROM episodes WHERE lower(guest_name)=lower(?) LIMIT 1",
                (explicit,),
            ).fetchone()
            return (str(row["guest_name"]) if row else explicit), 0.95
        if initials in GUEST_INITIALS:
            return GUEST_INITIALS[initials], 0.95
        return "", 0.0

    @staticmethod
    def _match_episode(conn: sqlite3.Connection, guest: str) -> Optional[Dict[str, Any]]:
        row = conn.execute(
            """SELECT id, guest_name, release_date FROM episodes
               WHERE lower(guest_name)=lower(?) ORDER BY release_date DESC LIMIT 1""",
            (guest,),
        ).fetchone()
        return dict(row) if row else None

    def assign_guest(self, clip_id: int, guest_name: str, *, actor: str = "dashboard") -> Dict[str, Any]:
        """Attach a held clip to a guest, then book it like any other clip."""
        guest = " ".join(str(guest_name or "").split())
        if not guest:
            raise SocialIngestError("Choose a guest for this clip.")
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            clip = conn.execute("SELECT id FROM social_clips WHERE id=?", (int(clip_id),)).fetchone()
            if not clip:
                raise SocialIngestError("Clip not found.")
            episode = conn.execute(
                """SELECT id FROM episodes WHERE lower(guest_name)=lower(?)
                   ORDER BY release_date DESC LIMIT 1""",
                (guest,),
            ).fetchone()
            if not episode:
                raise SocialIngestError("No episode exists for that guest yet.")
            conn.execute(
                """UPDATE social_clips
                   SET guest_name=?, episode_id=?, review_status='ok', match_confidence=1.0,
                       updated_at=CURRENT_TIMESTAMP
                   WHERE id=?""",
                (guest[:200], int(episode["id"]), int(clip_id)),
            )
            conn.execute(
                """INSERT OR IGNORE INTO social_ingest_events
                   (content_hash, source_filename, source_path, status, reason, clip_id)
                   SELECT content_hash, source_filename, source_path, 'scheduled',
                          'Guest assigned manually: ' || ?, id
                   FROM social_clips WHERE id=?""",
                (guest[:120], int(clip_id)),
            )
            conn.commit()
        schedule = self.schedule_clip(int(clip_id), actor=actor)
        return {"clip_id": int(clip_id), "guest": guest, "schedule": schedule}

    def sync_active_set(self, active_hashes: Iterable[str]) -> int:
        """Only clips in the active folder stay eligible; everything else is archived."""
        active = {str(item).strip() for item in active_hashes if str(item or "").strip()}
        archived = 0
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, content_hash FROM social_clips WHERE content_hash != ''"
            ).fetchall()
            for row in rows:
                inside = str(row["content_hash"]) in active
                if inside:
                    conn.execute(
                        "UPDATE social_clips SET review_status='ok' WHERE id=? AND review_status='archive'",
                        (int(row["id"]),),
                    )
                    continue
                cursor = conn.execute(
                    """UPDATE social_clips SET review_status='archive'
                       WHERE id=? AND review_status != 'archive'""",
                    (int(row["id"]),),
                )
                if cursor.rowcount:
                    archived += 1
                conn.execute(
                    """UPDATE social_clip_posts
                       SET status='cancelled',
                           idempotency_key=idempotency_key || ':cancelled:' || id,
                           last_error='Clip is no longer in the active shorts folder.'
                       WHERE clip_id=? AND status='scheduled'""",
                    (int(row["id"]),),
                )
            conn.commit()
        return archived

    def dedupe_days(self) -> int:
        """Keep only the earliest post for each guest and day."""
        cancelled = 0
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT p.id, p.clip_id, c.guest_name, substr(p.scheduled_for, 1, 10) AS day
                   FROM social_clip_posts p
                   JOIN social_clips c ON c.id = p.clip_id
                   WHERE p.status = 'scheduled'
                   ORDER BY p.scheduled_for, p.id"""
            ).fetchall()
            seen: Dict[tuple, list] = {}
            for row in rows:
                key = (str(row["guest_name"]), str(row["day"]))
                clips = seen.setdefault(key, [])
                if int(row["clip_id"]) in clips:
                    continue
                if len(clips) < MAX_POSTS_PER_GUEST_DAY:
                    clips.append(int(row["clip_id"]))
                    continue
                conn.execute(
                    """UPDATE social_clip_posts
                       SET status='cancelled',
                           idempotency_key=idempotency_key || ':cancelled:' || id,
                           last_error='More than two clips for this guest on one day.'
                       WHERE id=?""",
                    (int(row["id"]),),
                )
                cancelled += 1
            conn.commit()
        return cancelled

    def extend_platforms(self, *, actor: str = "autopilot") -> int:
        """Copy an existing scheduled slot to newly connected platforms."""
        created = 0
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            connected = [
                row["platform"] for row in conn.execute(
                    "SELECT platform FROM social_accounts WHERE status='connected'"
                ).fetchall()
            ]
            connected += [name for name in self.handoff_platforms() if name not in connected]
            buffer_platforms = set(self._buffer_platforms())
            connected += [name for name in buffer_platforms if name not in connected]
            if not connected:
                return 0
            rows = conn.execute(
                """SELECT p.clip_id, MIN(p.scheduled_for) AS slot,
                          GROUP_CONCAT(DISTINCT p.platform) AS platforms
                   FROM social_clip_posts p
                   JOIN social_clips c ON c.id = p.clip_id
                   WHERE p.status='scheduled' AND c.review_status='ok'
                   GROUP BY p.clip_id"""
            ).fetchall()
        now = datetime.now(timezone.utc)
        for row in rows:
            present = {name for name in str(row["platforms"] or "").split(",") if name}
            missing = [name for name in connected if name in ACTIVE_PLATFORMS and name not in present]
            if not missing:
                continue
            try:
                moment = datetime.fromisoformat(str(row["slot"]))
            except ValueError:
                continue
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            if moment < now and buffer_platforms:
                # Never backfill Buffer channels into past slots: that would
                # publish several old clips at once.
                missing = [name for name in missing if name not in buffer_platforms]
            if not missing:
                continue
            try:
                moment = datetime.fromisoformat(str(row["slot"]))
            except ValueError:
                continue
            try:
                self.studio.schedule_clip(
                    int(row["clip_id"]),
                    platforms=missing,
                    scheduled_for=moment,
                    actor=actor,
                    allow_local_media=True,
                )
                created += len(missing)
            except Exception:
                continue
        return created

    def backfill(self, *, actor: str = "autopilot", limit: int = 20) -> Dict[str, Any]:
        """Schedule any matched clip in an active window that has no post yet."""
        self.dedupe_days()
        self.extend_platforms(actor=actor)
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT c.id FROM social_clips c
                   WHERE c.duration_seconds <= ?
                     AND c.review_status = 'ok'
                     AND c.guest_name != ''
                     AND c.episode_id IS NOT NULL
                     AND NOT EXISTS (
                       SELECT 1 FROM social_clip_posts p
                       WHERE p.clip_id = c.id
                         AND p.status IN ('scheduled', 'sending', 'posted')
                     )
                   ORDER BY c.id LIMIT ?""",
                (MAX_CLIP_SECONDS, max(1, int(limit))),
            ).fetchall()
        scheduled = []
        for row in rows:
            try:
                result = self.schedule_clip(int(row["id"]), actor=actor)
            except Exception:
                continue
            if result.get("status") == "scheduled":
                scheduled.append(result)
        return {"checked": len(rows), "scheduled": len(scheduled), "results": scheduled}

    def recent(self, *, limit: int = 50) -> tuple[list[Dict[str, Any]], list[Dict[str, Any]]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            events = [dict(row) for row in conn.execute(
                "SELECT * FROM social_ingest_events ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()]
            held = [dict(row) for row in conn.execute(
                """SELECT id, source_filename, guest_name, initials, topic, review_status,
                          match_confidence, duration_seconds, created_at
                   FROM social_clips
                   WHERE review_status NOT IN ('ok', 'archive')
                   ORDER BY id DESC LIMIT ?""",
                (int(limit),),
            ).fetchall()]
        return events, held

    # -------------------------------------------------------------- scheduling
    def schedule_clip(
        self,
        clip_id: int,
        *,
        actor: str,
        platforms: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        with _SCHEDULE_LOCK:
            return self._schedule_clip_locked(clip_id, actor=actor, platforms=platforms)

    def _schedule_clip_locked(
        self,
        clip_id: int,
        *,
        actor: str,
        platforms: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            clip = conn.execute("SELECT * FROM social_clips WHERE id=?", (int(clip_id),)).fetchone()
            if not clip:
                raise SocialIngestError("Clip not found.")
            clip = dict(clip)
            review_status = str(clip.get("review_status") or "ok")
            if review_status == "archive":
                return {"status": "archive", "clip_id": int(clip_id),
                        "reason": "Not in the active shorts folder."}
            if review_status != "ok":
                return {"status": "held_for_review", "clip_id": int(clip_id),
                        "reason": "Guest matching needs a human decision."}
            if float(clip.get("duration_seconds") or 0) > MAX_CLIP_SECONDS:
                return {"status": "rejected", "clip_id": int(clip_id), "reason": "Longer than 3 minutes."}
            if not clip.get("guest_name") or not clip.get("episode_id"):
                return {"status": "held_for_review", "clip_id": int(clip_id),
                        "reason": "No episode matched yet."}
            release = self._release_date(conn, clip)
            if release is not None:
                window = release_window(release)
                today = datetime.now(audience_timezone(conn)).date()
                if (
                    release > today + timedelta(days=21)
                    or window[-1] < today
                    or release < today - timedelta(days=1)
                ):
                    return {
                        "status": "archive",
                        "clip_id": int(clip_id),
                        "reason": (
                            "Not this week's guest; held for the archive so only the "
                            "current release window posts automatically."
                        ),
                    }
            publishable = self._publishable_platforms(clip, conn)
            if platforms is not None:
                requested = {str(name).lower() for name in platforms}
                publishable = [name for name in publishable if name in requested]
            if not publishable:
                return {"status": "waiting_for_platform", "clip_id": int(clip_id),
                        "reason": "No connected publisher can post video for this clip yet."}
            post_day = self._next_open_day(conn, str(clip["guest_name"]), clip)
            if post_day is None:
                return {
                    "status": "waiting_for_slot",
                    "clip_id": int(clip_id),
                    "reason": "This week's daily slots are already full; it stays ready for the next window.",
                }
            same_day = conn.execute(
                """SELECT COUNT(*) FROM social_clip_posts p
                   JOIN social_clips c ON c.id = p.clip_id
                   WHERE lower(c.guest_name)=lower(?)
                     AND substr(p.scheduled_for, 1, 10)=?
                     AND p.status IN ('scheduled', 'sending', 'posted')""",
                (str(clip["guest_name"]), post_day.isoformat()),
            ).fetchone()[0]
            slots = []
            local_tz = audience_timezone(conn)
            for index, platform in enumerate(publishable):
                hour = (self.best_hour(conn, platform, post_day) + 6 * int(same_day)) % 24
                moment = self._to_utc(post_day, hour, offset_minutes=index * 7, tz=local_tz)
                try:
                    created = self.studio.schedule_clip(
                        int(clip_id),
                        platforms=[platform],
                        scheduled_for=moment,
                        actor=actor,
                        allow_local_media=True,
                    )
                except Exception as exc:  # pragma: no cover - defensive
                    slots.append({"platform": platform, "status": "error", "reason": str(exc)})
                    continue
                for row in created.get("created") or []:
                    slots.append({
                        "platform": platform,
                        "status": "scheduled",
                        "post_id": row["id"],
                        "at": moment.isoformat(),
                        "local_time": f"{hour:02d}:{(index * 7) % 60:02d}",
                        "date": post_day.isoformat(),
                    })
            return {"status": "scheduled" if slots else "nothing_to_do", "clip_id": int(clip_id),
                    "date": post_day.isoformat(), "slots": slots}

    @staticmethod
    def handoff_platforms() -> set[str]:
        """Platforms published through the external Make handoff, when enabled."""
        if str(os.environ.get("MAKE_HANDOFF_ENABLED", "")).strip().lower() not in {"1", "true", "yes"}:
            return set()
        raw = str(os.environ.get("MAKE_HANDOFF_PLATFORMS", "facebook")).strip().lower()
        names = {item.strip() for item in raw.split(",") if item.strip()}
        return {name for name in names if name in {"facebook", "instagram"}}

    def _publishable_platforms(self, clip: Dict[str, Any], conn: sqlite3.Connection) -> list[str]:
        connected = {row["platform"] for row in conn.execute(
            "SELECT platform FROM social_accounts WHERE status='connected'"
        ).fetchall()} | self.handoff_platforms() | set(self._buffer_platforms())
        return [name for name in ACTIVE_PLATFORMS if name in connected]

    @staticmethod
    def _release_date(conn: sqlite3.Connection, clip: Dict[str, Any]) -> Optional[date]:
        if not clip.get("episode_id"):
            return None
        row = conn.execute(
            "SELECT release_date FROM episodes WHERE id=?", (int(clip["episode_id"]),)
        ).fetchone()
        value = str(row[0] or "")[:10] if row else ""
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None

    def _next_open_day(self, conn: sqlite3.Connection, guest: str, clip: Dict[str, Any]) -> Optional[date]:
        today = datetime.now(audience_timezone(conn)).date()
        row = conn.execute(
            "SELECT release_date FROM episodes WHERE id=?", (int(clip["episode_id"]),)
        ).fetchone()
        release = date.fromisoformat(str(row["release_date"])[:10]) if row and row["release_date"] else today
        window = release_window(release)
        if window[-1] < today:
            window = [today + timedelta(days=offset) for offset in range(7)]
        used: Dict[str, int] = {}
        for item in conn.execute(
            """SELECT substr(p.scheduled_for, 1, 10) AS day, COUNT(DISTINCT p.clip_id) AS total
               FROM social_clip_posts p
               JOIN social_clips c ON c.id = p.clip_id
               WHERE lower(c.guest_name)=lower(?)
                 AND p.status IN ('scheduled', 'sending', 'posted')
               GROUP BY day""",
            (guest,),
        ).fetchall():
            used[str(item["day"])] = int(item["total"])
        for day in window:
            if day >= today and used.get(day.isoformat(), 0) == 0:
                return day
        for day in reversed(window):
            if day >= today and used.get(day.isoformat(), 0) < MAX_POSTS_PER_GUEST_DAY:
                return day
        return None

    def best_slot(self, conn: sqlite3.Connection, platform: str, day: date) -> Dict[str, Any]:
        """Return the best local slot with its evidence provenance."""
        return choose_best_slot(conn, platform, day)

    def best_hour(self, conn: sqlite3.Connection, platform: str, day: date) -> int:
        return int(self.best_slot(conn, platform, day)["hour"])

    def timing_insights(self, *, platforms: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            return build_timing_insights(conn, platforms=platforms)

    @staticmethod
    def _to_utc(day: date, hour: int, *, offset_minutes: int = 0, tz=None) -> datetime:
        return to_utc(day, hour, offset_minutes=offset_minutes, tz=tz)

    def learn_from_post(self, *, platform: str, posted_at: datetime, score: float) -> None:
        with connect_database(self.db_path) as conn:
            self.record_slot_result(conn, platform=platform, posted_at=posted_at, score=score)
            conn.commit()

    # ---------------------------------------------------------------- learning
    @staticmethod
    def record_slot_result(
        conn: sqlite3.Connection, *, platform: str, posted_at: datetime, score: float
    ) -> None:
        """Feed a post's relative performance back into the slot model."""
        local = posted_at.astimezone(audience_timezone(conn, platform))
        conn.execute(
            """INSERT INTO social_time_slots
               (platform, weekday, hour, prior, learned, samples, effective_samples, updated_at)
               VALUES (?, ?, ?, 1.0, ?, 1, 1.0, CURRENT_TIMESTAMP)
               ON CONFLICT(platform, weekday, hour) DO UPDATE SET
                 samples=social_time_slots.samples + 1,
                 effective_samples=CASE
                   WHEN social_time_slots.effective_samples > 0
                     THEN social_time_slots.effective_samples + 1
                   ELSE social_time_slots.samples + 1
                 END,
                 learned=((social_time_slots.learned * social_time_slots.samples) + excluded.learned)
                         / (social_time_slots.samples + 1),
                 updated_at=CURRENT_TIMESTAMP""",
            (platform, local.weekday(), local.hour, max(0.0, min(2.0, float(score)))),
        )

    def rebuild_slot_model_from_posts(self) -> Dict[str, Any]:
        """Rebuild learned slots from distinct measured posts and click outcomes."""
        with connect_database(self.db_path) as conn:
            result = rebuild_slot_model(conn)
        return {
            "posts_learned": int(result["observations"]),
            "social_posts": int(result["social_posts"]),
            "amplification_posts": int(result["amplification_posts"]),
            "slot_cells": int(result["slot_cells"]),
            "timezone": result["timezone"],
        }
