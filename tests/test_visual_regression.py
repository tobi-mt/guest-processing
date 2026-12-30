"""Deterministic visual, responsive, contrast, and keyboard regression checks."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat

from guest_database_manager.web_interface import GuestWebService

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = {
    "interface-states": ROOT / "tests" / "visual_fixtures" / "interface_states.html",
    "booking-states": ROOT / "tests" / "visual_fixtures" / "booking_states.html",
    "intake-states": ROOT / "tests" / "visual_fixtures" / "intake_states.html",
}
BASELINES = ROOT / "tests" / "visual_baselines"
VIEWPORTS = {"mobile": (390, 844), "tablet": (820, 1000), "desktop": (1280, 900)}
PRIMARY_ROUTES = ("/dashboard", "/operations", "/planning", "/insights", "/availability", "/partners", "/accounts", "/account-settings", "/book", "/intake")


@pytest.fixture(scope="module")
def visual_server(tmp_path_factory):
    work = tmp_path_factory.mktemp("visual-web")
    database = work / "guest_database.db"
    shutil.copy2(ROOT / "guest_database.db", database)
    service = GuestWebService(database)
    cancelled_guest = service.create_guest({
        "full_name": "Visual Cancelled Interview",
        "email": "visual-cancelled@example.test",
    })
    service.update_guest_application_status(
        cancelled_guest["id"],
        "accepted",
        reason="Visual fixture represents a guest already accepted into operations.",
        actor="visual-qa",
    )
    service.create_interview({
        "guest_id": cancelled_guest["id"],
        "guest_name": cancelled_guest["full_name"],
        "guest_email": cancelled_guest["email"],
        "scheduled_for": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"),
        "status": "cancelled",
        "confirmation_status": "declined",
        "calendar_event_id": "visual-stale-calendar-event",
    })
    service.create_interview({
        "guest_name": "Visual Pending Interview",
        "guest_email": "visual-pending@example.test",
        "scheduled_for": (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
        "status": "scheduled",
        "confirmation_status": "pending",
    })
    service.create_episode({
        "guest_name": "Visual Episode Guest",
        "episode_title": "Visual Ready Episode",
        "production_status": "ready",
        "promotion_status": "ready",
    })
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.update({
        "PYTHONPATH": str(ROOT / "src"),
        "MIRROR_TALK_DASHBOARD_USERNAME": "visual-qa",
        "MIRROR_TALK_DASHBOARD_PASSWORD": "local-only",
        "MIRROR_TALK_DASHBOARD_SESSION_SECRET": "visual-regression-secret",
        "MIRROR_TALK_DASHBOARD_ROLE": "super_admin",
    })
    process = subprocess.Popen(
        [sys.executable, "-c", (
            "from guest_database_manager.web_interface import run_web_interface; "
            f"run_web_interface(port={port}, db_path={str(database)!r}, open_browser=False)"
        )], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            urllib.request.urlopen(f"{base}/healthz", timeout=.25)
            break
        except Exception:
            if process.poll() is not None:
                raise RuntimeError("Visual regression web server exited during startup")
            time.sleep(.05)
    else:
        process.terminate()
        raise RuntimeError("Visual regression web server did not become ready")
    yield base
    process.terminate()
    process.wait(timeout=5)


def _difference_ratio(expected: Path, actual: Path) -> float:
    with Image.open(expected).convert("RGB") as left, Image.open(actual).convert("RGB") as right:
        assert left.size == right.size
        stat = ImageStat.Stat(ImageChops.difference(left, right))
        return sum(stat.mean) / (255 * 3)


@pytest.mark.parametrize(("fixture_name", "fixture"), FIXTURES.items())
@pytest.mark.parametrize(("name", "size"), VIEWPORTS.items())
def test_interface_state_gallery_matches_visual_baseline(fixture_name, fixture, name, size, tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    expected = BASELINES / f"{fixture_name}-{name}.png"
    actual = tmp_path / expected.name
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": size[0], "height": size[1]}, device_scale_factor=1)
        page.goto(fixture.as_uri(), wait_until="load")
        page.screenshot(path=str(actual), full_page=True, animations="disabled")
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") == 0
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement !== document.body")
        browser.close()

    if os.getenv("UPDATE_VISUAL_BASELINES") == "1" or not expected.exists():
        BASELINES.mkdir(exist_ok=True)
        expected.write_bytes(actual.read_bytes())
    assert _difference_ratio(expected, actual) <= 0.002


@pytest.mark.parametrize("fixture", FIXTURES.values(), ids=FIXTURES.keys())
def test_state_gallery_text_contrast_meets_wcag_aa(fixture):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(fixture.as_uri(), wait_until="load")
        failures = page.evaluate("""
          () => {
            const channel = value => { value /= 255; return value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4; };
            const luminance = rgb => .2126 * channel(rgb[0]) + .7152 * channel(rgb[1]) + .0722 * channel(rgb[2]);
            const parse = value => (value.match(/[\\d.]+/g) || []).slice(0, 3).map(Number);
            const opaqueBackground = element => {
              for (let node = element; node; node = node.parentElement) {
                const color = getComputedStyle(node).backgroundColor;
                const parts = color.match(/[\\d.]+/g)?.map(Number) || [];
                if (parts.length >= 3 && (parts[3] ?? 1) >= .9) return parts.slice(0, 3);
              }
              return [13, 11, 17];
            };
            return [...document.querySelectorAll('body *')].filter(el => {
              if (!el.childNodes.length || ![...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) return false;
              const style = getComputedStyle(el); if (style.display === 'none' || style.visibility === 'hidden') return false;
              const fg = parse(style.color), bg = opaqueBackground(el); if (fg.length < 3) return false;
              const [hi, lo] = [luminance(fg), luminance(bg)].sort((a,b) => b-a);
              const ratio = (hi + .05) / (lo + .05);
              const large = parseFloat(style.fontSize) >= 24 || (parseFloat(style.fontSize) >= 18.66 && Number(style.fontWeight) >= 700);
              el.dataset.contrastRatio = ratio.toFixed(2);
              return ratio < (large ? 3 : 4.5);
            }).map(el => ({text: el.textContent.trim().slice(0, 80), ratio: el.dataset.contrastRatio, className: el.className}));
          }
        """)
        browser.close()
    assert failures == []


def test_button_labels_never_resolve_to_invisible_text():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(FIXTURES["interface-states"].as_uri(), wait_until="load")
        failures = page.evaluate("""() => [...document.querySelectorAll('button')].flatMap(button => {
          if (!button.textContent.trim() || getComputedStyle(button).display === 'none') return [];
          const style = getComputedStyle(button);
          const invisible = style.color === style.backgroundColor || style.color === 'transparent' ||
            style.webkitTextFillColor === 'transparent' || Number(style.opacity) === 0;
          return invisible ? [{text: button.textContent.trim(), color: style.color,
            background: style.backgroundColor, fill: style.webkitTextFillColor}] : [];
        })""")
        browser.close()
    assert failures == []


def test_primary_page_workflows_fit_mobile_tablet_and_desktop(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        console_errors = []
        page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: console_errors.append(str(error)))
        page.goto(f"{visual_server}/dashboard-login")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/dashboard")

        failures = []
        for viewport_name, (width, height) in VIEWPORTS.items():
            page.set_viewport_size({"width": width, "height": height})
            for route in PRIMARY_ROUTES:
                page.goto(f"{visual_server}{route}", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => !document.body.classList.contains('page-loading') && "
                    "!document.body.classList.contains('booking-loading')",
                    timeout=5000,
                )
                overflow = page.evaluate("document.documentElement.scrollWidth - innerWidth")
                if overflow > 0:
                    failures.append(f"{viewport_name} {route}: {overflow}px horizontal overflow")
                utility_overlap = page.evaluate("""() => {
                  const utility = document.querySelector('.workspace-utility-bar');
                  const content = document.querySelector('.page-shell')?.firstElementChild;
                  if (!utility || !content || getComputedStyle(utility).display === 'none') return false;
                  const a = utility.getBoundingClientRect(), b = content.getBoundingClientRect();
                  return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
                }""")
                if utility_overlap:
                    failures.append(f"{viewport_name} {route}: workspace tools overlap page content")
                mobile_nav_height = page.evaluate("""() => {
                  const nav = document.querySelector('.mobile-workspace-nav');
                  return !nav || getComputedStyle(nav).display === 'none' ? 0 : nav.getBoundingClientRect().height;
                }""")
                if mobile_nav_height > 64:
                    failures.append(f"{viewport_name} {route}: mobile navigation wrapped to {mobile_nav_height:.0f}px")
                if viewport_name == "mobile" and route in ("dashboard", "operations", "planning"):
                    queue_items = page.locator("#workspace-action-queue .action-queue-item").count()
                    if queue_items > 3:
                        failures.append(f"{viewport_name} {route}: action queue shows {queue_items} items before expansion")
                    first_is_hero = page.evaluate(
                        "document.querySelector('.page-shell')?.firstElementChild?.classList.contains('hero')"
                    )
                    if not first_is_hero:
                        failures.append(f"{viewport_name} {route}: workspace identity is not first")
                timing = page.evaluate("""() => {
                  const nav = performance.getEntriesByType('navigation')[0];
                  return {dom: nav.domContentLoadedEventEnd, load: nav.loadEventEnd};
                }""")
                if timing["dom"] > 2000 or timing["load"] > 3000:
                    failures.append(
                        f"{viewport_name} {route}: slow local navigation "
                        f"({timing['dom']:.0f}ms DOM, {timing['load']:.0f}ms load)"
                    )
                page.keyboard.press("Tab")
                focused = page.evaluate("document.activeElement !== document.body")
                if not focused:
                    failures.append(f"{viewport_name} {route}: keyboard focus did not enter the page")
                invisible_buttons = page.evaluate("""() => [...document.querySelectorAll('button')].flatMap(button => {
                  const style = getComputedStyle(button);
                  if (!button.textContent.trim() || style.display === 'none') return [];
                  return style.color === style.backgroundColor || style.color === 'transparent' ||
                    style.webkitTextFillColor === 'transparent' || Number(style.opacity) === 0
                    ? [button.textContent.trim()] : [];
                })""")
                if invisible_buttons:
                    failures.append(f"{viewport_name} {route}: invisible button labels {invisible_buttons}")
        browser.close()
    failures.extend(f"browser console: {error}" for error in console_errors)
    assert failures == []


def test_cancelled_interview_and_mixed_action_queue_regression(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        browser_errors = []
        page.on("console", lambda message: browser_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: browser_errors.append(str(error)))
        page.goto(f"{visual_server}/dashboard-login")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/dashboard")
        page.goto(
            f"{visual_server}/operations?q=Visual%20Cancelled%20Interview&preset=booking_risks",
            wait_until="domcontentloaded",
        )
        page.wait_for_function("() => document.querySelectorAll('.operations-card').length === 1")

        cancelled_card = page.locator(".operations-card").filter(has_text="Visual Cancelled Interview")
        assert cancelled_card.get_by_role("button", name="Reschedule Booking").is_visible()
        assert cancelled_card.get_by_role("button", name="Prepare Interview").count() == 0
        assert cancelled_card.get_by_text("Interview Preparation", exact=True).count() == 0
        assert page.locator("#workspace-action-queue .action-queue-item").filter(
            has_text="Visual Cancelled Interview"
        ).count() == 0
        assert page.locator("#operations-alerts").get_by_text("Visual Cancelled Interview", exact=True).is_visible()

        expected_domains = {"guest": "Guests", "interview": "Interviews", "episode": "Episodes"}
        for domain, label in expected_domains.items():
            page.get_by_role("button", name=f"{label} ", exact=False).click()
            domains = page.locator("#workspace-action-queue .action-domain").all_text_contents()
            assert domains, f"The {label} category should contain its seeded work item."
            assert {value.strip().lower() for value in domains} == {domain}

        page.locator('[data-action-category="all"]').click()
        page.locator('[data-action-bucket="all"]').click()
        page.locator("[data-action-sort]").select_option("category")
        expand = page.locator("[data-action-expand]")
        if expand.count():
            expand.click()
        domains = [value.strip().lower() for value in page.locator(
            "#workspace-action-queue .action-domain"
        ).all_text_contents()]
        domain_rank = {"guest": 0, "interview": 1, "episode": 2}
        assert [domain_rank[value] for value in domains] == sorted(domain_rank[value] for value in domains)

        for sort_mode in ("priority", "due"):
            page.locator("[data-action-sort]").select_option(sort_mode)
            expand = page.locator("[data-action-expand]")
            if expand.count():
                expand.click()
            rendered_titles = page.locator("#workspace-action-queue .action-queue-item h3").all_text_contents()
            expected_titles = page.evaluate("""mode => {
              const items = [...(document.querySelector('#workspace-action-queue').actionQueuePayload?.items || [])];
              return items.map((item, index) => ({item, index})).sort((left, right) => {
                if (mode === 'due') {
                  const leftDue = Date.parse(left.item.due_at || '') || Number.MAX_SAFE_INTEGER;
                  const rightDue = Date.parse(right.item.due_at || '') || Number.MAX_SAFE_INTEGER;
                  if (leftDue !== rightDue) return leftDue - rightDue;
                }
                return Number(right.item.priority_score || 0) - Number(left.item.priority_score || 0) ||
                  left.index - right.index;
              }).map(({item}) => item.title);
            }""", sort_mode)
            assert rendered_titles == expected_titles

        cancelled_card.get_by_role("button", name="Reschedule Booking").click()
        assert page.locator('#interview-form [name="guest_name"]').input_value() == "Visual Cancelled Interview"
        assert page.locator('#interview-form [name="status"]').input_value() == "cancelled"
        assert "change the status to Scheduled" in page.locator("#interview-message").inner_text()

        page.set_viewport_size({"width": 390, "height": 844})
        page.locator('[data-action-category="all"]').click()
        page.locator('[data-action-bucket="all"]').click()
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") == 0
        assert page.locator("#workspace-action-queue .action-queue-item").count() <= 3
        category_columns = page.locator(".action-category-filters").evaluate(
            "element => getComputedStyle(element).gridTemplateColumns.split(' ').length"
        )
        assert category_columns == 2
        assert browser_errors == []
        browser.close()


def test_workspace_defaults_and_cross_workspace_guest_lookup(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        browser_errors = []
        page.on("console", lambda message: browser_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: browser_errors.append(str(error)))
        page.goto(f"{visual_server}/dashboard-login")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/dashboard")
        page.wait_for_function("() => document.querySelectorAll('.guest-card').length > 0")
        assert "active" in page.locator('[data-guest-preset="all"]').get_attribute("class").split()
        assert "active" not in page.locator('[data-guest-preset="needs_review"]').get_attribute("class").split()

        page.goto(f"{visual_server}/dashboard?q=Visual%20Cancelled%20Interview", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('.guest-card').length === 1")
        assert page.locator(".guest-name").inner_text() == "Visual Cancelled Interview"
        assert "active" in page.locator('[data-guest-preset="all"]').get_attribute("class").split()

        page.goto(
            f"{visual_server}/dashboard?q=Visual%20Cancelled%20Interview&preset=needs_review",
            wait_until="domcontentloaded",
        )
        page.wait_for_function("() => document.querySelector('#guest-results-meta')?.textContent.length > 0")
        assert page.locator(".guest-card").count() == 0
        assert "active" in page.locator('[data-guest-preset="needs_review"]').get_attribute("class").split()

        page.goto(f"{visual_server}/operations", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelector('#interview-results-meta')?.textContent.length > 0")
        assert "active" in page.locator('[data-interview-preset="upcoming"]').get_attribute("class").split()

        page.goto(f"{visual_server}/planning", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelector('#episode-results-meta')?.textContent.length > 0")
        assert "active" in page.locator('[data-episode-preset="all"]').get_attribute("class").split()

        page.goto(f"{visual_server}/partners", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelector('[data-stage-filter=\"all\"]')")
        assert "is-active" in page.locator('[data-stage-filter="all"]').get_attribute("class").split()
        assert browser_errors == []
        browser.close()


def test_public_account_entry_pages_are_responsive_and_keyboard_accessible(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page()
        failures = []
        for viewport_name, (width, height) in VIEWPORTS.items():
            page.set_viewport_size({"width": width, "height": height})
            for route in ("/dashboard-login", "/account-recovery?token=visual-fixture"):
                page.goto(f"{visual_server}{route}", wait_until="load")
                overflow = page.evaluate("document.documentElement.scrollWidth - innerWidth")
                if overflow > 0:
                    failures.append(f"{viewport_name} {route}: {overflow}px horizontal overflow")
                page.keyboard.press("Tab")
                if not page.evaluate("document.activeElement !== document.body"):
                    failures.append(f"{viewport_name} {route}: keyboard focus did not enter the page")
        browser.close()
    assert failures == []


def test_reach_keeps_expanded_chart_and_episode_table_inside_a_narrow_viewport(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 320, "height": 844})
        page.route("**/api/podcast-insights*", lambda route: route.fulfill(json={
            "provider_strength": [{"provider": "spotify", "freshness": "current",
                                   "period_start": "2026-11-25", "period_end": "2026-11-26"}],
            "analytics_connectors": {
                "local_collectors": {"connections": {"spotify": {"enabled": True, "status": "error"}}},
                "openpodcast": {"status": "error", "last_error_code": "endpoint_failed:episodesDailyMetrics"},
                "public_ratings": {"status": "waiting", "last_run_at": None},
            },
            "daily_trends": {"spotify": [
                {"period": "2026-10-31", "downloads": 5, "plays": 7},
                {"period": "2026-11-01", "downloads": 6, "plays": 8},
            ]},
            "top_platform_content": [{
                "provider": "spotify", "title": "QA episode", "period_end": "2026-10-01",
                "metrics": {"plays_downloads": 10}, "freshness": "stale",
            }],
        }))
        page.goto(f"{visual_server}/insights")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/insights")

        trend = page.locator("#overall-performance-trend")
        trend.get_by_text("View exact values").click()
        assert trend.locator("table").is_visible()
        page.get_by_text("Explore performance", exact=True).click()
        assert page.locator("#insights-quality").get_by_text("Collection incomplete").is_visible()
        assert "OpenPodcast: sync failed" in page.locator("#insights-quality").inner_text()
        assert page.locator("#provider-strength").get_by_text("Sync failed").is_visible()
        assert page.locator("#public-ratings").get_by_text("Awaiting first ratings check").is_visible()
        page.locator("#reach-explore summary").click()
        badge = page.locator("#reach-explore").get_by_text("Refresh needed", exact=True)
        assert badge.is_visible()
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") == 0
        assert badge.evaluate("el => el.getClientRects().length") == 1
        browser.close()


def test_dashboard_keeps_guest_pipeline_as_main_column_and_growth_panel_below(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        browser_errors = []
        page.on("console", lambda message: browser_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: browser_errors.append(str(error)))
        page.goto(f"{visual_server}/dashboard-login")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/dashboard")
        page.wait_for_function("() => document.querySelectorAll('.guest-card').length > 0")
        page.wait_for_selector(".growth-home-panel")

        layout = page.evaluate("""() => {
          const box = (selector) => {
            const node = document.querySelector(selector);
            if (!node) return null;
            const rect = node.getBoundingClientRect();
            return { x: rect.x + scrollX, y: rect.y + scrollY, width: rect.width, height: rect.height };
          };
          const main = document.querySelector(".main-grid");
          const growth = document.querySelector(".growth-home-panel");
          const directSections = [...main.children]
            .filter((node) => node.tagName === "SECTION" && getComputedStyle(node).display !== "none")
            .map((node) => node.className);
          return {
            overflow: document.documentElement.scrollWidth - innerWidth,
            directSections,
            list: box(".main-grid > .list-panel"),
            form: box(".main-grid > .form-panel"),
            growth: box(".growth-home-panel"),
            growthInsideMain: growth ? main.contains(growth) : false,
          };
        }""")
        assert layout["overflow"] == 0
        assert layout["directSections"] == ["panel form-panel", "panel list-panel"]
        assert layout["form"]["x"] < layout["list"]["x"]
        assert layout["list"]["width"] > layout["form"]["width"] * 1.5
        assert abs(layout["form"]["y"] - layout["list"]["y"]) <= 2
        assert layout["growthInsideMain"] is False
        assert layout["growth"]["y"] >= layout["list"]["y"] + layout["list"]["height"]
        assert layout["growth"]["width"] > layout["list"]["width"]
        assert browser_errors == []
        browser.close()


def test_workspace_action_queue_is_contextual_and_availability_preview_renders(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        browser_errors = []
        page.on("console", lambda message: browser_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: browser_errors.append(str(error)))
        page.goto(f"{visual_server}/dashboard-login")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/dashboard")

        for route, domain in (("/operations", "interview"), ("/planning", "episode")):
            page.goto(f"{visual_server}{route}", wait_until="domcontentloaded")
            page.wait_for_function("() => document.querySelector('#workspace-action-queue [data-action-category]')")
            assert page.locator(f'#workspace-action-queue [data-action-category="{domain}"]').get_attribute("aria-pressed") == "true"
            domains = {value.strip().lower() for value in page.locator("#workspace-action-queue .action-domain").all_text_contents()}
            assert domains <= {domain}, f"{route} queue leaked items from other workspaces: {domains}"

        page.goto(f"{visual_server}/availability", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelector('#preview-summary')?.textContent.trim().length > 0")
        preview = page.evaluate("""() => ({
          summary: document.querySelector('#preview-summary').textContent.trim(),
          slots: document.querySelectorAll('#preview-slots span').length,
        })""")
        assert preview["summary"]
        assert preview["slots"] >= 0
        assert browser_errors == []
        browser.close()


def test_booking_invitation_state_is_clean_and_accessible(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        for width, height in ((1280, 900), (390, 844)):
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(f"{visual_server}/book", wait_until="domcontentloaded")
            page.wait_for_function("() => !document.body.classList.contains('booking-loading')")
            assert not page.locator(".booking-grid").is_visible()
            assert page.locator("#booking-invitation").is_visible()
            assert page.locator("#booking-proposal").get_attribute("aria-labelledby") is None
            assert page.locator("h1").count() == 1
            assert page.locator("h1").evaluate("el => el.getBoundingClientRect().width > 0")
            assert page.locator("#booking-invitation a.secondary-button").evaluate(
                "el => getComputedStyle(el).textDecorationLine === 'none'"
            )
            assert page.evaluate("document.documentElement.scrollWidth - innerWidth") == 0
            page.close()
        browser.close()


def test_planning_episode_form_autofills_linked_dates_and_keeps_statuses_advanced(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        browser_errors = []
        page.on("console", lambda message: browser_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: browser_errors.append(str(error)))
        page.goto(f"{visual_server}/dashboard-login")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/dashboard")
        page.goto(f"{visual_server}/planning", wait_until="domcontentloaded")
        page.wait_for_function("() => !document.body.classList.contains('page-loading') && document.querySelector('#episode-editor-create')")
        page.locator("#episode-editor-create").click()
        page.wait_for_selector("#episode-editor-modal:not(.hidden) #episode-form")
        today = page.evaluate("""() => {
          const d = new Date();
          return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
        }""")
        values = page.evaluate("""() => {
          const form = document.querySelector('#episode-form');
          return {
            interview: form.elements.interview_date.value,
            recording: form.elements.recording_date.value,
            releaseSectionStatuses: [...form.querySelectorAll('[data-episode-section="release"] select')].map(el => el.name),
            advancedStatuses: [...form.querySelectorAll('.planning-advanced select')].map(el => el.name),
          };
        }""")
        assert values["interview"] == today
        assert values["recording"] == today
        assert "release_status" not in values["releaseSectionStatuses"]
        assert "production_status" not in values["releaseSectionStatuses"]
        assert "promotion_status" not in values["releaseSectionStatuses"]
        assert {"release_status", "production_status", "promotion_status"} <= set(values["advancedStatuses"])
        page.locator('#episode-form [data-episode-section="release"] summary').click()
        page.locator('#episode-form [name="interview_date"]').fill("2026-11-02")
        assert page.locator('#episode-form [name="recording_date"]').input_value() == "2026-11-02"
        page.locator('#episode-form [name="recording_date"]').fill("2026-11-04")
        page.locator('#episode-form [name="interview_date"]').fill("2026-11-03")
        assert page.locator('#episode-form [name="recording_date"]').input_value() == "2026-11-04"
        assert browser_errors == []
        browser.close()


def test_planning_handoff_shows_guest_entry_and_thank_you_preview(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        browser_errors = []
        page.on("console", lambda message: browser_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: browser_errors.append(str(error)))
        page.goto(f"{visual_server}/dashboard-login")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/dashboard")

        episode = page.evaluate("""async () => {
          const csrf = decodeURIComponent((document.cookie.match(/(?:^|;\\s*)dashboard_csrf=([^;]+)/) || [])[1] || '');
          const response = await fetch('/api/episodes', {
            method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
            body: JSON.stringify({guest_name: 'Visual Thanks Guest', guest_email: 'visual-thanks@example.test', episode_title: 'Visual Thanks Episode'}),
          });
          return response.json();
        }""")
        page.goto(
            f"{visual_server}/planning?episode_id={episode['id']}&source=operations&action=thank_you&q=Visual%20Thanks%20Guest",
            wait_until="domcontentloaded",
        )
        page.wait_for_selector(f"#episode-list .operations-card[data-episode-id='{episode['id']}']")
        page.wait_for_selector("#episode-list [data-episode-appreciation-preview]:not(.hidden) [data-appreciation-subject]")
        assert page.locator("#episode-editor-modal").evaluate("el => el.classList.contains('hidden')")
        card = page.locator(f"#episode-list .operations-card[data-episode-id='{episode['id']}']")
        assert "episode-card-highlight" in card.get_attribute("class")
        assert card.locator("details.episode-card-disclosure").evaluate("el => el.open")
        assert card.locator("[data-episode-quick-thanks]").is_visible()
        assert "use this guest entry" not in page.locator("#episode-message").inner_text().lower()
        assert page.locator("#episode-message").inner_text().strip()

        # Editing in the full editor should return the operator to the same visible card.
        card.locator("[data-episode-action='form']").click()
        page.wait_for_selector("#episode-editor-modal:not(.hidden) #episode-form")
        page.locator('#episode-form [name="episode_title"]').fill("Visual Thanks Episode Updated")
        page.locator("#episode-submit-button").click()
        page.wait_for_function("() => document.querySelector('#episode-editor-modal').classList.contains('hidden')")
        updated = page.locator(f"#episode-list .operations-card[data-episode-id='{episode['id']}']")
        assert updated.is_visible()
        assert updated.get_by_text("Visual Thanks Episode Updated").first.is_visible()
        assert "episode-card-highlight" in updated.get_attribute("class")
        assert updated.locator("details.episode-card-disclosure").evaluate("el => el.open")
        assert browser_errors == []
        browser.close()


def test_thank_you_send_action_is_beside_tailor_and_sent_state_guides_navigation(visual_server):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        browser_errors = []
        page.on("console", lambda message: browser_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: browser_errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.route("**/api/episodes/*/send-appreciation", lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"ok": true}'
        ))
        page.goto(f"{visual_server}/dashboard-login")
        page.get_by_label("Username").fill("visual-qa")
        page.get_by_label("Password").fill("local-only")
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{visual_server}/dashboard")
        episode = page.evaluate("""async () => {
          const csrf = decodeURIComponent((document.cookie.match(/(?:^|;\\s*)dashboard_csrf=([^;]+)/) || [])[1] || '');
          const response = await fetch('/api/episodes', {
            method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
            body: JSON.stringify({guest_name: 'Visual Send Guest', guest_email: 'visual-send@example.test', episode_title: 'Visual Send Episode'}),
          });
          return response.json();
        }""")
        page.goto(
            f"{visual_server}/planning?episode_id={episode['id']}&source=operations&action=thank_you&q=Visual%20Send%20Guest",
            wait_until="domcontentloaded",
        )
        page.wait_for_selector("#episode-list [data-episode-appreciation-preview]:not(.hidden) [data-appreciation-send]")
        geometry = page.evaluate("""() => {
          const composer = document.querySelector("#episode-list [data-episode-appreciation-preview]");
          const tailor = composer.querySelector("[data-tailor-appreciation]").getBoundingClientRect();
          const send = composer.querySelector("[data-appreciation-send]").getBoundingClientRect();
          const notice = composer.querySelector("[data-appreciation-tailoring-notice]").getBoundingClientRect();
          const overlaps = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
          return {
            topDiff: Math.abs(tailor.top - send.top),
            gap: send.left - tailor.right,
            noticeOverlapsButtons: overlaps(notice, tailor) || overlaps(notice, send),
          };
        }""")
        assert geometry["topDiff"] < 8
        assert 0 <= geometry["gap"] < 120
        assert geometry["noticeOverlapsButtons"] is False
        page.locator("#episode-list [data-appreciation-send]").first.click()
        page.wait_for_selector("#episode-list .appreciation-success-banner")
        banner = page.locator("#episode-list .appreciation-success-banner").first
        assert banner.is_visible()
        assert banner.get_by_role("button", name="↑ Back to top").is_visible()
        assert banner.get_by_role("link", name="Open Guest Dashboard").is_visible()
        assert banner.get_by_role("link", name="Open Interview Ops").is_visible()
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(300)
        banner.get_by_role("button", name="↑ Back to top").click()
        page.wait_for_function("() => window.scrollY < 20")
        assert browser_errors == []
        browser.close()
