"""Editorial planning and rich HTML rendering for autonomous Mirror Talk newsletters."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional

from guest_database_manager.newsletter_seasons import (
    DEFAULT_PALETTE,
    seasonal_theme_for_issue,
)
from guest_database_manager.social_text import plain_line


TRACKED_PLATFORM = "newsletter"
FRESH_WINDOW_DAYS = {"weekly": 10, "monthly": 36}
FRESH_LIMIT = {"weekly": 2, "monthly": 3}
RECOMMENDED_LIMIT = {"weekly": 3, "monthly": 3}
LOVED_LIMIT = {"weekly": 2, "monthly": 2}
# Newsletter images must be served from a stable public CDN rather than the
# Railway app, which can sleep/cold-start and reject HEAD requests. Pinning the
# jsDelivr URL to a commit keeps the assets immutable and always reachable.
NEWSLETTER_ASSET_BASE_URL = (
    "https://cdn.jsdelivr.net/gh/tobi-mt/guest-processing@"
    "0e3e1bc776c1720f25daff959b2e34e9d72afd83/"
    "src/guest_database_manager/static"
)
HERO_IMAGE_URL = f"{NEWSLETTER_ASSET_BASE_URL}/newsletter-hero.gif"
LOGO_IMAGE_URL = f"{NEWSLETTER_ASSET_BASE_URL}/mirror-talk-logo.png"
FALLBACK_IMAGE_URL = LOGO_IMAGE_URL
BOILERPLATE_RE = re.compile(r"become a paid subscriber:\s*https?://\S+", re.I)


def _apply_palette(document: str, palette: Optional[Dict[str, str]]) -> str:
    """Recolour the email template using the active theme palette."""
    if not palette:
        return document
    replacements = {
        default_hex: str(palette.get(key) or default_hex)
        for key, default_hex in DEFAULT_PALETTE.items()
        if str(palette.get(key) or default_hex) != default_hex
    }
    if not replacements:
        return document
    return re.sub(
        r"#[0-9a-fA-F]{6}",
        lambda match: replacements.get(match.group(0).lower(), match.group(0)),
        document,
    )


def _parse_release(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clean_excerpt(value: Any, limit: int = 240) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = BOILERPLATE_RE.sub(" ", text)
    text = plain_line(text)
    text = re.sub(r"\s+", " ", text).strip(" -–—|")
    if not text:
        return ""
    # Prefer one or two complete sentences when a clean boundary exists.
    sentences = re.split(r"(?<=[.!?])\s+", text)
    excerpt = ""
    for sentence in sentences:
        candidate = (excerpt + " " + sentence).strip() if excerpt else sentence.strip()
        if excerpt and len(candidate) > limit:
            break
        excerpt = candidate
        if len(excerpt) >= min(120, limit):
            break
    excerpt = excerpt or text
    if len(excerpt) > limit:
        excerpt = excerpt[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    return excerpt


def _short_title(title: Any, limit: int = 68) -> str:
    text = plain_line(title)
    text = re.sub(r"\s*\((?:with|feat\.?|featuring)\s+[^)]+\)\s*$", "", text, flags=re.I).strip()
    if len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:—-") + "…"
    return text


def _episode_rows(conn) -> Dict[int, Dict[str, Any]]:
    rows = conn.execute(
        """SELECT id, COALESCE(NULLIF(TRIM(published_title), ''), NULLIF(TRIM(episode_title), ''),
                                 NULLIF(TRIM(working_title), '')) AS title,
                  guest_name, category, release_date, rss_artwork_url,
                  published_description, public_episode_url, episode_title
           FROM episodes
           WHERE LOWER(TRIM(COALESCE(release_status, ''))) = 'released'"""
    ).fetchall()
    episodes: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        record = dict(row)
        title = plain_line(record.get("title"))
        released_at = _parse_release(record.get("release_date"))
        if not title or len(title) < 8 or not released_at:
            continue
        record["id"] = int(record["id"])
        record["title"] = title
        record["guest_name"] = plain_line(record.get("guest_name")) or "Mirror Talk"
        record["category"] = plain_line(record.get("category")) or "Conversations"
        record["released_at"] = released_at
        record["excerpt"] = _clean_excerpt(record.get("published_description"))
        record["short_title"] = _short_title(title)
        episodes[record["id"]] = record
    return episodes


def _latest_metrics(conn) -> Dict[int, Dict[str, float]]:
    rows = conn.execute(
        """SELECT g.episode_id, g.metric_name, g.metric_value
           FROM growth_metric_observations g
           JOIN (
               SELECT episode_id, metric_name, MAX(id) AS latest_id
               FROM growth_metric_observations
               WHERE episode_id IS NOT NULL
                 AND metric_name IN ('plays', 'plays_downloads', 'unique_listeners')
               GROUP BY episode_id, metric_name
           ) latest ON latest.latest_id = g.id"""
    ).fetchall()
    metrics: Dict[int, Dict[str, float]] = {}
    for row in rows:
        try:
            episode_id = int(row[0])
            value = float(row[2] or 0)
        except (TypeError, ValueError):
            continue
        metrics.setdefault(episode_id, {})[str(row[1])] = max(0.0, value)
    return metrics


def _score(episode: Dict[str, Any], metrics: Dict[int, Dict[str, float]]) -> float:
    values = metrics.get(int(episode["id"]), {})
    plays = values.get("plays", 0.0)
    downloads = values.get("plays_downloads", 0.0)
    listeners = values.get("unique_listeners", 0.0)
    # A small deterministic rotation keeps a richly measured catalogue from
    # freezing forever on the same top episodes while still leading with reach.
    return plays * 1.0 + downloads * 0.35 + listeners * 3.5


def _pick_diverse(
    ordered: Iterable[Dict[str, Any]], *, count: int,
    excluded_ids: set[int], used_categories: set[str],
) -> list[Dict[str, Any]]:
    picked: list[Dict[str, Any]] = []
    remaining = list(ordered)
    for require_new_category in (True, False):
        for episode in remaining:
            if len(picked) >= count:
                break
            if int(episode["id"]) in excluded_ids:
                continue
            category = episode["category"].casefold()
            if require_new_category and category in used_categories:
                continue
            picked.append(episode)
            excluded_ids.add(int(episode["id"]))
            used_categories.add(category)
            if len(picked) >= count:
                break
        if len(picked) >= count:
            break
    return picked


def _card(episode: Dict[str, Any], *, base_url: str, style: str = "standard") -> Dict[str, Any]:
    image_url = str(episode.get("rss_artwork_url") or "").strip()
    if not image_url.startswith("https://"):
        image_url = FALLBACK_IMAGE_URL
    return {
        "episode_id": int(episode["id"]),
        "title": episode["title"],
        "short_title": episode["short_title"],
        "guest_name": episode["guest_name"],
        "category": episode["category"],
        "image_url": image_url,
        "listen_url": f"{base_url.rstrip('/')}/l/{int(episode['id'])}/{TRACKED_PLATFORM}",
        "excerpt": episode.get("excerpt") or f"A thoughtful conversation with {episode['guest_name']}.",
        "release_date": episode["released_at"].date().isoformat(),
        "style": style,
    }


def build_issue_plan(
    conn,
    *,
    issue_type: str,
    issue_key: str,
    now: datetime,
    base_url: str,
    recently_featured_ids: Optional[set[int]] = None,
    engagement_scores: Optional[Dict[int, float]] = None,
) -> Dict[str, Any]:
    """Select fresh, recommended and editorial-loved episodes for one issue."""
    issue_type = str(issue_type or "weekly").strip().casefold()
    if issue_type not in {"weekly", "monthly"}:
        raise ValueError("Unsupported newsletter issue type.")
    now = now.astimezone(timezone.utc)
    episodes = _episode_rows(conn)
    metrics = _latest_metrics(conn)
    if not episodes:
        raise ValueError("No released episodes are available for a newsletter issue.")
    recent_ids = set(int(item) for item in (recently_featured_ids or set()))
    fresh_cutoff = now - timedelta(days=FRESH_WINDOW_DAYS[issue_type])
    used_ids: set[int] = set()
    used_categories: set[str] = set()
    preliminary_theme = seasonal_theme_for_issue(now.date(), issue_type)
    theme_keywords = tuple(
        str(keyword).casefold()
        for keyword in ((preliminary_theme or {}).get("keywords") or ())
    )

    def theme_match_rank(episode: Dict[str, Any]) -> int:
        if not theme_keywords:
            return 0
        haystack = " ".join([
            str(episode.get("title") or ""),
            str(episode.get("excerpt") or ""),
            str(episode.get("category") or ""),
            str(episode.get("guest_name") or ""),
        ]).casefold()
        return 1 if any(keyword in haystack for keyword in theme_keywords) else 0

    # Newsletter click performance gives a bounded, explainable nudge only; base
    # catalogue metrics remain the primary ranking signal and the boost is capped.
    engagement_boosts = {
        int(key): max(0.0, min(0.25, float(value)))
        for key, value in (engagement_scores or {}).items()
        if str(key).isdigit()
    }

    def scored(episode: Dict[str, Any]) -> float:
        base = _score(episode, metrics)
        boost = engagement_boosts.get(int(episode["id"]), 0.0)
        return base * (1.0 + boost)

    eligible_fresh = [
        episode for episode in episodes.values()
        if fresh_cutoff <= episode["released_at"] <= now + timedelta(days=1)
    ]
    eligible_fresh.sort(key=lambda item: (item["released_at"], _score(item, metrics)), reverse=True)
    fresh = _pick_diverse(
        eligible_fresh, count=FRESH_LIMIT[issue_type],
        excluded_ids=used_ids, used_categories=used_categories,
    )

    others = [episode for episode in episodes.values() if int(episode["id"]) not in used_ids]
    others.sort(
        key=lambda item: (
            theme_match_rank(item), scored(item),
            item["released_at"], int(item["id"]),
        ),
        reverse=True,
    )
    unfeatured = [episode for episode in others if int(episode["id"]) not in recent_ids]
    recommended = _pick_diverse(
        unfeatured if len(unfeatured) >= RECOMMENDED_LIMIT[issue_type] + LOVED_LIMIT[issue_type] else others,
        count=RECOMMENDED_LIMIT[issue_type],
        excluded_ids=used_ids, used_categories=used_categories,
    )
    loved_candidates = [
        episode for episode in others
        if int(episode["id"]) not in used_ids
        and (int(episode["id"]) not in recent_ids or len(unfeatured) < RECOMMENDED_LIMIT[issue_type] + LOVED_LIMIT[issue_type])
    ]
    loved = _pick_diverse(
        loved_candidates, count=LOVED_LIMIT[issue_type],
        excluded_ids=used_ids, used_categories=used_categories,
    )
    # Extremely small catalogues still get useful sections.
    if len(recommended) < RECOMMENDED_LIMIT[issue_type]:
        recommended.extend(_pick_diverse(
            sorted(
                others,
                key=lambda item: (theme_match_rank(item), scored(item)),
                reverse=True,
            ),
            count=RECOMMENDED_LIMIT[issue_type] - len(recommended),
            excluded_ids=used_ids, used_categories=used_categories,
        ))
    if len(loved) < LOVED_LIMIT[issue_type]:
        loved.extend(_pick_diverse(
            sorted(
                others,
                key=lambda item: (theme_match_rank(item), scored(item)),
                reverse=True,
            ),
            count=LOVED_LIMIT[issue_type] - len(loved),
            excluded_ids=used_ids, used_categories=used_categories,
        ))

    fresh_cards = [_card(item, base_url=base_url, style="fresh") for item in fresh]
    recommended_cards = [_card(item, base_url=base_url, style="recommended") for item in recommended]
    loved_cards = [_card(item, base_url=base_url, style="loved") for item in loved]
    all_cards = fresh_cards + recommended_cards + loved_cards
    month_name = now.strftime("%B")
    date_label = f"{month_name} {now.day}, {now.year}"
    if issue_type == "weekly":
        if fresh_cards:
            subject_title = fresh_cards[0]["short_title"]
        elif recommended_cards:
            subject_title = recommended_cards[0]["short_title"]
        elif loved_cards:
            subject_title = loved_cards[0]["short_title"]
        else:
            subject_title = ""
    else:
        subject_title = f"What we’re loving in {month_name}"
    theme = seasonal_theme_for_issue(now.date(), issue_type, title=subject_title)
    if issue_type == "weekly":
        if fresh_cards:
            subject = f"This week at Mirror Talk: {fresh_cards[0]['short_title']}"
        elif recommended_cards:
            subject = f"The Weekly Edit: {recommended_cards[0]['short_title']}"
        else:
            subject = "The Mirror Talk Weekly Edit"
        eyebrow = f"THE WEEKLY EDIT · {date_label.upper()}"
        headline = "A fresh conversation for your week"
        intro = (
            "A new conversation, a few listens worth your next walk, and the ideas we keep "
            "carrying with us—gathered slowly and thoughtfully from Mirror Talk."
        )
        if not fresh_cards:
            intro = (
                "A handpicked set of conversations worth returning to—chosen for their depth, "
                "humanity, and the questions they leave us with."
            )
    else:
        subject = f"The Mirror Talk Monthly: What we’re loving in {month_name}"
        eyebrow = f"THE MONTHLY EDIT · {month_name.upper()} {now.year}"
        headline = f"What stayed with us in {month_name}"
        intro = (
            f"A slower look back at {month_name} on Mirror Talk: the conversations that opened "
            "new perspectives, the voices worth sitting with, and the ideas we want to carry forward."
        )
    palette = dict(DEFAULT_PALETTE)
    recommended_overline = "Recommended listens"
    recommended_heading = "Worth your next walk, commute, or quiet moment"
    greeting = "Hello {{first_name}},"
    seasonal_theme_meta = None
    if theme:
        subject = theme["subject"]
        eyebrow = theme["eyebrow"]
        headline = theme["headline"]
        intro = theme["intro"]
        greeting = theme.get("greeting") or greeting
        recommended_overline = theme["recommended_overline"]
        recommended_heading = theme["recommended_heading"]
        palette = dict(theme["palette"])
        seasonal_theme_meta = {
            "slug": theme["slug"],
            "label": theme["label"],
            "window_start": theme["window_start"],
            "window_end": theme["window_end"],
        }
    # Avoid awkward subjects.
    if len(subject) > 118:
        subject = subject[:117].rsplit(" ", 1)[0] + "…"
    first_sentence = intro.split(". ", 1)[0].strip()
    preview_text = first_sentence[:150]
    return {
        "issue_type": issue_type,
        "issue_key": issue_key,
        "issue_date": now.date().isoformat(),
        "subject": subject,
        "preview_text": preview_text,
        "eyebrow": eyebrow,
        "headline": headline,
        "intro": intro,
        "greeting": greeting,
        "recommended_overline": recommended_overline,
        "recommended_heading": recommended_heading,
        "palette": palette,
        "seasonal_theme": seasonal_theme_meta,
        "fresh": fresh_cards,
        "recommended": recommended_cards,
        "loved": loved_cards,
        "picks": {
            "fresh": [card["episode_id"] for card in fresh_cards],
            "recommended": [card["episode_id"] for card in recommended_cards],
            "loved": [card["episode_id"] for card in loved_cards],
        },
        "all_episode_ids": [card["episode_id"] for card in all_cards],
    }


def _render_text_section(card: Dict[str, Any], *, quote: bool = False) -> str:
    lines = [
        f"{card['title']}",
        f"{card['category']} · with {card['guest_name']}",
    ]
    if card["excerpt"]:
        lines.append(f"“{card['excerpt']}”" if quote else card["excerpt"])
    lines.append(f"Listen: {card['listen_url']}")
    return "\n".join(lines)


def render_issue_text(plan: Dict[str, Any]) -> str:
    sections: list[str] = [str(plan.get("greeting") or "Hello {{first_name}},"), "", plan["intro"]]
    if plan["fresh"]:
        sections.extend(["", "FRESH FROM MIRROR TALK", ""])
        for card in plan["fresh"]:
            sections.append(_render_text_section(card))
            sections.append("")
    if plan["recommended"]:
        recommended_overline = str(
            plan.get("recommended_overline") or "Recommended listens"
        ).upper()
        sections.extend([recommended_overline, ""])
        for card in plan["recommended"]:
            sections.append(_render_text_section(card))
            sections.append("")
    if plan["loved"]:
        sections.extend(["WHAT WE LOVE THIS MONTH" if plan["issue_type"] == "monthly" else "WHAT WE LOVE THIS WEEK", ""])
        for card in plan["loved"]:
            sections.append(_render_text_section(card, quote=True))
            sections.append("")
    sections.extend([
        "With care,",
        "The Mirror Talk team",
        "",
        "---",
        "You are receiving this because you subscribed to Mirror Talk updates, opted in for newsletter updates, or shared your email with Mirror Talk through our guest or listener forms. You can unsubscribe at any time.",
        "Unsubscribe: {{unsubscribe_url}}",
    ])
    return "\n".join(sections).strip() + "\n"


def _html_card(card: Dict[str, Any], *, quote: bool = False) -> str:
    title = html.escape(card["title"])
    guest = html.escape(card["guest_name"])
    category = html.escape(card["category"])
    excerpt = html.escape(card["excerpt"])
    image_url = html.escape(card["image_url"], quote=True)
    listen_url = html.escape(card["listen_url"], quote=True)
    alt = html.escape(f"Artwork for {card['title']}")
    eyebrow = f"{category.upper()} · WITH {guest.upper()}"
    if quote:
        body = (
            f'<div style="margin:0 0 14px;padding:2px 0 2px 14px;border-left:3px solid #f0c67c;">'
            f'<p class="nl-card-body" style="margin:0;font-family:Georgia,\'Times New Roman\',serif;font-size:17px;line-height:1.65;'
            f'color:#3e2d28;font-style:italic;overflow-wrap:break-word;word-wrap:break-word;">“{excerpt}”</p></div>'
        )
    else:
        body = (
            f'<p class="nl-card-body" style="margin:0 0 14px;font-size:15px;line-height:1.65;'
            f'color:#58463e;overflow-wrap:break-word;word-wrap:break-word;">{excerpt}</p>'
        )
    return f"""
    <table role="presentation" class="nl-card" width="100%" cellspacing="0" cellpadding="0" border="0" style="width:100%;table-layout:fixed;margin:0 0 18px;background:#fffdf9;border:1px solid #eee3d8;border-radius:18px;border-collapse:separate;">
      <tr>
        <td class="nl-card-cell nl-card-image" width="34%" valign="top" style="width:34%;padding:16px 0 16px 16px;">
          <img src="{image_url}" width="134" height="134" alt="{alt}" style="display:block;width:100%;max-width:134px;height:auto;border-radius:14px;border:0;background:#211a22;">
        </td>
        <td class="nl-card-cell nl-card-content" valign="top" style="padding:16px 16px 16px 14px;overflow-wrap:break-word;word-wrap:break-word;">
          <p class="nl-card-eyebrow" style="margin:0 0 6px;font-size:10px;line-height:1.4;letter-spacing:1.5px;text-transform:uppercase;color:#a85a34;font-weight:700;overflow-wrap:break-word;word-wrap:break-word;">{eyebrow}</p>
          <h3 class="nl-card-title" style="margin:0 0 8px;font-family:Georgia,'Times New Roman',serif;font-size:21px;line-height:1.3;color:#241b18;font-weight:700;overflow-wrap:break-word;word-wrap:break-word;">
            <a href="{listen_url}" style="color:#241b18;text-decoration:none;">{title}</a>
          </h3>
          {body}
          <a class="nl-cta" href="{listen_url}" style="display:inline-block;background:#1f1821;color:#fff8ef;text-decoration:none;font-size:12px;line-height:1;font-weight:700;letter-spacing:0.6px;padding:12px 17px;border-radius:999px;">LISTEN NOW&nbsp;&nbsp;→</a>
        </td>
      </tr>
    </table>"""


def _section_html(overline: str, heading: str, cards: list[Dict[str, Any]], *, quote: bool = False) -> str:
    if not cards:
        return ""
    cards_html = "".join(_html_card(card, quote=quote) for card in cards)
    return f"""
    <tr>
      <td class="nl-section" style="padding:8px 28px 0;">
        <p class="nl-overline" style="margin:0 0 5px;font-size:11px;line-height:1.4;letter-spacing:2px;text-transform:uppercase;color:#b65324;font-weight:700;overflow-wrap:break-word;word-wrap:break-word;">{html.escape(overline)}</p>
        <h2 class="nl-heading" style="margin:0 0 18px;font-family:Georgia,'Times New Roman',serif;font-size:26px;line-height:1.2;color:#241b18;overflow-wrap:break-word;word-wrap:break-word;">{html.escape(heading)}</h2>
        {cards_html}
      </td>
    </tr>"""


def render_issue_html(plan: Dict[str, Any], *, base_url: str) -> str:
    """Render a polished, email-client-safe HTML issue with animated hero art."""
    hero_url = HERO_IMAGE_URL
    logo_url = LOGO_IMAGE_URL
    eyebrow = html.escape(plan["eyebrow"])
    headline = html.escape(plan["headline"])
    intro = html.escape(plan["intro"])
    greeting = html.escape(str(plan.get("greeting") or "Hello {{first_name}},"))
    preview_text = html.escape(plan["preview_text"])
    fresh_section = _section_html(
        "Fresh from the studio", "New conversations to step into", plan["fresh"]
    )
    recommended_overline = str(plan.get("recommended_overline") or "Recommended listens")
    recommended_heading = str(
        plan.get("recommended_heading") or "Worth your next walk, commute, or quiet moment"
    )
    recommended_section = _section_html(
        recommended_overline, recommended_heading, plan["recommended"]
    )
    loved_overline = "What we love this month" if plan["issue_type"] == "monthly" else "What we love this week"
    loved_section = _section_html(
        loved_overline, "The lines we keep thinking about", plan["loved"], quote=True
    )
    document = f"""<!doctype html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="color-scheme" content="light only">
  <title>{html.escape(plan["subject"])}</title>
  <style>
    @media screen and (max-width: 600px) {{
      .nl-page {{ padding:12px 8px 24px !important; }}
      .nl-shell {{ width:100% !important; max-width:100% !important; border-radius:16px !important; }}
      .nl-hero {{ border-radius:16px 16px 0 0 !important; }}
      .nl-pad {{ padding-left:18px !important; padding-right:18px !important; }}
      .nl-section {{ padding-left:14px !important; padding-right:14px !important; }}
      .nl-title {{ font-size:29px !important; line-height:1.18 !important; }}
      .nl-heading {{ font-size:22px !important; line-height:1.25 !important; }}
      .nl-greeting, .nl-intro {{ font-size:15px !important; line-height:1.65 !important; }}
      .nl-card {{ border-radius:14px !important; }}
      .nl-card-image {{ width:34% !important; padding:12px 0 12px 12px !important; }}
      .nl-card-image img {{ width:100% !important; max-width:134px !important; height:auto !important; }}
      .nl-card-content {{ padding:12px 12px 12px 10px !important; }}
      .nl-card-eyebrow {{ font-size:9px !important; letter-spacing:1px !important; }}
      .nl-card-title {{ font-size:17px !important; line-height:1.3 !important; }}
      .nl-card-body {{ font-size:14px !important; line-height:1.6 !important; }}
      .nl-cta {{ display:block !important; text-align:center !important; padding:11px 12px !important; }}
      .nl-callout {{ padding:16px !important; }}
      .nl-footer {{ padding:20px 18px !important; border-radius:0 0 16px 16px !important; }}
      .nl-overline {{ letter-spacing:1.4px !important; }}
    }}
  </style>
