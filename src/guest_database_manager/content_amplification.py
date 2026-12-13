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
import re
import sqlite3
from statistics import median
import textwrap
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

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
        return (
            _text(record.get("public_episode_url"))
            or _text(record.get("show_notes_url"))
            or "https://mirrortalkpodcast.com/listen/"
        )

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

    CARD_SIZES = {
        "instagram": (1080, 1350),
        "facebook": (1200, 630),
        "threads": (1080, 1080),
        "linkedin": (1200, 627),
        "bluesky": (1200, 675),
        "x": (1200, 675),
        "tiktok": (1080, 1350),
        "youtube": (1280, 720),
    }
    FONT_DIR = Path(__file__).resolve().parent / "static" / "fonts"
    SERIES_LABELS = {
        "confessions series", "mirror talk", "mirror talk soulful conversations",
    }
    PALETTE = {
        "ink": (13, 11, 17),
        "ink_warm": (38, 18, 24),
        "orange": (255, 100, 34),
        "orange_soft": (255, 132, 82),
        "peach": (255, 216, 199),
        "cream": (255, 248, 239),
        "muted": (201, 187, 176),
        "gold": (233, 189, 101),
    }

    def quote_card_png(self, episode_id: int, platform: str = "instagram") -> bytes:
        """Build an editorial, platform-sized episode card for social publishing."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        platform = _text(platform).lower() or "instagram"
        size = self.CARD_SIZES.get(platform, self.CARD_SIZES["instagram"])
        width, height = size

        title = (
            _text(record.get("published_title"))
            or _text(record.get("working_title"))
            or _text(record.get("episode_title"))
            or "Mirror Talk"
        )
        guest_raw = _text(record.get("guest_name"))
        guest_key = " ".join(re.sub(r"[^a-z0-9 ]+", " ", guest_raw.casefold()).split())
        is_series = guest_key in self.SERIES_LABELS
        guest = guest_raw if guest_raw and not is_series else ""
        category = _text(record.get("category"))
        description = _text(record.get("published_description")) or _text(record.get("topic"))
        description = " ".join(description.split())
        if description.casefold() == title.casefold():
            description = ""
        description = description[:240]
        if not description:
            description = "A slower, more honest conversation about the things that shape us."
        release_text = str(record.get("release_date") or "")[:10]
        try:
            release_day = datetime.fromisoformat(release_text).date()
        except ValueError:
            release_day = None
        recent = bool(release_day and (datetime.now(timezone.utc).date() - release_day).days <= 21)
        edition_label = "NEW EPISODE" if recent else "FROM THE ARCHIVE"

        image = self._card_background(size)
        draw = ImageDraw.Draw(image)
        if height > width:
            decor = Image.new("RGBA", size, (0, 0, 0, 0))
            decor_draw = ImageDraw.Draw(decor)
            decor_draw.text(
                (int(width * 0.58), int(height * 0.58)),
                "\u201c", font=self._card_font(360, serif=True),
                fill=(255, 100, 34, 34),
            )
            image = Image.alpha_composite(image, decor)
            draw = ImageDraw.Draw(image)
        margin = 82 if height > width else 68
        logo_path = Path(__file__).resolve().parent / "static" / "mirror-talk-logo.png"
        if logo_path.exists():
            try:
                logo = Image.open(logo_path).convert("RGBA")
                logo_size = 92 if height > width else 78
                logo = ImageOps.fit(logo, (logo_size, logo_size), method=Image.Resampling.LANCZOS)
                mask = Image.new("L", (logo_size, logo_size), 0)
                ImageDraw.Draw(mask).ellipse((0, 0, logo_size, logo_size), fill=255)
                image.paste(logo, (margin, margin), mask)
            except Exception:
                pass
        wordmark_font = self._card_font(30 if height > width else 26, weight="black")
        sub_font = self._card_font(15)
        draw.text((margin + 112, margin + 4), "MIRROR TALK", font=wordmark_font, fill=self.PALETTE["cream"])
        draw.text(
            (margin + 112, margin + 44), "SOULFUL CONVERSATIONS",
            font=sub_font, fill=self.PALETTE["muted"],
        )
        if height > width:
            pill_text = edition_label
            pill_font = self._card_font(16, weight="bold")
            pill_box = draw.textbbox((0, 0), pill_text, font=pill_font)
            pill_w = pill_box[2] + 38
            pill_x = width - margin - pill_w
            draw.rounded_rectangle(
                (pill_x, margin + 18, width - margin, margin + 68),
                radius=25, outline=self.PALETTE["orange"], width=2,
            )
            draw.text((pill_x + 19, margin + 33), pill_text, font=pill_font, fill=self.PALETTE["peach"])
            content_top = int(height * 0.25)
            content_width = width - 2 * margin
        else:
            content_top = int(height * 0.30)
            content_width = int(width * 0.55) - margin
        label = category.upper() if category else (guest_raw.upper() if is_series else "NEW CONVERSATION")
        eyebrow = label if height > width else f"{edition_label} · {label}"
        eyebrow_font = self._card_font(20, weight="bold")
        draw.text((margin, content_top), eyebrow[:52], font=eyebrow_font, fill=self.PALETTE["orange"])

        headline_size = 78 if height > width else 58
        while headline_size > 46:
            headline_font = self._card_font(headline_size, weight="bold", serif=True)
            lines = self._wrap_text(draw, title, headline_font, content_width)[:4]
            if len(lines) <= (3 if height > width else 3):
                break
            headline_size -= 6
        headline_font = self._card_font(headline_size, weight="bold", serif=True)
        lines = self._wrap_text(draw, title, headline_font, content_width)[:4]
        y = content_top + 44
        for line in lines:
            draw.text((margin, y), line, font=headline_font, fill=self.PALETTE["cream"])
            y += int(headline_size * 1.16)
        y += 18
        draw.line((margin, y, margin + 86, y), fill=self.PALETTE["gold"], width=3)
        y += 30

        guest_font = self._card_font(30 if height > width else 24, weight="bold")
        guest_line = f"with {guest[:52]}" if guest else ("A Mirror Talk series" if is_series else "")
        if guest_line:
            draw.text((margin, y), guest_line, font=guest_font, fill=self.PALETTE["peach"])
            y += int((30 if height > width else 24) * 1.55)

        footer_y = height - (170 if height > width else 82)
        if description:
            desc_font = self._card_font(31 if height > width else 23, serif=True)
            line_height = int((31 if height > width else 23) * 1.35)
            max_lines = 3 if height > width else 2
            space_lines = max(0, (footer_y - 38 - y) // max(1, line_height))
            max_lines = min(max_lines, space_lines)
            all_desc_lines = self._wrap_text(draw, description, desc_font, content_width)
            desc_lines = all_desc_lines[:max_lines]
            if len(all_desc_lines) > max_lines and desc_lines:
                desc_lines[-1] = desc_lines[-1].rstrip(" ,.;") + "…"
            for line in desc_lines:
                draw.text((margin, y), line, font=desc_font, fill=self.PALETTE["muted"])
                y += line_height

        if height > width:
            self._draw_waveform(draw, margin, footer_y - 46, 220, self.PALETTE["orange"])
        cta_font = self._card_font(18, weight="bold")
        site_font = self._card_font(28 if height > width else 22, weight="bold")
        draw.text(
            (margin, footer_y),
            "LISTEN WHEREVER YOU GET YOUR PODCASTS",
            font=cta_font, fill=self.PALETTE["orange"],
        )
        draw.text((margin, footer_y + 28), "mirrortalkpodcast.com", font=site_font, fill=self.PALETTE["cream"])

        if height <= width:
            panel_left = int(width * 0.61)
            panel_top = 56
            panel_bottom = height - 56
            panel = Image.new("RGBA", image.size, (0, 0, 0, 0))
            panel_draw = ImageDraw.Draw(panel)
            panel_draw.rounded_rectangle(
                (panel_left, panel_top, width - margin, panel_bottom),
                radius=28, fill=(43, 22, 28, 235), outline=(255, 132, 82, 120), width=2,
            )
            image = Image.alpha_composite(image, panel)
            draw = ImageDraw.Draw(image)
            glyph_font = self._card_font(250, serif=True)
            draw.text(
                (panel_left + 42, panel_top - 10),
                "\u201c", font=glyph_font, fill=self.PALETTE["orange"],
            )
            self._draw_waveform(
                draw, panel_left + 46, panel_bottom - 96,
                width - margin - panel_left - 92, self.PALETTE["gold"],
            )
            tagline_font = self._card_font(20, serif=True)
            tagline_lines = self._wrap_text(
                draw, "Soulful conversations for clarity & growth",
                tagline_font, width - margin - panel_left - 88,
            )
            tagline_y = panel_top + int((panel_bottom - panel_top) * 0.44)
            for line in tagline_lines[:2]:
                draw.text(
                    (panel_left + 44, tagline_y), line,
                    font=tagline_font, fill=self.PALETTE["muted"],
                )
                tagline_y += 28
            watermark_font = self._card_font(28, weight="black")
            draw.text(
                (panel_left + 44, panel_bottom - 58),
                "MIRROR TALK", font=watermark_font, fill=self.PALETTE["peach"],
            )

        output = BytesIO()
        image.save(output, format="PNG", optimize=True)
        return output.getvalue()

    @classmethod
    def _card_background(cls, size: tuple[int, int]) -> Image.Image:
        width, height = size
        image = Image.new("RGBA", size, cls.PALETTE["ink"])
        draw = ImageDraw.Draw(image)
        top = cls.PALETTE["ink"]
        bottom = cls.PALETTE["ink_warm"]
        for y in range(height):
            ratio = y / max(1, height - 1)
            color = tuple(int(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3))
            draw.line((0, y, width, y), fill=color)

        glow = Image.new("RGBA", size, (0, 0, 0, 0))
        glow_draw = ImageDraw.Draw(glow)
        glow_draw.ellipse(
            (int(-width * 0.25), int(height * 0.55), int(width * 1.15), int(height * 1.3)),
            fill=(255, 100, 34, 48),
        )
        glow = glow.filter(ImageFilter.GaussianBlur(120))
        image = Image.alpha_composite(image, glow)

        arcs = Image.new("RGBA", size, (0, 0, 0, 0))
        arc_draw = ImageDraw.Draw(arcs)
        for radius in range(width // 6, int(width * 1.1), width // 7):
            arc_draw.arc(
                (-radius, height - radius, radius, height + radius),
                200, 340, fill=(255, 244, 232, 12), width=2,
            )
        image = Image.alpha_composite(image, arcs)
        return image

    @staticmethod
    def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
        words = text.split()
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            box = draw.textbbox((0, 0), candidate, font=font)
            if box[2] <= max_width or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines

    @classmethod
    def _draw_waveform(cls, draw: ImageDraw.ImageDraw, x: int, y: int, width: int, color: tuple[int, int, int]) -> None:
        bars = 26
        gap = 5
        bar_width = max(2, int((width - gap * (bars - 1)) / bars))
        for index in range(bars):
            amplitude = 10 + int(22 * abs((index % 7) - 3) / 3) + (6 if index % 3 == 0 else 0)
            left = x + index * (bar_width + gap)
            draw.rounded_rectangle(
                (left, y - amplitude, left + bar_width, y + amplitude),
                radius=bar_width // 2, fill=color,
            )

    @classmethod
    def _card_font(cls, size: int, *, weight: str = "regular", serif: bool = False):
        def load(name: str):
            return ImageFont.truetype(str(cls.FONT_DIR / name), size)

        try:
            if serif:
                font = load("LibreBaskerville.ttf")
                try:
                    font.set_variation_by_axes([700 if weight in {"bold", "black"} else 400])
                except Exception:
                    pass
                return font
            return load({
                "regular": "Lato-Regular.ttf",
                "bold": "Lato-Bold.ttf",
                "black": "Lato-Black.ttf",
                "italic": "Lato-Italic.ttf",
            }.get(weight, "Lato-Regular.ttf"))
        except OSError:
            try:
                return ImageFont.load_default(size=size)
            except TypeError:
                return ImageFont.load_default()

    def quote_card_svg(self, episode_id: int) -> str:
        """Build an on-brand editorial quote card SVG from verified episode metadata."""
        record = self.episode_record(episode_id)
        if not record:
            raise ValueError("Episode not found.")
        title = (
            _text(record.get("published_title"))
            or _text(record.get("working_title"))
            or _text(record.get("episode_title"))
            or "Mirror Talk"
        )
        guest_raw = _text(record.get("guest_name"))
        guest_key = " ".join(re.sub(r"[^a-z0-9 ]+", " ", guest_raw.casefold()).split())
        is_series = guest_key in self.SERIES_LABELS
        guest = "" if is_series else guest_raw
        description = _text(record.get("published_description")) or _text(record.get("topic"))
        description = " ".join(description.split())
        if description.casefold() == title.casefold():
            description = ""
        category = _text(record.get("category"))
        label = category.upper() if category else (guest_raw.upper() if is_series else "NEW CONVERSATION")
        release_text = str(record.get("release_date") or "")[:10]
        try:
            release_day = datetime.fromisoformat(release_text).date()
        except ValueError:
            release_day = None
        edition_label = (
            "NEW EPISODE" if release_day and (datetime.now(timezone.utc).date() - release_day).days <= 21
            else "FROM THE ARCHIVE"
        )
        title_lines = textwrap.wrap(title, width=22)[:4]
        title_markup = "".join(
            f'<tspan x="112" dy="{0 if index == 0 else 82}">{html_escape(line)}</tspan>'
            for index, line in enumerate(title_lines)
        )
        guest_line = (
            "A Mirror Talk series" if is_series
            else (f"with {guest}" if guest else "")
        )
        desc_lines = textwrap.wrap(description, width=46)[:3] if description else []
        desc_markup = "".join(
            f'<tspan x="112" dy="{0 if index == 0 else 38}">{html_escape(line)}</tspan>'
            for index, line in enumerate(desc_lines)
        )
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1350" viewBox="0 0 1080 1350" role="img" aria-label="Mirror Talk episode card for {html_escape(title)}">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0.4" y2="1">
      <stop offset="0" stop-color="#0d0b11"/>
      <stop offset="1" stop-color="#2a1018"/>
    </linearGradient>
    <radialGradient id="glow" cx="0.7" cy="0.85" r="0.8">
      <stop offset="0" stop-color="#ff6422" stop-opacity="0.26"/>
      <stop offset="1" stop-color="#ff6422" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect width="1080" height="1350" fill="url(#bg)"/>
  <rect width="1080" height="1350" fill="url(#glow)"/>
  <text x="112" y="128" fill="#fff8ef" font-family="Helvetica, Arial, sans-serif" font-size="32" font-weight="800" letter-spacing="1">MIRROR TALK</text>
  <text x="112" y="160" fill="#c9bbb0" font-family="Helvetica, Arial, sans-serif" font-size="16" letter-spacing="3">SOULFUL CONVERSATIONS</text>
  <rect x="820" y="96" width="148" height="48" rx="24" fill="none" stroke="#ff6422" stroke-width="2"/>
  <text x="894" y="126" text-anchor="middle" fill="#ffd8c7" font-family="Helvetica, Arial, sans-serif" font-size="15" font-weight="700" letter-spacing="1">{edition_label}</text>
  <text x="112" y="330" fill="#ff6422" font-family="Helvetica, Arial, sans-serif" font-size="21" font-weight="700" letter-spacing="2">{html_escape(label[:54])}</text>
  <text x="112" y="420" fill="#fff8ef" font-family="Georgia, serif" font-size="70" font-weight="700">{title_markup}</text>
  <line x1="112" y1="760" x2="204" y2="760" stroke="#e9bd65" stroke-width="4"/>
  <text x="112" y="820" fill="#ffd8c7" font-family="Helvetica, Arial, sans-serif" font-size="32" font-weight="700">{html_escape(guest_line)}</text>
  <text x="112" y="880" fill="#c9bbb0" font-family="Georgia, serif" font-size="32">{desc_markup}</text>
  <text x="640" y="1000" fill="#ff6422" fill-opacity="0.22" font-family="Georgia, serif" font-size="340">“</text>
  <g fill="#ff6422">
    <rect x="112" y="1120" width="5" height="34" rx="2"/><rect x="125" y="1106" width="5" height="62" rx="2"/>
    <rect x="138" y="1112" width="5" height="50" rx="2"/><rect x="151" y="1094" width="5" height="86" rx="2"/>
    <rect x="164" y="1118" width="5" height="38" rx="2"/><rect x="177" y="1102" width="5" height="70" rx="2"/>
    <rect x="190" y="1116" width="5" height="42" rx="2"/><rect x="203" y="1098" width="5" height="78" rx="2"/>
    <rect x="216" y="1124" width="5" height="26" rx="2"/><rect x="229" y="1108" width="5" height="58" rx="2"/>
    <rect x="242" y="1114" width="5" height="46" rx="2"/><rect x="255" y="1096" width="5" height="82" rx="2"/>
  </g>
  <text x="112" y="1215" fill="#ff6422" font-family="Helvetica, Arial, sans-serif" font-size="18" font-weight="700" letter-spacing="1">LISTEN WHEREVER YOU GET YOUR PODCASTS</text>
  <text x="112" y="1258" fill="#fff8ef" font-family="Helvetica, Arial, sans-serif" font-size="30" font-weight="700">mirrortalkpodcast.com</text>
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

    SERIES_GUEST_LABELS = {
        "confessions series", "mirror talk", "mirror talk soulful conversations",
    }

    @classmethod
    def _drafts(
        cls,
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
        guest_raw = _text(guest_name)
        guest_key = " ".join(re.sub(r"[^a-z0-9 ]+", " ", guest_raw.casefold()).split())
        is_series = guest_key in cls.SERIES_GUEST_LABELS
        guest = "" if is_series else guest_raw
        summary = " ".join(_text(copy_assist.get("summary")).split())
        social = " ".join(_text(copy_assist.get("social_caption")).split())
        quote = " ".join(_text(copy_assist.get("quote_pull")).split())
        description = " ".join((_text(episode.get("published_description")) or _text(episode.get("topic"))).split())

        def clean_sentence(value: str, limit: int = 220) -> str:
            value = re.sub(r"^new on mirror talk:\s*", "", value, flags=re.I).strip()
            value = re.sub(rf"^{re.escape(guest_raw)}\s+joins us\s+(to\s+)?", "", value, flags=re.I)
            value = value.replace("Confessions Series joins us to ", "This Confessions Series episode explores ")
            value = re.sub(r"\s+", " ", value).strip()
            if len(value) > limit:
                value = value[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;") + "…"
            return value

        hook_source = quote or description or social or summary or title
        hook = clean_sentence(hook_source, 150)
        body = "" if is_series else clean_sentence(social or summary or description, 240)
        if body.casefold() == hook.casefold():
            body = ""
        body = re.sub(rf"^{re.escape(title)}[.!:]?\s*", "", body, flags=re.I)
        if body.casefold().startswith(title[:40].casefold()) and ". " in body:
            body = body.split(". ", 1)[1]
        body = re.sub(r"\bexplores explore\b", "explores", body)
        body = re.sub(r"\s+", " ", body).strip()
        if not body:
            body = "A slower, more honest conversation about the things that shape us."

        category_label = _text(category)
        category_tag = "#" + "".join(part for part in category_label.title() if part.isalnum()) if category_label else ""
        base_tags = ["#MirrorTalk"]
        if category_tag:
            base_tags.append(category_tag)
        base_tags.append("#SoulfulConversations")
        if is_series:
            series_tag = "#" + "".join(part for part in guest_raw.title() if part.isalnum())
            if series_tag and series_tag not in base_tags:
                base_tags.append(series_tag)
        theme_tags = {
            "healing": "#Healing", "spirituality": "#FaithAndGrowth", "relationships": "#Relationships",
            "personal development": "#PersonalGrowth", "leadership": "#Leadership",
            "entrepreneurship": "#Entrepreneurship", "health": "#Wellbeing",
        }
        if category_label.casefold() in theme_tags and theme_tags[category_label.casefold()] not in base_tags:
            base_tags.append(theme_tags[category_label.casefold()])

        def hashtags(limit: int) -> str:
            return " ".join(base_tags[:limit])

        series_line = f"A {guest_raw} episode of Mirror Talk." if is_series else (f"with {guest}" if guest else "")
        guest_line = "" if is_series else (f"With {guest}." if guest else "")
        episode_id = int(episode.get("id") or 0)

        def short_link(platform: str) -> str:
            tracked = links.get(platform) or ""
            if episode_id and "/r/amplify?" in tracked:
                return tracked.split("/r/amplify?", 1)[0].rstrip("/") + f"/l/{episode_id}/{platform}"
            return tracked or "https://mirrortalkpodcast.com"

        link_linkedin = short_link("linkedin")
        link_facebook = short_link("facebook")
        link_threads = short_link("threads")
        link_bluesky = short_link("bluesky")
        link_x = short_link("x")
        link_youtube = short_link("youtube")

        instagram_parts = [f"“{hook}”" if hook and not hook.startswith("“") else hook]
        identity_line = series_line if is_series else guest_line
        if identity_line:
            instagram_parts.append(identity_line)
        if body:
            instagram_parts.append(body)
        instagram_parts.append("🎧 Listen to the full conversation — link in bio.")
        instagram = "\n\n".join(part for part in instagram_parts if part) + f"\n\n{hashtags(4)}"

        tiktok_parts = [hook, guest_line or series_line, "Full conversation — link in bio."]
        tiktok = "\n\n".join(part for part in tiktok_parts if part) + f"\n\n{hashtags(3)}"

        identity_line = series_line if is_series else guest_line
        linkedin_body = body or (
            f"A grounded conversation about {category_label.lower() if category_label else 'the human questions behind the work'}."
        )
        linkedin = (
            f"{hook}\n\n"
            + (f"{identity_line}\n\n" if identity_line else "")
            + f"{linkedin_body}\n\n"
            f"If this topic is close to your work, listen here: {link_linkedin}\n\n"
            f"{hashtags(3)}"
        )
        facebook_parts = [hook, series_line or guest_line, body, f"Listen here: {link_facebook}"]
        facebook = "\n\n".join(part for part in facebook_parts if part) + f"\n\n{hashtags(3)}"
        threads_parts = [hook, series_line or guest_line, body[:160] if body else "", f"Listen: {link_threads}"]
        threads = "\n\n".join(part for part in threads_parts if part) + f"\n\n{hashtags(2)}"
        bluesky_suffix = f" Listen: {link_bluesky} #MirrorTalk"
        bluesky_prefix = " ".join(f"{hook} {series_line or guest_line} {body[:70] if body else ''}".split())
        bluesky = (bluesky_prefix[: max(0, 300 - len(bluesky_suffix))].rstrip() + bluesky_suffix)[:300]
        x_suffix = f" Listen: {link_x}"
        x_thread = (hook[: max(0, 280 - len(x_suffix))].rstrip() + x_suffix)[:280]
        youtube = (
            f"{title}\n\n"
            f"{body or summary or hook}\n\n"
            f"{series_line + ' ' if series_line else ''}"
            f"Listen or watch: {link_youtube}\n\n"
            "Mirror Talk: Soulful Conversations explores faith, resilience, purpose, relationships, "
            "healing, and personal growth through honest, human conversations."
        )
        newsletter = (
            f"{hook}\n\n"
            f"{body or summary}\n\n"
            f"Listen: {short_link('guest')}"
        )
        guest_kit = (
            f"Guest co-promotion kit for {guest or guest_raw or 'our guest'}:\n\n"
            f"Short caption: {instagram.split('🎧')[0].strip()}\n\n"
            f"Newsletter blurb: {newsletter}\n\n"
            f"Link: {short_link('guest')}\n\n"
            "Suggested ask: share the episode with one sentence about why the conversation mattered to you."
        )
        return {
            "linkedin": linkedin.strip(),
            "instagram": instagram.strip(),
            "tiktok": tiktok.strip(),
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
