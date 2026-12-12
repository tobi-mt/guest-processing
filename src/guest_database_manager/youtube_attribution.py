"""Attribute YouTube channel uploads to the episode released around them.

Mirror Talk publishes a full episode and then promotes it with clips on the
same channel. A video belongs to an episode when it is uploaded from one day
before the release through seven days after it. When weekly windows overlap,
the latest release at or before the upload (allowing the one-day pre-release
teaser) wins, so every video is attributed at most once.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional

import requests

from guest_database_manager.db_connection import connect_database

YOUTUBE_DATA_BASE = "https://www.googleapis.com/youtube/v3"
PRE_RELEASE_DAYS = 1
POST_RELEASE_DAYS = 7
STALE_AFTER = timedelta(hours=20)


class YouTubeAttributionCollector:
    """Map recent uploads to released episodes and keep their view counts."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        youtube_tokens: Optional[Callable[[], Iterable[Dict[str, Any]]]] = None,
        http_get: Callable[..., Any] = requests.get,
    ):
        self.db_path = str(db_path)
        self._youtube_tokens = youtube_tokens
        self._http_get = http_get

    @staticmethod
    def match_episode(
        published: date, episodes: Iterable[tuple[int, date]]
    ) -> Optional[int]:
        """Return the best episode id for one upload date, or None."""
        eligible = [
            (episode_id, release)
            for episode_id, release in episodes
            if release <= published + timedelta(days=PRE_RELEASE_DAYS)
            and (published - release).days <= POST_RELEASE_DAYS
        ]
        if not eligible:
            return None
        eligible.sort(key=lambda item: (item[1], item[0]), reverse=True)
        return eligible[0][0]

    def due(self) -> bool:
        with connect_database(self.db_path) as conn:
            row = conn.execute(
                "SELECT MAX(captured_at) FROM youtube_video_attribution"
            ).fetchone()
        if not row or not row[0]:
            return True
        try:
            captured = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
        except ValueError:
            return True
        if captured.tzinfo is None:
            captured = captured.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - captured >= STALE_AFTER

    def collect(self, *, actor: str) -> Dict[str, Any]:
        episodes = self._released_episodes()
        tokens = list(self._youtube_tokens() if self._youtube_tokens else [])
        if not tokens:
            return {"status": "youtube_not_connected", "videos": 0, "attributed": 0}
        totals = {"videos": 0, "attributed": 0, "unmatched": 0, "channels": 0}
        for token_info in tokens:
            token = str((token_info or {}).get("access_token") or "").strip()
            if not token:
                continue
            channels = self._get_json(
                f"{YOUTUBE_DATA_BASE}/channels",
                params={"part": "contentDetails,snippet", "mine": "true"},
                headers={"Authorization": f"Bearer {token}"},
            )
            for channel in channels.get("items") or []:
                if self._collect_channel(channel, token=token, episodes=episodes, totals=totals):
                    totals["channels"] += 1
        totals["actor"] = actor
        return {"status": "completed", **totals}

    def _collect_channel(
        self,
        channel: Dict[str, Any],
        *,
        token: str,
        episodes: list[tuple[int, date]],
        totals: Dict[str, int],
    ) -> bool:
        channel_id = str(channel.get("id") or "").strip()
        uploads = str(
            ((channel.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads") or ""
        ).strip()
        if not channel_id or not uploads:
            return False
        video_ids: list[str] = []
        page_token = ""
        for _page in range(40):  # bounded backfill: up to 2,000 recent uploads
            if not page_token:
                playlist = self._get_json(
                    f"{YOUTUBE_DATA_BASE}/playlistItems",
                    params={"part": "contentDetails", "playlistId": uploads, "maxResults": 50},
                    headers={"Authorization": f"Bearer {token}"},
                )
            else:
                playlist = self._get_json(
                    f"{YOUTUBE_DATA_BASE}/playlistItems",
                    params={
                        "part": "contentDetails",
                        "playlistId": uploads,
                        "maxResults": 50,
                        "pageToken": page_token,
                    },
                    headers={"Authorization": f"Bearer {token}"},
                )
            video_ids.extend(
                str((item.get("contentDetails") or {}).get("videoId") or "")
                for item in playlist.get("items") or []
            )
            page_token = str(playlist.get("nextPageToken") or "")
            if not page_token:
                break
        video_ids = [video_id for video_id in video_ids if video_id]
        if not video_ids:
            return True
        channel_title = str((channel.get("snippet") or {}).get("title") or "")
        for start in range(0, len(video_ids), 50):
            videos = self._get_json(
                f"{YOUTUBE_DATA_BASE}/videos",
                params={
                    "part": "snippet,statistics",
                    "id": ",".join(video_ids[start : start + 50]),
                    "maxResults": 50,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            self._store_videos(videos, channel_id, channel_title, episodes, totals)
        return True

    def _store_videos(
        self,
        videos: Dict[str, Any],
        channel_id: str,
        channel_title: str,
        episodes: list[tuple[int, date]],
        totals: Dict[str, int],
    ) -> None:
        for video in videos.get("items") or []:
            video_id = str(video.get("id") or "").strip()
            snippet = video.get("snippet") or {}
            published_at = str(snippet.get("publishedAt") or "").strip()
            if not video_id or len(published_at) < 10:
                continue
            try:
                published = date.fromisoformat(published_at[:10])
            except ValueError:
                continue
            episode_id = self.match_episode(published, episodes)
            statistics = video.get("statistics") or {}
            self._store(
                video_id=video_id,
                channel_id=channel_id,
                channel_title=channel_title,
                episode_id=episode_id,
                published_at=published_at[:10],
                title=str(snippet.get("title") or "")[:300],
                views=_integer(statistics.get("viewCount")),
                likes=_integer(statistics.get("likeCount")),
                comments=_integer(statistics.get("commentCount")),
            )
            totals["videos"] += 1
            if episode_id:
                totals["attributed"] += 1
            else:
                totals["unmatched"] += 1
        return True

    def _released_episodes(self) -> list[tuple[int, date]]:
        with connect_database(self.db_path) as conn:
            rows = conn.execute(
                """SELECT id, release_date FROM episodes
                   WHERE release_status = 'released' AND release_date IS NOT NULL
                     AND release_date != ''"""
            ).fetchall()
        episodes: list[tuple[int, date]] = []
        for episode_id, release_date in rows:
            try:
                episodes.append((int(episode_id), date.fromisoformat(str(release_date)[:10])))
            except (TypeError, ValueError):
                continue
        return episodes

    def _store(
        self,
        *,
        video_id: str,
        channel_id: str,
        channel_title: str,
        episode_id: Optional[int],
        published_at: str,
        title: str,
        views: Optional[int],
        likes: Optional[int],
        comments: Optional[int],
    ) -> None:
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with connect_database(self.db_path) as conn:
            conn.execute(
                """INSERT INTO youtube_video_attribution
                   (video_id, channel_id, channel_title, episode_id, published_at,
                    title, views, likes, comments, matched_by, captured_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'release-window', ?)
                   ON CONFLICT(video_id) DO UPDATE SET
                     channel_id=excluded.channel_id,
                     channel_title=excluded.channel_title,
                     episode_id=excluded.episode_id,
                     published_at=excluded.published_at,
                     title=excluded.title,
                     views=excluded.views,
                     likes=excluded.likes,
                     comments=excluded.comments,
                     captured_at=excluded.captured_at""",
                (
                    video_id,
                    channel_id,
                    channel_title,
                    episode_id,
                    published_at,
                    title,
                    views,
                    likes,
                    comments,
                    now,
                ),
            )
            conn.commit()

    def _get_json(
        self,
        url: str,
        *,
        params: Dict[str, Any],
        headers: Dict[str, str],
    ) -> Dict[str, Any]:
        response = self._http_get(url, params=params, headers=headers, timeout=20)
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}


def _integer(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return None
