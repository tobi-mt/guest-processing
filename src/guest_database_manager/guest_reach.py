"""Per-guest content reach across podcast delivery and social posts.

Podcast reach comes from the episode-level activity already used by Podcast
Reach (host downloads, Spotify-native plays, YouTube views, web-player starts).
Social reach adds impressions or views from non-YouTube posts, because YouTube
views are already counted in the episode total.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable

from guest_database_manager.db_connection import connect_database


def normalize_guest_name(value: Any) -> str:
    """Normalize a display name for exact (non-fuzzy) episode grouping."""
    text = re.sub(r"[^a-z0-9 ]+", " ", str(value or "").casefold())
    return re.sub(r"\s+", " ", text).strip()


DEFAULT_NON_GUEST_LABELS = {
    "confessions series",
    "mirror talk",
    "mirror talk soulful conversations",
}


class GuestReach:
    """Aggregate measured content reach for every guest with released work."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        configured = os.environ.get("MIRROR_TALK_NON_GUEST_NAMES", "")
        self.non_guest_labels = DEFAULT_NON_GUEST_LABELS | {
            normalize_guest_name(item) for item in configured.split(",") if item.strip()
        }

    def dashboard(
        self,
        episode_performance: Iterable[Dict[str, Any]],
        *,
        limit: int = 500,
    ) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            episodes = [
                dict(row)
                for row in conn.execute(
                    """SELECT id, guest_id, guest_name, published_title, working_title,
                              episode_title, release_status, release_date
                       FROM episodes"""
                ).fetchall()
            ]
            guests = {
                int(row["id"]): str(row["full_name"] or "").strip()
                for row in conn.execute("SELECT id, full_name FROM guests").fetchall()
            }
            engagement_rows = [
                dict(row)
                for row in conn.execute(
                    """SELECT s.episode_id, s.platform, s.impressions, s.views,
                              s.likes, s.comments, s.shares, s.error_code
                       FROM social_post_engagement s
                       WHERE s.captured_date = (
                           SELECT MAX(latest.captured_date) FROM social_post_engagement latest
                           WHERE latest.amplification_post_id = s.amplification_post_id
                       )"""
                ).fetchall()
            ]
        guest_by_name = {
            normalize_guest_name(name): guest_id
            for guest_id, name in guests.items()
            if normalize_guest_name(name)
        }
        performance = {
            int(item["episode_id"]): item
            for item in episode_performance or []
            if item.get("episode_id") is not None
        }
        posts_by_episode: Dict[int, list[Dict[str, Any]]] = {}
        for post in engagement_rows:
            if post.get("platform") == "youtube" or post.get("error_code"):
                continue
            if post.get("impressions") is None and post.get("views") is None:
                continue
            posts_by_episode.setdefault(int(post["episode_id"]), []).append(post)

        groups: Dict[str, Dict[str, Any]] = {}
        excluded_episodes = 0
        for episode in episodes:
            episode_id = int(episode["id"])
            measured = performance.get(episode_id)
            if str(episode.get("release_status") or "") != "released" and measured is None:
                continue
            guest_id = episode.get("guest_id")
            guest_name = str(episode.get("guest_name") or "").strip()
            if not guest_name and guest_id in (None, ""):
                continue
            if guest_id in (None, "") and normalize_guest_name(guest_name) in self.non_guest_labels:
                excluded_episodes += 1
                continue
            if guest_id not in (None, "") and int(guest_id) in guests:
                key = f"id:{int(guest_id)}"
                display = guests[int(guest_id)] or guest_name
            elif normalize_guest_name(guest_name) in guest_by_name:
                matched_id = guest_by_name[normalize_guest_name(guest_name)]
                key = f"id:{matched_id}"
                display = guests[matched_id] or guest_name
            else:
                key = f"name:{normalize_guest_name(guest_name) or episode_id}"
                display = guest_name or f"Episode {episode_id}"
            bucket = groups.setdefault(
                key,
                {
                    "guest": display,
                    "episodes": 0,
                    "measured_episodes": 0,
                    "podcast_reach": 0.0,
                    "podcast_measured": False,
                    "youtube_reach": 0,
                    "youtube_videos": 0,
                    "social_reach": 0,
                    "likes": 0,
                    "comments": 0,
                    "shares": 0,
                    "platforms": set(),
                    "last_measured_period": "",
                },
            )
            bucket["episodes"] += 1
            if measured and measured.get("measurement_status") == "measured" and measured.get("activity") is not None:
                bucket["measured_episodes"] += 1
                youtube_views = int(measured.get("youtube_attributed_views") or 0)
                bucket["youtube_reach"] += youtube_views
                bucket["youtube_videos"] += int(measured.get("youtube_video_count") or 0)
                metrics = measured.get("metrics") or {}
                podcast_evidence = (
                    True if not metrics
                    else any(
                        key in metrics
                        for key in (
                            "downloads", "downloads_7d", "plays", "streams",
                            "plays_downloads", "web_player_play_starts",
                        )
                    )
                )
                if podcast_evidence:
                    bucket["podcast_reach"] += max(0.0, float(measured["activity"]) - youtube_views)
                    bucket["podcast_measured"] = True
                period_end = str(measured.get("period_end") or "")
                if period_end > bucket["last_measured_period"]:
                    bucket["last_measured_period"] = period_end
            for post in posts_by_episode.get(episode_id, []):
                impressions = post.get("impressions")
                views = post.get("views")
                bucket["social_reach"] += int(impressions if impressions is not None else (views or 0))
                bucket["likes"] += int(post.get("likes") or 0)
                bucket["comments"] += int(post.get("comments") or 0)
                bucket["shares"] += int(post.get("shares") or 0)
                bucket["platforms"].add(str(post.get("platform") or ""))

        rows = []
        for bucket in groups.values():
            if not bucket["guest"]:
                continue
            podcast = int(round(bucket["podcast_reach"]))
            youtube = int(bucket["youtube_reach"])
            social = int(bucket["social_reach"])
            rows.append(
                {
                    "guest": bucket["guest"],
                    "episodes": bucket["episodes"],
                    "measured_episodes": bucket["measured_episodes"],
                    "podcast_reach": podcast,
                    "podcast_measured": bucket["podcast_measured"],
                    "youtube_reach": youtube,
                    "youtube_videos": bucket["youtube_videos"],
                    "social_reach": social,
                    "total_reach": podcast + youtube + social,
                    "likes": bucket["likes"],
                    "comments": bucket["comments"],
                    "shares": bucket["shares"],
                    "engagement": bucket["likes"] + bucket["comments"] + bucket["shares"],
                    "social_platforms": sorted(platform for platform in bucket["platforms"] if platform),
                    "last_measured_period": bucket["last_measured_period"] or None,
                    "measurement_status": "measured" if bucket["measured_episodes"] or social else "not_measured",
                }
            )
        rows.sort(
            key=lambda item: (
                item["measurement_status"] == "measured",
                item["total_reach"],
                item["engagement"],
            ),
            reverse=True,
        )
        return {
            "guests": rows[: max(1, int(limit))],
            "total_guests": len(rows),
            "measured_guests": sum(1 for row in rows if row["measurement_status"] == "measured"),
            "excluded_episodes": excluded_episodes,
            "limit": max(1, int(limit)),
            "note": (
                "Reach combines non-overlapping episode activity (host downloads, Spotify-native plays, "
                "YouTube views, web-player starts) with impressions or views from non-YouTube social posts. "
                "YouTube videos uploaded from one day before through seven days after an episode release are "
                "attributed to that episode. Likes, comments, and shares are engagement, not reach. YouTube "
                "social posts are excluded because their views are already inside the episode total. Series "
                "labels such as 'Confessions Series' are excluded because they are not individual guests. "
                "Podcast reach counts only episodes with episode-level download, play, or web-player evidence; "
                "otherwise it is shown as not measured instead of zero. Guests without podcast evidence are "
                "missing a per-episode row in the connected Spotify or Apple export, so a full historical "
                "per-episode export is required to measure them."
            ),
        }
