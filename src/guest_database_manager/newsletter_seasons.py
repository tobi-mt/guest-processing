"""Seasonal editorial themes for Mirror Talk newsletters.

Themes automatically style the existing weekly/monthly issues without adding
extra sends. Short holiday windows (Christmas, New Year) apply to every issue
inside the window. Month-long observance windows apply to the monthly issue and
to the first weekly issue that falls in the window.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timezone
from typing import Any, Dict, Optional

# Keys mirror the fixed colours used by newsletter_editorial's HTML templates.
DEFAULT_PALETTE: Dict[str, str] = {
    "page_bg": "#f3ece4",
    "shell_bg": "#fffaf3",
    "border": "#e5d9cd",
    "ink": "#241b18",
    "body": "#4b3a33",
    "body_muted": "#58463e",
    "accent": "#b65324",
    "accent_deep": "#a85a34",
    "card_bg": "#fffdf9",
    "card_border": "#eee3d8",
    "footer_bg": "#211a22",
    "footer_text": "#cbbeb4",
    "footer_link": "#ff9a6b",
    "hero_bg": "#151219",
    "quote_border": "#f0c67c",
    "quote_text": "#3e2d28",
    "callout_bg": "#f7eee3",
    "callout_border": "#ead9c7",
    "button_bg": "#1f1821",
    "button_text": "#fff8ef",
    "callout_text": "#5d4a42",
    "outer_note": "#8a776e",
    "brand_label": "#372822",
}

# Holiday windows (priority 100) are short and apply to all issues in-window.
# Observance months (priority 50) apply monthly + first weekly in the window.
SEASONAL_THEMES: tuple[Dict[str, Any], ...] = (
    {
        "slug": "christmas",
        "label": "Christmas",
        "start": (12, 18),
        "end": (12, 26),
        "priority": 100,
        "keywords": (
            "christmas", "holiday", "advent", "family", "gratitude", "hope",
            "peace", "rest", "reflection", "winter", "giving",
        ),
        "palette": {
            "page_bg": "#f1ece4", "shell_bg": "#fffdf8", "border": "#e4d9cd",
            "ink": "#201b18", "body": "#4b3b34", "body_muted": "#5c493f",
            "accent": "#a6332e", "accent_deep": "#8e2a25",
            "card_bg": "#fffefb", "card_border": "#ece2d7",
            "footer_bg": "#1f2a24", "footer_text": "#c9d1c8",
            "footer_link": "#f0c67c", "hero_bg": "#101a15",
            "callout_bg": "#f6ece6", "callout_border": "#e8d2c5",
            "button_bg": "#1f2a24", "button_text": "#fff8ef",
        },
        "greeting": "Merry Christmas, {{first_name}},",
        "weekly_subject": "Merry Christmas from Mirror Talk: {title}",
        "monthly_subject": "Merry Christmas from Mirror Talk · A Christmas collection for {month_name}",
        "weekly_intro": (
            "For the slow days around Christmas: one fresh conversation, a few listens "
            "to keep you company, and lines worth carrying into the new year. However "
            "you are marking the season, we are glad you are here."
        ),
        "monthly_intro": (
            "A Christmas collection for December: fresh conversations, gentle listens, "
            "and the ideas we want to carry into the new year. Thank you for being part "
            "of Mirror Talk this year."
        ),
        "recommended_overline": "Christmas listening",
        "recommended_heading": "A few conversations for the holiday",
    },
    {
        "slug": "new_year",
        "label": "New Year",
        "start": (12, 27),
        "end": (1, 7),
        "priority": 100,
        "keywords": (
            "new year", "intention", "purpose", "habit", "change", "fresh",
            "reset", "future", "goal", "beginning", "courage", "hope",
        ),
        "palette": {
            "page_bg": "#eef1f7", "shell_bg": "#fbfcff", "border": "#d9dfea",
            "ink": "#151b2c", "body": "#3d465c", "body_muted": "#4e586f",
            "accent": "#9a6a1f", "accent_deep": "#7f581c",
            "card_bg": "#ffffff", "card_border": "#e2e7f0",
            "footer_bg": "#151d33", "footer_text": "#c5cde0",
            "footer_link": "#f5d58a", "hero_bg": "#0c1426",
            "callout_bg": "#f1f4fa", "callout_border": "#d8dfec",
            "button_bg": "#151d33", "button_text": "#fff8ef",
        },
        "greeting": "Happy New Year, {{first_name}},",
        "weekly_subject": "Happy New Year from Mirror Talk: {title}",
        "monthly_subject": "Happy New Year from Mirror Talk · A fresh page for {month_name}",
        "weekly_intro": (
            "A new year invites a slower kind of intention. Here is a fresh conversation "
            "and a few listens chosen to help you begin the year with clarity and care."
        ),
        "monthly_intro": (
            "A new year, a fresh page: conversations chosen to help you start the month "
            "with intention, honesty, and a little room to breathe. Thank you for starting "
            "it with us."
        ),
        "recommended_overline": "New Year listening",
        "recommended_heading": "Conversations for a thoughtful start",
    },
    {
        "slug": "black_history_month",
        "label": "Black History Month",
        "start": (2, 1),
        "end": (2, 29),
        "priority": 50,
        "keywords": (
            "black", "african", "race", "racism", "heritage", "diversity",
            "equity", "inclusion", "history", "identity", "belonging",
            "justice", "civil rights",
        ),
        "palette": {
            "page_bg": "#f5eee3", "shell_bg": "#fffaf2", "border": "#e5d9c9",
            "ink": "#241a14", "body": "#4c3a2e", "body_muted": "#5d493b",
            "accent": "#9a4f1e", "accent_deep": "#833f16",
            "card_bg": "#fffdf8", "card_border": "#ecdfcf",
            "footer_bg": "#261a13", "footer_text": "#d0c2b5",
            "footer_link": "#f0c67c", "hero_bg": "#1a110c",
            "callout_bg": "#f6ead9", "callout_border": "#e8d3b8",
            "button_bg": "#261a13", "button_text": "#fff8ef",
        },
        "weekly_subject": "Black History Month collection: {title}",
        "monthly_subject": "The Mirror Talk Monthly · Black History Month: What we’re loving in {month_name}",
        "weekly_intro": (
            "For Black History Month, a collection of conversations exploring identity, "
            "history, creativity, and the work of building a more equitable future."
        ),
        "monthly_intro": (
            "A Black History Month collection: conversations on identity, history, "
            "creativity, and the voices shaping a more equitable future."
        ),
        "recommended_overline": "Black History Month collection",
        "recommended_heading": "Stories and voices to sit with",
    },
    {
        "slug": "womens_history_month",
        "label": "Women's History Month",
        "start": (3, 1),
        "end": (3, 31),
        "priority": 50,
        "keywords": (
            "women", "woman", "female", "leadership", "equity", "history",
            "mother", "founder", "career", "identity", "voice", "strength",
        ),
        "palette": {
            "page_bg": "#f6eef1", "shell_bg": "#fffafd", "border": "#e7d5dc",
            "ink": "#241820", "body": "#4c3742", "body_muted": "#5d4652",
            "accent": "#8a3f5e", "accent_deep": "#733149",
            "card_bg": "#fffdfd", "card_border": "#eedce3",
            "footer_bg": "#2b1c26", "footer_text": "#d3c1cb",
            "footer_link": "#f3c6a7", "hero_bg": "#1d1119",
            "callout_bg": "#f7eaf0", "callout_border": "#ead3dd",
            "button_bg": "#2b1c26", "button_text": "#fff8ef",
        },
        "weekly_subject": "Women's History Month collection: {title}",
        "monthly_subject": "The Mirror Talk Monthly · Women's History Month: What we’re loving in {month_name}",
        "weekly_intro": (
            "For Women's History Month, a collection of conversations with women whose "
            "work, insight, and leadership open new paths for others."
        ),
        "monthly_intro": (
            "A Women's History Month collection: conversations with women whose work, "
            "insight, and leadership continue to open new paths."
        ),
        "recommended_overline": "Women's History Month collection",
        "recommended_heading": "Voices, work, and leadership to celebrate",
    },
    {
        "slug": "earth_month",
        "label": "Earth Month",
        "start": (4, 1),
        "end": (4, 30),
        "priority": 50,
        "keywords": (
            "earth", "climate", "environment", "nature", "sustainab", "planet",
            "green", "eco", "outdoors", "soil", "water", "garden", "renewal",
        ),
        "palette": {
            "page_bg": "#eef4ee", "shell_bg": "#fbfefa", "border": "#d7e3d8",
            "ink": "#18251c", "body": "#36483b", "body_muted": "#475c4c",
            "accent": "#3f6b4f", "accent_deep": "#335840",
            "card_bg": "#fdfffd", "card_border": "#dfeade",
            "footer_bg": "#1b2a21", "footer_text": "#c3d0c6",
            "footer_link": "#b9dfb0", "hero_bg": "#101b14",
            "callout_bg": "#ebf3ec", "callout_border": "#d3e3d5",
            "button_bg": "#1b2a21", "button_text": "#fff8ef",
        },
        "weekly_subject": "Earth Month collection: {title}",
        "monthly_subject": "The Mirror Talk Monthly · Earth Month: What we’re loving in {month_name}",
        "weekly_intro": (
            "For Earth Month, a collection of conversations about nature, responsibility, "
            "and the small choices that shape how we live on this planet."
        ),
        "monthly_intro": (
            "An Earth Month collection: conversations about nature, responsibility, "
            "and the everyday choices that shape how we live on this planet."
        ),
        "recommended_overline": "Earth Month collection",
        "recommended_heading": "Listening for a healthier planet",
    },
    {
        "slug": "mental_health_month",
        "label": "Mental Health Awareness Month",
        "start": (5, 1),
        "end": (5, 31),
        "priority": 50,
        "keywords": (
            "mental", "anxiety", "depression", "therapy", "healing", "grief",
            "stress", "burnout", "resilience", "wellbeing", "well-being",
            "trauma", "mindfulness", "emotion", "rest", "care",
        ),
        "palette": {
            "page_bg": "#edf4f4", "shell_bg": "#faffff", "border": "#d5e4e5",
            "ink": "#162426", "body": "#35484b", "body_muted": "#465c60",
            "accent": "#2f6f73", "accent_deep": "#275c60",
            "card_bg": "#fcffff", "card_border": "#dcebec",
            "footer_bg": "#16292b", "footer_text": "#bfd1d3",
            "footer_link": "#a8dde0", "hero_bg": "#0f1d1f",
            "callout_bg": "#e8f2f3", "callout_border": "#cfe3e5",
            "button_bg": "#16292b", "button_text": "#fff8ef",
        },
        "weekly_subject": "Mental Health Awareness Month collection: {title}",
        "monthly_subject": "The Mirror Talk Monthly · Mental Health Awareness Month: What we’re loving in {month_name}",
        "weekly_intro": (
            "For Mental Health Awareness Month, a collection of conversations about "
            "emotion, resilience, rest, and the support that helps us stay well."
        ),
        "monthly_intro": (
            "A Mental Health Awareness Month collection: conversations about emotion, "
            "resilience, rest, and the support that helps us stay well."
        ),
        "recommended_overline": "Mental Health Awareness Month collection",
        "recommended_heading": "Conversations on healing and resilience",
    },
    {
        "slug": "pride_month",
        "label": "Pride Month",
        "start": (6, 1),
        "end": (6, 30),
        "priority": 50,
        "keywords": (
            "pride", "lgbt", "lgbtq", "queer", "gay", "lesbian", "trans",
            "identity", "coming out", "belonging", "inclusion", "acceptance",
        ),
        "palette": {
            "page_bg": "#f6eff8", "shell_bg": "#fffbff", "border": "#e4d7e9",
            "ink": "#211927", "body": "#46384d", "body_muted": "#57465f",
            "accent": "#8a4a9e", "accent_deep": "#733c86",
            "card_bg": "#fffdfd", "card_border": "#ebdeef",
            "footer_bg": "#231a34", "footer_text": "#cec3da",
            "footer_link": "#f5c46a", "hero_bg": "#171126",
            "callout_bg": "#f4ebf7", "callout_border": "#e6d4ec",
            "button_bg": "#231a34", "button_text": "#fff8ef",
        },
        "weekly_subject": "Pride Month collection: {title}",
        "monthly_subject": "The Mirror Talk Monthly · Pride Month: What we’re loving in {month_name}",
        "weekly_intro": (
            "For Pride Month, a collection of conversations celebrating LGBTQ+ voices, "
            "stories of self-discovery, and the communities that make room for everyone."
        ),
        "monthly_intro": (
            "A Pride Month collection: conversations celebrating LGBTQ+ voices, "
            "self-discovery, and the communities that make room for everyone."
        ),
        "recommended_overline": "Pride Month collection",
        "recommended_heading": "Stories of identity, courage, and belonging",
    },
    {
        "slug": "hispanic_heritage_month",
        "label": "Hispanic Heritage Month",
        "start": (9, 15),
        "end": (10, 15),
        "priority": 50,
        "keywords": (
            "hispanic", "latino", "latina", "latinx", "mexican", "puerto rico",
            "cuban", "salvador", "spanish", "bilingual", "immigrant",
            "familia", "heritage",
        ),
        "palette": {
            "page_bg": "#f7efe3", "shell_bg": "#fffbf5", "border": "#e8d8c5",
            "ink": "#251912", "body": "#4c392d", "body_muted": "#5d483a",
            "accent": "#b34d2e", "accent_deep": "#963e24",
            "card_bg": "#fffdf9", "card_border": "#efe0ce",
            "footer_bg": "#2a1b16", "footer_text": "#d4c2b6",
            "footer_link": "#f2c078", "hero_bg": "#1c110d",
            "callout_bg": "#f7eadb", "callout_border": "#ead4bc",
            "button_bg": "#2a1b16", "button_text": "#fff8ef",
        },
        "weekly_subject": "Hispanic Heritage Month collection: {title}",
        "monthly_subject": "The Mirror Talk Monthly · Hispanic Heritage Month: What we’re loving in {month_name}",
        "weekly_intro": (
            "For Hispanic Heritage Month, a collection of conversations exploring "
            "heritage, creativity, family, and the many stories that shape Latino communities."
        ),
        "monthly_intro": (
            "A Hispanic Heritage Month collection: conversations exploring heritage, "
            "creativity, family, and the many stories that shape Latino communities."
        ),
        "recommended_overline": "Hispanic Heritage Month collection",
        "recommended_heading": "Voices and stories to celebrate",
    },
    {
        "slug": "native_american_heritage_month",
        "label": "Native American Heritage Month",
        "start": (11, 1),
        "end": (11, 30),
        "priority": 50,
        "keywords": (
            "native", "indigenous", "tribal", "first nations", "navajo",
            "cherokee", "lakota", "inuit", "land", "stewardship", "ancestor",
        ),
        "palette": {
            "page_bg": "#f4eee5", "shell_bg": "#fffbf4", "border": "#e3d8c8",
            "ink": "#221b16", "body": "#473c32", "body_muted": "#584b40",
            "accent": "#8f4a2f", "accent_deep": "#773c25",
            "card_bg": "#fffdf8", "card_border": "#eadecf",
            "footer_bg": "#1e2521", "footer_text": "#c9ccc4",
            "footer_link": "#e7c58f", "hero_bg": "#141a17",
            "callout_bg": "#f3e9dc", "callout_border": "#e3d2bd",
            "button_bg": "#1e2521", "button_text": "#fff8ef",
        },
        "weekly_subject": "Native American Heritage Month collection: {title}",
        "monthly_subject": "The Mirror Talk Monthly · Native American Heritage Month: What we’re loving in {month_name}",
        "weekly_intro": (
            "For Native American Heritage Month, a collection of conversations that "
            "center Indigenous wisdom, history, community, and stewardship."
        ),
        "monthly_intro": (
            "A Native American Heritage Month collection: conversations centering "
            "Indigenous wisdom, history, community, and stewardship."
        ),
        "recommended_overline": "Native American Heritage Month collection",
        "recommended_heading": "Indigenous voices and stories to honor",
    },
)


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    raise TypeError("Expected a date or datetime.")


def _safe_date(year: int, month: int, day: int) -> date:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day, last_day))


def _window_for(theme: Dict[str, Any], day: date) -> Optional[tuple[date, date]]:
    start_month, start_day = theme["start"]
    end_month, end_day = theme["end"]
    if (start_month, start_day) <= (end_month, end_day):
        start = _safe_date(day.year, start_month, start_day)
        end = _safe_date(day.year, end_month, end_day)
        return (start, end) if start <= day <= end else None
    # Cross-year window such as New Year (Dec 27 -> Jan 7).
    if day >= _safe_date(day.year, start_month, start_day):
        return _safe_date(day.year, start_month, start_day), _safe_date(day.year + 1, end_month, end_day)
    if day <= _safe_date(day.year, end_month, end_day):
        return _safe_date(day.year - 1, start_month, start_day), _safe_date(day.year, end_month, end_day)
    return None


def _article(label: str) -> str:
    return "An" if label[:1].lower() in {"a", "e", "i", "o", "u"} else "A"


def _format_context(day: date, theme: Dict[str, Any], issue_type: str, title: str) -> Dict[str, Any]:
    label = str(theme["label"])
    month_name = day.strftime("%B")
    date_label = f"{month_name} {day.day}, {day.year}"
    month_year = f"{month_name} {day.year}"
    if issue_type == "monthly":
        eyebrow = (
            f"{label.upper()} · {month_year.upper()}"
            if len(label) > 14
            else f"THE MONTHLY EDIT · {label.upper()} · {month_year.upper()}"
        )
        headline = theme.get("monthly_headline") or f"{_article(label)} {label} collection for {month_name}"
    else:
        eyebrow = f"THE {label.upper()} EDIT · {date_label.upper()}"
        headline = theme.get("weekly_headline") or theme.get("headline") or f"{label} on Mirror Talk"
    return {
        "label": label,
        "label_upper": label.upper(),
        "date_label": date_label,
        "date_label_upper": date_label.upper(),
        "month_name": month_name,
        "month_year": month_year,
        "month_year_upper": month_year.upper(),
        "year": day.year,
        "title": title or "Mirror Talk",
        "eyebrow": eyebrow,
        "headline": headline,
        "intro": theme["monthly_intro"] if issue_type == "monthly" else theme["weekly_intro"],
    }


def _enrich_theme(
    theme: Dict[str, Any], day: date, issue_type: str, *, title: str = "",
) -> Dict[str, Any]:
    window = _window_for(theme, day)
    if window is None:
        raise ValueError("Theme is not active on this date.")
    start, end = window
    ctx = _format_context(day, theme, issue_type, title)
    subject_template = theme["monthly_subject"] if issue_type == "monthly" else theme["weekly_subject"]
    subject = str(subject_template).format(**ctx)
    return {
        "slug": theme["slug"],
        "label": theme["label"],
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "window_days": (end - start).days + 1,
        "keywords": tuple(theme.get("keywords") or ()),
        "palette": {**DEFAULT_PALETTE, **(theme.get("palette") or {})},
        "subject": subject,
        "greeting": theme.get("greeting") or "Hello {{first_name}},",
        "eyebrow": ctx["eyebrow"],
        "headline": ctx["headline"],
        "intro": ctx["intro"],
        "recommended_overline": theme.get("recommended_overline") or f"{theme['label']} collection",
        "recommended_heading": theme.get("recommended_heading") or "Conversations for this season",
    }


def active_seasonal_theme(reference: Any) -> Optional[Dict[str, Any]]:
    """Return the highest-priority seasonal theme active on this date."""
    day = _as_date(reference)
    matches: list[tuple[int, str, Dict[str, Any]]] = []
    for theme in SEASONAL_THEMES:
        window = _window_for(theme, day)
        if window is not None:
            matches.append((int(theme.get("priority") or 0), str(theme["slug"]), theme))
    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    matched = matches[0][2]
    start, end = _window_for(matched, day) or (day, day)
    enriched = _enrich_theme(matched, day, "weekly")
    enriched["window_start"] = start.isoformat()
    enriched["window_end"] = end.isoformat()
    enriched["window_days"] = (end - start).days + 1
    return enriched


def seasonal_theme_for_issue(
    reference: Any, issue_type: str, *, title: str = "",
) -> Optional[Dict[str, Any]]:
    """Return formatted seasonal copy for one weekly/monthly issue, if applicable."""
    day = _as_date(reference)
    issue_type = str(issue_type or "weekly").strip().casefold()
    if issue_type not in {"weekly", "monthly"}:
        return None
    active = active_seasonal_theme(day)
    if not active:
        return None
    theme = next(item for item in SEASONAL_THEMES if item["slug"] == active["slug"])
    window = _window_for(theme, day)
    if window is None:
        return None
    start, end = window
    # Month-long observances theme the monthly issue and the first weekly issue
    # in the window; short holiday windows theme every issue inside them.
    if issue_type == "weekly" and active["window_days"] > 18 and (day - start).days >= 7:
        return None
    return _enrich_theme(theme, day, issue_type, title=title)


def seasonal_calendar(reference: Any, *, upcoming: int = 3) -> Dict[str, Any]:
    """Return the current and upcoming seasonal newsletters for dashboard display."""
    day = _as_date(reference)
    current_theme = active_seasonal_theme(day)
    current = None
    if current_theme:
        current = {
            "slug": current_theme["slug"],
            "label": current_theme["label"],
            "window_start": current_theme["window_start"],
            "window_end": current_theme["window_end"],
        }
    occurrences: list[tuple[date, date, Dict[str, Any]]] = []
    for theme in SEASONAL_THEMES:
        if current_theme and theme["slug"] == current_theme["slug"]:
            continue
        for year in range(day.year - 1, day.year + 3):
            start_month, start_day = theme["start"]
            end_month, end_day = theme["end"]
            start = _safe_date(year, start_month, start_day)
            end_year = year + 1 if (start_month, start_day) > (end_month, end_day) else year
            end = _safe_date(end_year, end_month, end_day)
            if start >= day:
                occurrences.append((start, end, theme))
                break
    occurrences.sort(key=lambda item: (item[0], -int(item[2].get("priority") or 0), str(item[2]["slug"])))
    upcoming_items = []
    for start, end, theme in occurrences[: max(0, int(upcoming))]:
        upcoming_items.append({
            "slug": theme["slug"],
            "label": theme["label"],
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "days_until": (start - day).days,
        })
    return {
        "current": current,
        "upcoming": upcoming_items,
        "themes": [
            {
                "slug": theme["slug"],
                "label": theme["label"],
                "start_month": theme["start"][0],
                "start_day": theme["start"][1],
                "end_month": theme["end"][0],
                "end_day": theme["end"][1],
                "scope": "holiday" if int(theme.get("priority") or 0) >= 100 else "observance",
            }
            for theme in SEASONAL_THEMES
        ],
    }
