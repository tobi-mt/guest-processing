"""First-party amplification funnel: bot-filtered clicks, landing views and signups."""

from __future__ import annotations

from datetime import date, datetime, timezone
from html import escape as html_escape
import hashlib
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode, urlsplit

import requests

from guest_database_manager.db_connection import connect_database
from guest_database_manager.social_copy_quality import clean_episode_title, display_guest_name
from guest_database_manager.social_text import clean_post_text, plain_line

LISTEN_PAGE_CSP = (
    "default-src 'none'; img-src https: data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; media-src https:; connect-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
SPOTIFY_REDIRECT_HOSTS = {"podcasters.spotify.com", "creators.spotify.com"}
_DEV_VISITOR_SECRET = secrets.token_urlsafe(32)

BOT_UA_PATTERN = re.compile(
    r"(bot|crawler|spider|slurp|preview|fetch|monitor|uptime|pingdom|headless|"
    r"facebookexternalhit|meta-externalagent|twitterbot|linkedinbot|slackbot|"
    r"discordbot|telegrambot|whatsapp|skype|googlebot|bingbot|duckduckbot|"
    r"baiduspider|yandex|python-requests|curl/|wget/|axios|go-http-client|"
    r"okhttp|postman|insomnia|libwww|scrapy|phantomjs|playwright|puppeteer)",
    re.IGNORECASE,
)

EVENT_TYPES = (
    "click", "landing_view", "listen_click", "follow_click",
    "subscribe_click", "email_signup", "player_play", "share_click",
)

PLATFORM_FALLBACKS = {
    "spotify": "https://open.spotify.com/show/0trwqguYCic32smqh3Ny60",
    "apple_podcasts": "https://podcasts.apple.com/podcast/mirror-talk/id1518394292",
    "youtube": "https://www.youtube.com/@mirrortalkpodcast",
    "rss": "https://anchor.fm/s/261b1464/podcast/rss",
}

EMAIL_PATTERN = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$")


def is_bot_user_agent(user_agent: Optional[str]) -> bool:
    value = str(user_agent or "").strip()
    if not value or len(value) < 8:
        return True
    return bool(BOT_UA_PATTERN.search(value))


def normalized_visitor_hash(
    *, cookie_value: str, ip: str, user_agent: str, salt: str = ""
) -> str:
    """Hash a visitor identifier; never store raw IP addresses or user agents."""
    secret = (
        salt
        or os.environ.get("MIRROR_TALK_SOCIAL_TOKEN_KEY", "").strip()
        or os.environ.get("MIRROR_TALK_DASHBOARD_SESSION_SECRET", "").strip()
        or _DEV_VISITOR_SECRET
    )
    material = (
        f"cookie:{cookie_value.strip()}" if cookie_value.strip()
        else f"ipua:{str(ip or '').strip()}|{str(user_agent or '').strip()}"
    )
    return hashlib.sha256(f"{secret}|{material}".encode("utf-8")).hexdigest()[:32]


def normalize_email(email: Any) -> str:
    return str(email or "").strip().casefold()


def is_valid_subscriber_email(email: Any) -> bool:
    value = str(email or "").strip()
    return bool(value and len(value) <= 254 and EMAIL_PATTERN.match(value))


class FunnelStore:
    """Persist and summarize first-party landing, follow and subscriber events."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def platform_links(self) -> Dict[str, str]:
        links = dict(PLATFORM_FALLBACKS)
        try:
            with connect_database(self.db_path) as conn:
                for key in ("spotify", "apple_podcasts", "youtube", "rss"):
                    row = conn.execute(
                        "SELECT listing_url FROM podcast_platform_registry WHERE platform_key = ?",
                        (key,),
                    ).fetchone()
                    url = str(row[0] or "").strip() if row else ""
                    if url.startswith("https://"):
                        links[key] = url
        except Exception:
            pass
        return links

    def record_landing_view(
        self, *, episode_id: int, platform: str = "", campaign: str = "",
        visitor_hash: str = "", is_bot: bool = False,
    ) -> bool:
        return self._record_simple(
            event_type="landing_view", episode_id=episode_id, platform=platform,
            campaign=campaign, target="", visitor_hash=visitor_hash,
            is_bot=is_bot, unique_per_day=True,
        )

    def record_action(
        self, *, event_type: str, episode_id: int, platform: str = "",
        campaign: str = "", target: str = "", visitor_hash: str = "",
        is_bot: bool = False, metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if event_type not in EVENT_TYPES or event_type in {"click", "email_signup"}:
            return False
        return self._record_simple(
            event_type=event_type, episode_id=episode_id, platform=platform,
            campaign=campaign, target=target, visitor_hash=visitor_hash,
            is_bot=is_bot, metadata=metadata, unique_per_day=True,
        )

    def _record_simple(
        self, *, event_type: str, episode_id: int, platform: str, campaign: str,
        target: str, visitor_hash: str, is_bot: bool,
        metadata: Optional[Dict[str, Any]] = None, unique_per_day: bool = True,
    ) -> bool:
        unique = not is_bot
        today = date.today().isoformat()
        with connect_database(self.db_path) as conn:
            if unique and visitor_hash:
                if unique_per_day:
                    duplicate = conn.execute(
                        """SELECT 1 FROM funnel_events
                           WHERE event_type = ? AND visitor_hash = ?
                             AND COALESCE(episode_id, 0) = ? AND platform = ? AND target = ?
                             AND DATE(created_at) = ? AND is_bot = 0 AND is_unique = 1 LIMIT 1""",
                        (event_type, visitor_hash, int(episode_id or 0), platform, target, today),
                    ).fetchone()
                else:
                    duplicate = conn.execute(
                        """SELECT 1 FROM funnel_events
                           WHERE event_type = ? AND visitor_hash = ?
                             AND COALESCE(episode_id, 0) = ? AND platform = ? AND target = ?
                             AND is_bot = 0 AND is_unique = 1 LIMIT 1""",
                        (event_type, visitor_hash, int(episode_id or 0), platform, target),
                    ).fetchone()
                unique = duplicate is None
            conn.execute(
                """INSERT INTO funnel_events
                   (event_type, episode_id, platform, campaign, target, visitor_hash,
                    is_bot, is_unique, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event_type, int(episode_id) if episode_id else None,
                    plain_line(platform)[:40], plain_line(campaign)[:120],
                    plain_line(target)[:200], plain_line(visitor_hash)[:64],
                    1 if is_bot else 0, 1 if unique else 0,
                    json.dumps(metadata or {}, ensure_ascii=False),
                ),
            )
            conn.commit()
        return unique

    def subscribe(
        self, *, email: Any, name: Any = "", episode_id: int = 0,
        source: str = "listen-page", visitor_hash: str = "", is_bot: bool = False,
        campaign: str = "newsletter", cta_arm: str = "", platform: str = "email",
    ) -> Dict[str, Any]:
        if is_bot:
            return {"status": "ignored"}
        address = str(email or "").strip()
        if not is_valid_subscriber_email(address):
            raise ValueError("Enter a valid email address.")
        normalized = normalize_email(address)
        subscriber_name = plain_line(name)[:160]
        resolved_campaign = plain_line(campaign)[:120] or "newsletter"
        resolved_cta_arm = plain_line(cta_arm).lower()
        if resolved_cta_arm not in {"listen_only", "subscribe_alerts"}:
            resolved_cta_arm = ""
        resolved_platform = plain_line(platform).lower()[:40] or "email"
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            existing = conn.execute(
                "SELECT id, status FROM newsletter_subscribers WHERE normalized_email = ?",
                (normalized,),
            ).fetchone()
            if existing:
                if str(existing["status"] or "").strip().lower() == "unsubscribed":
                    return {"status": "unsubscribed", "new": False}
                if str(existing["status"] or "").strip().lower() == "subscribed":
                    return {"status": "already_subscribed", "new": False}
            conn.execute(
                "UPDATE newsletter_confirmations SET status = 'expired' WHERE normalized_email = ? AND status = 'pending'",
                (normalized,),
            )
            conn.execute(
                """INSERT INTO newsletter_confirmations
                   (token_hash, email, normalized_email, name, source, visitor_hash, episode_id,
                    campaign, cta_arm, platform, status, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', datetime('now', '+24 hours'))""",
                (
                    token_hash, address[:254], normalized, subscriber_name,
                    plain_line(source)[:80] or "listen-page", plain_line(visitor_hash)[:64],
                    int(episode_id) if episode_id else None, resolved_campaign,
                    resolved_cta_arm, resolved_platform,
                ),
            )
            conn.commit()
        return {"status": "pending_confirmation", "new": False, "confirmation_token": token}

    def confirm_subscription(self, token: str) -> Dict[str, Any]:
        """Consume one-time confirmation token and only then create/activate the subscriber."""
        normalized_token = plain_line(token)
        if len(normalized_token) < 20:
            raise ValueError("This confirmation link is invalid or incomplete.")
        token_hash = hashlib.sha256(normalized_token.encode("utf-8")).hexdigest()
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            confirmation = conn.execute(
                "SELECT * FROM newsletter_confirmations WHERE token_hash = ?", (token_hash,)
            ).fetchone()
            if not confirmation:
                raise ValueError("This confirmation link is invalid or has expired.")
            if confirmation["status"] == "confirmed":
                return {"status": "already_confirmed", "new": False}
            if confirmation["status"] != "pending" or str(confirmation["expires_at"] or "") <= datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"):
                conn.execute("UPDATE newsletter_confirmations SET status = 'expired' WHERE id = ?", (int(confirmation["id"]),))
                conn.commit()
                raise ValueError("This confirmation link has expired. Please request a fresh one.")
            existing = conn.execute(
                "SELECT id, status FROM newsletter_subscribers WHERE normalized_email = ?",
                (confirmation["normalized_email"],),
            ).fetchone()
            created = False
            if existing:
                if str(existing["status"] or "").lower() == "unsubscribed":
                    conn.execute("UPDATE newsletter_confirmations SET status = 'expired' WHERE id = ?", (int(confirmation["id"]),))
                    conn.commit()
                    raise ValueError("This address is unsubscribed and cannot be re-subscribed from a public form.")
                subscriber_id = int(existing["id"])
                conn.execute(
                    """UPDATE newsletter_subscribers
                       SET email = ?, name = CASE WHEN ? != '' THEN ? ELSE name END,
                           source = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                    (confirmation["email"], confirmation["name"], confirmation["name"], confirmation["source"], subscriber_id),
                )
            else:
                cursor = conn.execute(
                    """INSERT INTO newsletter_subscribers
                       (email, normalized_email, name, source, status, consent_basis, visitor_hash)
                       VALUES (?, ?, ?, ?, 'subscribed', 'double_opt_in', ?)""",
                    (
                        confirmation["email"], confirmation["normalized_email"], confirmation["name"],
                        confirmation["source"], confirmation["visitor_hash"],
                    ),
                )
                subscriber_id = int(cursor.lastrowid)
                created = True
            conn.execute(
                """UPDATE newsletter_confirmations
                   SET status = 'confirmed', confirmed_at = CURRENT_TIMESTAMP, subscriber_id = ? WHERE id = ?""",
                (subscriber_id, int(confirmation["id"])),
            )
            signup_meta = {
                "source": confirmation["source"],
                "source_platform": confirmation["platform"],
                "subscriber_new": created,
                "email_domain": confirmation["normalized_email"].split("@", 1)[-1],
                "double_opt_in": True,
            }
            if confirmation["cta_arm"]:
                signup_meta["cta_arm"] = confirmation["cta_arm"]
            conn.execute(
                """INSERT INTO funnel_events
                   (event_type, episode_id, platform, campaign, target, visitor_hash,
                    is_bot, is_unique, metadata_json)
                   VALUES ('email_signup', ?, ?, ?, 'listen-page', ?, 0, ?, ?)""",
                (
                    int(confirmation["episode_id"]) if confirmation["episode_id"] else None,
                    confirmation["platform"], confirmation["campaign"],
                    confirmation["visitor_hash"], 1 if created else 0,
                    json.dumps(signup_meta, ensure_ascii=False),
                ),
            )
            conn.commit()
        return {
            "status": "confirmed", "new": created, "email": confirmation["email"], "name": confirmation["name"],
            "episode_id": int(confirmation["episode_id"] or 0), "campaign": confirmation["campaign"],
            "cta_arm": confirmation["cta_arm"], "source_platform": confirmation["platform"],
        }

    def summary(self) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            click_rows = [dict(row) for row in conn.execute(
                """SELECT platform,
                          SUM(CASE WHEN is_bot = 0 AND is_unique = 1 THEN 1 ELSE 0 END) AS unique_valid,
                          SUM(CASE WHEN is_bot = 1 THEN 1 ELSE 0 END) AS bots,
                          SUM(CASE WHEN is_bot = 0 AND is_unique = 0 THEN 1 ELSE 0 END) AS duplicates,
                          COUNT(*) AS raw
                   FROM amplification_clicks GROUP BY platform"""
            ).fetchall()]
            event_rows = [dict(row) for row in conn.execute(
                """SELECT event_type, platform,
                          SUM(CASE WHEN is_bot = 0 AND is_unique = 1 THEN 1 ELSE 0 END) AS unique_valid,
                          SUM(CASE WHEN is_bot = 1 THEN 1 ELSE 0 END) AS bots,
                          SUM(CASE WHEN is_bot = 0 AND is_unique = 0 THEN 1 ELSE 0 END) AS duplicates,
                          COUNT(*) AS raw
                   FROM funnel_events GROUP BY event_type, platform"""
            ).fetchall()]
            subscribers = int(conn.execute(
                "SELECT COUNT(*) FROM newsletter_subscribers WHERE status = 'subscribed'"
            ).fetchone()[0])
            latest_subscriber = conn.execute(
                "SELECT MAX(created_at) FROM newsletter_subscribers"
            ).fetchone()[0]
        totals = {name: {"unique_valid": 0, "bots": 0, "duplicates": 0, "raw": 0}
                  for name in EVENT_TYPES}
        by_platform: Dict[str, Dict[str, int]] = {}
        for row in click_rows:
            platform = str(row["platform"] or "unknown")
            bucket = totals["click"]
            for key in ("unique_valid", "bots", "duplicates", "raw"):
                bucket[key] += int(row[key] or 0)
            by_platform.setdefault(platform, {})["click"] = int(row["unique_valid"] or 0)
        for row in event_rows:
            event = str(row["event_type"])
            if event not in totals or event == "click":
                continue
            platform = str(row["platform"] or "unknown")
            bucket = totals[event]
            for key in ("unique_valid", "bots", "duplicates", "raw"):
                bucket[key] += int(row[key] or 0)
            by_platform.setdefault(platform, {})[event] = int(row["unique_valid"] or 0)
        clicks = totals["click"]["unique_valid"]
        views = totals["landing_view"]["unique_valid"]
        listens = totals["listen_click"]["unique_valid"]
        follows = totals["follow_click"]["unique_valid"]
        signups = totals["email_signup"]["unique_valid"]
        player_plays = totals["player_play"]["unique_valid"]
        shares = totals["share_click"]["unique_valid"]

        def rate(numerator: int, denominator: int) -> Optional[float]:
            if denominator <= 0:
                return None
            return round(numerator * 100.0 / denominator, 1)

        return {
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "events": totals,
            "by_platform": dict(sorted(by_platform.items())),
            "newsletter_subscribers": subscribers,
            "latest_subscriber_at": latest_subscriber,
            "conversion_rates_pct": {
                "click_to_landing_view": rate(views, clicks),
                "landing_to_listen_click": rate(listens, views),
                "landing_to_follow_click": rate(follows, views),
                "landing_to_email_signup": rate(signups, views),
                "landing_to_player_play": rate(player_plays, views),
                "landing_to_share_click": rate(shares, views),
            },
            "note": (
                "Unique, bot-filtered first-party events only. Email addresses are never "
                "returned by this summary and raw IP addresses are never stored."
            ),
        }


def canonical_spotify_episode_url(url: str, *, timeout: float = 12.0) -> str:
    """Resolve a Spotify for Podcasters/Creators link to its canonical episode URL."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if (parts.hostname or "").lower() not in SPOTIFY_REDIRECT_HOSTS:
        return ""
    if not parts.path.startswith("/pod/"):
        return ""
    try:
        response = requests.get(
            raw,
            allow_redirects=True,
            timeout=timeout,
            stream=True,
            headers={"User-Agent": "MirrorTalkLinkResolver/1.0"},
        )
        final_url = str(response.url or "")
        response.close()
    except requests.RequestException:
        return ""
    try:
        final = urlsplit(final_url)
    except ValueError:
        return ""
    if (final.hostname or "").lower() not in {"open.spotify.com", "play.spotify.com"}:
        return ""
    match = re.search(r"/episode/([A-Za-z0-9]+)", final.path)
    return f"https://open.spotify.com/episode/{match.group(1)}" if match else ""


def render_listen_page(
    record: Dict[str, Any], *, platform_links: Dict[str, str], subscribed: bool = False,
    cta_arm: str = "", campaign: str = "", episode_url: str = "", share_url: str = "",
    source_platform: str = "",
) -> str:
    """Render the premium owned-audience listen/share page for one episode."""
    episode_id = int(record.get("id") or 0)
    resolved_cta_arm = plain_line(cta_arm).lower()
    if resolved_cta_arm not in {"listen_only", "subscribe_alerts"}:
        resolved_cta_arm = ""
    resolved_campaign = plain_line(campaign)[:120]
    # Carry the originating campaign/social source through every post-landing
    # action so per-platform conversion is measurable. Unknown values fall back
    # to "landing" rather than being reflected as arbitrary text.
    candidate_source = plain_line(source_platform).lower()
    resolved_source = (
        candidate_source
        if re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,39}", candidate_source or "")
        else "landing"
    )
    raw_title = plain_line(
        record.get("published_title") or record.get("episode_title") or "Mirror Talk"
    ) or "Mirror Talk"
    guest_raw = plain_line(record.get("guest_name"))
    title = clean_episode_title(raw_title, guest_raw) or ""
    if guest_raw:
        stripped = re.sub(
            r"\s*\((?:with|featuring)\s+[^)]*\)\s*$", "", raw_title, flags=re.IGNORECASE
        ).strip()
        if stripped and (not title or len(stripped) < len(title) <= len(raw_title)):
            title = clean_episode_title(stripped, guest_raw) or stripped
    if not title:
        title = raw_title or "Mirror Talk"
    guest = display_guest_name(guest_raw)
    category = plain_line(record.get("category"))
    description = clean_post_text(record.get("published_description") or "", keep_paragraphs=False)
    if len(description) > 420:
        description = description[:417].rsplit(" ", 1)[0] + "…"
    meta_description = description or f"Listen to {title} on Mirror Talk: Soulful Conversations."
    if len(meta_description) > 200:
        meta_description = meta_description[:197].rsplit(" ", 1)[0] + "…"
    artwork = plain_line(record.get("rss_artwork_url"))
    if not (artwork.startswith("https://") or artwork.startswith("http://")):
        artwork = ""
    audio_url = plain_line(record.get("audio_enclosure_url"))
    if not audio_url.startswith("https://"):
        audio_url = ""
    try:
        duration_seconds = int(record.get("rss_duration_seconds") or 0)
    except (TypeError, ValueError):
        duration_seconds = 0
    duration_label = f"{max(1, round(duration_seconds / 60))} min listen" if duration_seconds > 0 else ""
    iso_duration = f"PT{duration_seconds}S" if duration_seconds > 0 else ""
    release_date = plain_line(record.get("release_date"))[:10]
    canonical_page = plain_line(share_url) or f"https://mirrortalkpodcast.com/listen/{episode_id}"
    primary_params = {
        "event": "listen_click", "episode": episode_id,
        "platform": resolved_source, "target": "primary",
    }
    if resolved_campaign:
        primary_params["campaign"] = resolved_campaign
    def tracking_link(event_name: str, target: str, platform: str = resolved_source) -> str:
        params = {
            "event": event_name,
            "episode": episode_id,
            "platform": platform,
            "target": target,
            "respond": "json",
        }
        if resolved_campaign:
            params["campaign"] = resolved_campaign
        return "/go?" + urlencode(params)

    primary = "/go?" + urlencode(primary_params)
    track_url = tracking_link("listen_click", "player")
    play_track_url = tracking_link("player_play", "player")
    canonical_episode = plain_line(episode_url)
    spotify_episode = bool(
        re.match(r"^https://open\.spotify\.com/(?:intl-[a-z]{2}/)?episode/", canonical_episode)
    )

    def follow(label: str, key: str) -> str:
        url = platform_links.get(key, "")
        if not url:
            return ""
        href = "/go?" + urlencode({
            "event": "follow_click", "episode": episode_id, "platform": key,
            "target": f"{key}_follow",
        })
        return f'<a class="share-button" href="{html_escape(href, quote=True)}">{html_escape(label)}</a>'

    share_text = title + (f" with {guest}" if guest else "") + " — Mirror Talk"
    share_title = f"{title} | Mirror Talk"
    encoded_url = urlencode({"url": canonical_page})
    share_links = (
        (
            "X",
            "Share on X",
            "https://twitter.com/intent/tweet?" + urlencode({"text": share_text, "url": canonical_page}),
            "share_x",
        ),
        (
            "Facebook",
            "Share on Facebook",
            "https://www.facebook.com/sharer/sharer.php?" + encoded_url,
            "share_facebook",
        ),
        (
            "LinkedIn",
            "Share on LinkedIn",
            "https://www.linkedin.com/sharing/share-offsite/?" + encoded_url,
            "share_linkedin",
        ),
        (
            "WhatsApp",
            "Share on WhatsApp",
            "https://wa.me/?" + urlencode({"text": f"{share_text} {canonical_page}"}),
            "share_whatsapp",
        ),
        (
            "Email",
            "Share by email",
            "mailto:?" + urlencode({"subject": share_title, "body": f"{share_text}\n\n{canonical_page}"}),
            "share_email",
        ),
    )
    share_buttons = "".join(
        f'<a class="share-button" href="{html_escape(href, quote=True)}"'
        + f' data-track="{html_escape(tracking_link("share_click", key), quote=True)}"'
        + (' target="_blank" rel="noopener noreferrer"' if href.startswith("http") else "")
        + f">{html_escape(label)}</a>"
        for label, _aria, href, key in share_links
    )
    copy_block = (
        '<button class="share-button" type="button" data-copy-url="'
        + html_escape(canonical_page, quote=True)
        + '" data-track="'
        + html_escape(tracking_link("share_click", "copy_link"), quote=True)
        + '"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 9h10v11H9V9Zm-4 2V4h10v2H7v5H5Z"/></svg><span>Copy link</span></button>'
    )
    native_share = (
        f'<button class="share-button" type="button" data-native-share hidden '
        f'data-share-url="{html_escape(canonical_page, quote=True)}" '
        f'data-share-title="{html_escape(share_title, quote=True)}" '
        f'data-share-text="{html_escape(share_text, quote=True)}" '
        f'data-track="{html_escape(tracking_link("share_click", "native_share"), quote=True)}">'
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3 7 8h3v7h4V8h3l-5-5Zm-7 13v4h14v-4h-2v2H7v-2H5Z"/></svg>'
        "<span>Share…</span></button>"
    )
    platform_buttons = "".join(
        item for item in (
            follow("Follow on Spotify", "spotify"),
            follow("Apple Podcasts", "apple_podcasts"),
            follow("Subscribe on YouTube", "youtube"),
            follow("RSS", "rss"),
        ) if item
    )
    if artwork:
        image_html = (
            f'<img class="cover" src="{html_escape(artwork, quote=True)}" '
            f'alt="{html_escape(title, quote=True)} episode artwork" width="600" height="600" '
            'loading="eager" decoding="async" fetchpriority="high" itemprop="image">'
        )
    else:
        image_html = (
            '<div class="cover placeholder" aria-hidden="true">'
            '<img src="/static/mirror-talk-logo.png" alt="" width="108" height="108">'
            "<span>Mirror Talk</span></div>"
        )
    ambient_html = (
        f'<div class="ambient" aria-hidden="true"><img src="{html_escape(artwork, quote=True)}" alt=""></div>'
        if artwork else '<div class="ambient" aria-hidden="true"></div>'
    )
    primary_inner = (
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5L8 5.5Z"/></svg>'
        "Listen to this episode"
    )
    if audio_url:
        primary_html = (
            f'<a class="button" href="#episode-player" data-play-episode '
            f'data-fallback="{html_escape(primary, quote=True)}">{primary_inner}</a>'
        )
    else:
        primary_html = f'<a class="button" href="{html_escape(primary, quote=True)}">{primary_inner}</a>'
    spotify_primary = ""
    if spotify_episode:
        spotify_params = {
            "event": "listen_click", "episode": episode_id,
            "platform": resolved_source, "target": "spotify",
        }
        if resolved_campaign:
            spotify_params["campaign"] = resolved_campaign
        spotify_primary = (
            f'<a class="button secondary" href="{html_escape("/go?" + urlencode(spotify_params), quote=True)}">'
            "Listen on Spotify</a>"
        )
    player_html = ""
    if audio_url:
        duration_html = (
            f'<span class="player-duration" data-player-duration>{html_escape(duration_label)}</span>'
            if duration_label else '<span class="player-duration" data-player-duration></span>'
        )
        player_html = f"""
      <div class="player-wrap">
        <audio class="native-audio" data-episode-audio controls preload="metadata" src="{html_escape(audio_url, quote=True)}" data-track="{html_escape(track_url, quote=True)}" data-play-track="{html_escape(play_track_url, quote=True)}">
          Your browser cannot play audio here. <a href="{html_escape(primary, quote=True)}">Listen to this episode</a>.
        </audio>
        <div class="player-card" data-player hidden>
          <button type="button" class="player-play" data-player-toggle aria-label="Play episode">
            <svg class="icon-play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5L8 5.5Z"/></svg>
            <svg class="icon-pause" viewBox="0 0 24 24" aria-hidden="true"><path d="M7 5h3.5v14H7V5Zm6.5 0H17v14h-3.5V5Z"/></svg>
          </button>
          <div class="player-body">
            <div class="player-top">
              <span class="player-label">Listen on this page</span>
              <span class="player-time" data-player-time>{html_escape(duration_label or "Episode audio")}</span>
            </div>
            <input class="player-seek" type="range" min="0" max="100" step="0.1" value="0" data-player-seek aria-label="Seek in episode" disabled>
            <div class="player-bottom">
              <span class="player-current" data-player-current>0:00</span>
              <div class="player-tools">
                <button type="button" class="player-tool" data-skip="-15" aria-label="Back 15 seconds">−15s</button>
                <button type="button" class="player-tool" data-skip="15" aria-label="Forward 15 seconds">+15s</button>
                <button type="button" class="player-tool" data-speed aria-label="Playback speed">1×</button>
              </div>
              {duration_html}
            </div>
          </div>
        </div>
      </div>"""
    og_image = (
        f'<meta property="og:image" content="{html_escape(artwork, quote=True)}">'
        f'<meta name="twitter:image" content="{html_escape(artwork, quote=True)}">'
        if artwork else ""
    )
    twitter_card = "summary_large_image" if artwork else "summary"
    category_chip = (
        f'<span class="chip">{html_escape(category[:40])}</span>' if category else ""
    )
    guest_html = (
        f'<p class="guest-line" itemprop="actor">{html_escape("with " + guest)}</p>' if guest else ""
    )
    description_html = (
        f'<p class="lede" itemprop="description">{html_escape(description)}</p>' if description else ""
    )
    duration_meta = (
        f'<meta itemprop="duration" content="{html_escape(iso_duration, quote=True)}">' if iso_duration else ""
    )
    date_meta = (
        f'<meta itemprop="datePublished" content="{html_escape(release_date, quote=True)}">' if release_date else ""
    )
    notice = (
        '<p class="notice subscribe-notice" role="status">You are subscribed. Look out for the next Mirror Talk episode.</p>'
        if subscribed else ""
    )
    channel_bits = ["Mirror Talk"]
    if duration_label:
        channel_bits.append(duration_label)
    channel_chip = " · ".join(channel_bits)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_escape(title)} | Mirror Talk</title>
