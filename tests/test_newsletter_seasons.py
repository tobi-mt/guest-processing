"""Tests for seasonal newsletter themes and their calendar windows."""

from __future__ import annotations

from datetime import date

from guest_database_manager.newsletter_seasons import (
    DEFAULT_PALETTE,
    active_seasonal_theme,
    seasonal_calendar,
    seasonal_theme_for_issue,
)


def test_active_seasonal_theme_calendar_windows():
    assert active_seasonal_theme(date(2026, 12, 22))["slug"] == "christmas"
    assert active_seasonal_theme(date(2026, 12, 26))["slug"] == "christmas"
    assert active_seasonal_theme(date(2026, 12, 27))["slug"] == "new_year"
    assert active_seasonal_theme(date(2027, 1, 7))["slug"] == "new_year"
    assert active_seasonal_theme(date(2027, 1, 8)) is None
    assert active_seasonal_theme(date(2026, 2, 10))["slug"] == "black_history_month"
    assert active_seasonal_theme(date(2028, 2, 29))["slug"] == "black_history_month"
    assert active_seasonal_theme(date(2026, 3, 10))["slug"] == "womens_history_month"
    assert active_seasonal_theme(date(2026, 4, 10))["slug"] == "earth_month"
    assert active_seasonal_theme(date(2026, 5, 10))["slug"] == "mental_health_month"
    assert active_seasonal_theme(date(2026, 6, 10))["slug"] == "pride_month"
    assert active_seasonal_theme(date(2026, 9, 20))["slug"] == "hispanic_heritage_month"
    assert active_seasonal_theme(date(2026, 10, 10))["slug"] == "hispanic_heritage_month"
    assert active_seasonal_theme(date(2026, 11, 10))["slug"] == "native_american_heritage_month"
    assert active_seasonal_theme(date(2026, 7, 15)) is None


def test_seasonal_theme_copy_and_window_scoping():
    christmas = seasonal_theme_for_issue(date(2026, 12, 22), "weekly", title="A Quiet Christmas")
    assert christmas is not None
    assert christmas["subject"] == "Merry Christmas from Mirror Talk: A Quiet Christmas"
    assert christmas["greeting"] == "Merry Christmas, {{first_name}},"
    assert christmas["eyebrow"] == "THE CHRISTMAS EDIT · DECEMBER 22, 2026"
    assert "Christmas" in christmas["headline"]
    assert christmas["palette"]["accent"] == "#a6332e"

    new_year = seasonal_theme_for_issue(date(2027, 1, 5), "weekly", title="Begin Again")
    assert new_year is not None
    assert new_year["subject"] == "Happy New Year from Mirror Talk: Begin Again"
    assert new_year["greeting"] == "Happy New Year, {{first_name}},"
    assert "New Year" in new_year["headline"]
    assert new_year["palette"]["accent"] == "#9a6a1f"

    monthly = seasonal_theme_for_issue(date(2026, 5, 4), "monthly")
    assert monthly is not None
    assert monthly["subject"] == (
        "The Mirror Talk Monthly · Mental Health Awareness Month: "
        "What we’re loving in May"
    )
    assert monthly["eyebrow"] == "MENTAL HEALTH AWARENESS MONTH · MAY 2026"
    assert monthly["recommended_overline"] == "Mental Health Awareness Month collection"
    assert monthly["palette"]["accent"] == "#2f6f73"

    # Themed months apply to the first weekly issue in the window and the monthly issue.
    assert seasonal_theme_for_issue(date(2026, 5, 4), "weekly", title="First Week") is not None
    assert seasonal_theme_for_issue(date(2026, 5, 19), "weekly", title="Later Week") is None
    assert seasonal_theme_for_issue(date(2026, 5, 19), "monthly") is not None
    assert seasonal_theme_for_issue(date(2026, 7, 15), "weekly", title="Summer") is None


def test_seasonal_calendar_reports_current_and_upcoming_themes():
    calendar = seasonal_calendar(date(2026, 12, 22), upcoming=2)
    assert calendar["current"]["slug"] == "christmas"
    assert calendar["upcoming"][0]["slug"] == "new_year"
    assert calendar["upcoming"][0]["days_until"] == 5
    assert calendar["upcoming"][0]["window_start"] == "2026-12-27"
    assert calendar["upcoming"][0]["window_end"] == "2027-01-07"
    assert any(
        theme["slug"] == "black_history_month" and theme["scope"] == "observance"
        for theme in calendar["themes"]
    )
    assert any(
        theme["slug"] == "christmas" and theme["scope"] == "holiday"
        for theme in calendar["themes"]
    )
    assert DEFAULT_PALETTE["accent"] == "#b65324"