</head>
<body style="margin:0;padding:0;width:100%;-webkit-text-size-adjust:100%;-ms-text-size-adjust:100%;background:#f3ece4;color:#241b18;">
  <div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent;">{preview_text}</div>
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="width:100%;background:#f3ece4;border-collapse:collapse;">
    <tr>
      <td class="nl-page" align="center" style="padding:26px 12px 40px;">
        <!--[if mso]>
        <table role="presentation" width="640" align="center" cellspacing="0" cellpadding="0" border="0"><tr><td>
        <![endif]-->
        <table role="presentation" class="nl-shell" width="100%" align="center" cellspacing="0" cellpadding="0" border="0" style="width:100%;max-width:640px;margin:0 auto;background:#fffaf3;border:1px solid #e5d9cd;border-radius:24px;box-shadow:0 18px 46px rgba(42,27,22,0.10);border-collapse:separate;">
          <tr>
            <td style="padding:0;background:#151219;border-radius:24px 24px 0 0;">
              <img class="nl-hero" src="{html.escape(hero_url, quote=True)}" width="640" alt="Mirror Talk animated golden light artwork" style="display:block;width:100%;max-width:640px;height:auto;border:0;border-radius:24px 24px 0 0;">
            </td>
          </tr>
          <tr>
            <td class="nl-pad" style="padding:24px 28px 6px;overflow-wrap:break-word;word-wrap:break-word;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td width="44" valign="middle" style="width:44px;"><img src="{html.escape(logo_url, quote=True)}" width="38" height="38" alt="Mirror Talk" style="display:block;width:38px;height:38px;border-radius:10px;border:0;"></td>
                  <td style="font-family:'Lato',Arial,sans-serif;font-size:12px;letter-spacing:2.4px;text-transform:uppercase;color:#372822;font-weight:700;">MIRROR TALK</td>
                </tr>
              </table>
              <p class="nl-overline" style="margin:22px 0 8px;font-size:11px;line-height:1.5;letter-spacing:2px;text-transform:uppercase;color:#b65324;font-weight:700;overflow-wrap:break-word;word-wrap:break-word;">{eyebrow}</p>
              <h1 class="nl-title" style="margin:0 0 16px;font-family:Georgia,'Times New Roman',serif;font-size:36px;line-height:1.14;color:#241b18;letter-spacing:-0.4px;overflow-wrap:break-word;word-wrap:break-word;">{headline}</h1>
              <p class="nl-greeting" style="margin:0 0 12px;font-size:16px;line-height:1.72;color:#4b3a33;">{greeting}</p>
              <p class="nl-intro" style="margin:0 0 24px;font-size:16px;line-height:1.72;color:#4b3a33;">{intro}</p>
            </td>
          </tr>
          {fresh_section}
          {recommended_section}
          {loved_section}
          <tr>
            <td class="nl-pad" style="padding:10px 28px 28px;">
              <div class="nl-callout" style="padding:20px 22px;border-radius:18px;background:#f7eee3;border:1px solid #ead9c7;">
                <p style="margin:0 0 8px;font-family:Georgia,'Times New Roman',serif;font-size:20px;line-height:1.35;color:#241b18;">A weekly pause, made with care.</p>
                <p style="margin:0;font-size:14px;line-height:1.65;color:#5d4a42;">Every conversation on Mirror Talk is chosen for its honesty, depth, and practical humanity. If one line stays with you, pass it on.</p>
              </div>
            </td>
          </tr>
          <tr>
            <td class="nl-footer" style="background:#211a22;padding:24px 28px;color:#cbbeb4;font-size:12px;line-height:1.65;border-radius:0 0 24px 24px;overflow-wrap:break-word;word-wrap:break-word;">
              <p style="margin:0 0 8px;color:#fff8ef;font-family:Georgia,'Times New Roman',serif;font-size:17px;">Mirror Talk · Soulful Conversations</p>
              <p style="margin:0 0 10px;">You are receiving this because you subscribed to Mirror Talk updates, opted in for newsletter updates, or shared your email with Mirror Talk through our guest or listener forms. You can unsubscribe at any time.</p>
              <p style="margin:0;"><a href="{{{{unsubscribe_url}}}}" style="color:#ff9a6b;text-decoration:underline;">Unsubscribe</a> · <a href="https://mirrortalkpodcast.com/" style="color:#ff9a6b;text-decoration:underline;">Visit Mirror Talk</a></p>
            </td>
          </tr>
        </table>
        <!--[if mso]>
        </td></tr></table>
        <![endif]-->
        <p style="margin:16px 0 0;font-size:11px;line-height:1.5;color:#8a776e;text-align:center;">Sent with care from Mirror Talk Podcast.</p>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return _apply_palette(document, plan.get("palette"))