<meta name="description" content="{html_escape(meta_description, quote=True)}">
<meta name="theme-color" content="#120c19">
<link rel="canonical" href="{html_escape(canonical_page, quote=True)}">
<link rel="icon" type="image/png" href="/static/mirror-talk-logo.png">
<meta property="og:site_name" content="Mirror Talk: Soulful Conversations">
<meta property="og:type" content="website">
<meta property="og:title" content="{html_escape(share_title, quote=True)}">
<meta property="og:description" content="{html_escape(meta_description, quote=True)}">
<meta property="og:url" content="{html_escape(canonical_page, quote=True)}">
<meta name="twitter:card" content="{twitter_card}">
<meta name="twitter:title" content="{html_escape(share_title, quote=True)}">
<meta name="twitter:description" content="{html_escape(meta_description, quote=True)}">
{og_image}
<link rel="stylesheet" href="/static/listen.css?v=20261223.6">
<link rel="stylesheet" href="/static/ux-modern.css?v=20261231.2">
</head>
<body class="listen-page" data-episode-id="{episode_id}">
{ambient_html}
<a class="skip-link" href="#main">Skip to content</a>
<header class="site-header">
  <a class="brand" href="https://mirrortalkpodcast.com/" target="_blank" rel="noopener">
    <img src="/static/mirror-talk-logo.png" alt="" width="42" height="42">
    <span class="brand-copy"><strong>Mirror Talk</strong><small>Soulful Conversations</small></span>
  </a>
  <span class="header-chip">{html_escape(channel_chip)}</span>
</header>
<main id="main" class="page-shell">
  <article class="episode-card" itemscope itemtype="https://schema.org/PodcastEpisode">
    <div class="cover-column">
      <figure class="cover-frame">{image_html}</figure>
    </div>
    <div class="episode-content">
      <div class="eyebrow-row">
        <span class="eyebrow">Mirror Talk episode</span>
        {category_chip}
      </div>
      <h1 itemprop="name">{html_escape(title)}</h1>
      {guest_html}
      {description_html}
      {duration_meta}{date_meta}
      {player_html}
      <div class="primary-actions">
        {primary_html}
        {spotify_primary}
      </div>
      <section class="content-block" aria-labelledby="share-heading">
        <div class="block-heading">
          <h2 id="share-heading">Share this episode</h2>
          <span class="field-note">Pass it on to someone who needs it</span>
        </div>
        <div class="share-actions">
          {native_share}
          {copy_block}
          {share_buttons}
        </div>
        <p class="copy-status" data-copy-status role="status" aria-live="polite"></p>
      </section>
      <section class="content-block" aria-labelledby="platforms-heading">
        <div class="block-heading">
          <h2 id="platforms-heading">Follow the show</h2>
        </div>
        <div class="platforms-actions">
          {platform_buttons}
        </div>
      </section>
    </div>
  </article>
  <section class="subscribe-card" id="subscribe" aria-labelledby="subscribe-title">
    <div class="subscribe-copy">
      <span class="eyebrow">Stay close</span>
      <h2 id="subscribe-title">Never miss a conversation</h2>
      <p>Get new Mirror Talk episodes and thoughtful notes by email. No spam; unsubscribe any time.</p>
    </div>
    <form class="subscribe-form" method="post" action="/api/newsletter/subscribe" data-subscribe-track="{html_escape(tracking_link('subscribe_click', 'listen_form', platform=resolved_source), quote=True)}">
      <input type="hidden" name="episode_id" value="{episode_id}">
      <input type="hidden" name="source" value="listen-page">
      <input type="hidden" name="platform" value="{html_escape(resolved_source, quote=True)}">
      {f'<input type="hidden" name="cta_arm" value="{html_escape(resolved_cta_arm, quote=True)}">' if resolved_cta_arm else ''}
      {f'<input type="hidden" name="campaign" value="{html_escape(resolved_campaign, quote=True)}">' if resolved_campaign else ''}
      <label class="sr-only" for="subscriber-name">First name</label>
      <input id="subscriber-name" type="text" name="name" placeholder="First name" autocomplete="given-name" maxlength="160">
      <label class="sr-only" for="subscriber-email">Email address</label>
      <input id="subscriber-email" type="email" name="email" placeholder="Your email address" autocomplete="email" required maxlength="254">
      <button class="button" type="submit">Subscribe by email</button>
    </form>
    {notice}
  </section>
  <footer class="site-footer">
    <span>Mirror Talk: Soulful Conversations</span>
    <a href="https://mirrortalkpodcast.com/" target="_blank" rel="noopener">mirrortalkpodcast.com</a>
  </footer>
</main>
<script src="/static/listen.js?v=20261224.1" defer></script>
</body>
</html>"""
