"""Local-only browser collector for provider-limited podcast analytics.

Provider credentials and browser cookies remain in a dedicated local browser profile.
Only downloaded CSV contents are sent to the configured Mirror Talk server.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import getpass
import json
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests


COLLECTOR_TOKEN_ENV = "MIRROR_TALK_ANALYTICS_COLLECTOR_TOKEN"
KEYCHAIN_SERVICE = "MirrorTalkAnalyticsCollector"
PROVIDER_LOGIN_KEYCHAIN_PREFIX = "MirrorTalkAnalyticsProvider."
DEFAULT_URLS = {
    "spotify": "https://creators.spotify.com/analytics",
    "apple_podcasts": "https://podcastsconnect.apple.com/analytics",
}
LAUNCH_AGENT_PREFIX = "com.mirrortalk.analytics"
BROWSER_CHANNEL_ENV = "MIRROR_TALK_ANALYTICS_BROWSER_CHANNEL"
COLLECTOR_DEBUG_PORT_FILE = "CollectorDebugPort"
SPOTIFY_AUDIENCE_EXPORTS = ("age", "apps", "audience", "gender", "geography")


class LocalCollectorError(RuntimeError):
    """A safe collector failure that never contains session material."""


class ReauthenticationRequired(LocalCollectorError):
    """The provider requires a one-time owner authentication ceremony."""


def _collector_token() -> str:
    token = os.environ.get(COLLECTOR_TOKEN_ENV, "").strip()
    if token:
        return token
    if sys.platform == "darwin":
        result = subprocess.run(
            ["security", "find-generic-password", "-w", "-s", KEYCHAIN_SERVICE],
            check=False, capture_output=True, text=True,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    return ""


def save_collector_token() -> None:
    """Store the Railway ingestion token in the current macOS user's Keychain."""
    if sys.platform != "darwin":
        raise LocalCollectorError("Secure token setup is currently supported on macOS only.")
    token = getpass.getpass("Railway analytics collector token: ").strip()
    if len(token) < 32:
        raise LocalCollectorError("The collector token must contain at least 32 characters.")
    result = subprocess.run(
        [
            "security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE,
            "-a", getpass.getuser(), "-w", token,
        ],
        check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise LocalCollectorError("The collector token could not be saved in macOS Keychain.")


def save_provider_credentials(provider: str) -> None:
    """Store one provider's login in macOS Keychain for best-effort auto sign-in."""
    if sys.platform != "darwin":
        raise LocalCollectorError("Keychain-backed provider login setup is supported on macOS only.")
    provider = str(provider or "").strip().casefold()
    if provider not in set(DEFAULT_URLS):
        raise LocalCollectorError("Unknown provider for login setup.")
    email = input(f"{provider} account email or username: ").strip()
    if not email:
        raise LocalCollectorError("A provider account email or username is required.")
    password = getpass.getpass(f"{provider} password (stored only in macOS Keychain): ")
    if not password:
        raise LocalCollectorError("A provider password is required.")
    payload = json.dumps({"email": email, "password": password}, ensure_ascii=False)
    service = f"{PROVIDER_LOGIN_KEYCHAIN_PREFIX}{provider}"
    result = subprocess.run(
        ["security", "add-generic-password", "-U", "-s", service, "-a", getpass.getuser(), "-w", payload],
        check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise LocalCollectorError("The provider login could not be saved in macOS Keychain.")


def delete_provider_credentials(provider: str) -> bool:
    service = f"{PROVIDER_LOGIN_KEYCHAIN_PREFIX}{str(provider or '').strip().casefold()}"
    result = subprocess.run(
        ["security", "delete-generic-password", "-s", service, "-a", getpass.getuser()],
        check=False, capture_output=True, text=True,
    )
    return result.returncode == 0


def _provider_credentials(provider: str) -> dict[str, str] | None:
    if sys.platform != "darwin":
        return None
    service = f"{PROVIDER_LOGIN_KEYCHAIN_PREFIX}{str(provider or '').strip().casefold()}"
    result = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-a", getpass.getuser(), "-w"],
        check=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout.strip())
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    email = str(payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    if not email or not password:
        return None
    return {"email": email, "password": password}


def _server_url(value: str) -> str:
    url = str(value or "").strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc:
        return url
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return url
    raise LocalCollectorError("The collector server must use HTTPS (localhost is allowed for testing).")


def _profile_path(root: Path, provider: str) -> Path:
    path = root.expanduser().resolve() / provider
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def _post(server: str, token: str, path: str, payload: dict) -> dict:
    if len(token) < 32:
        raise LocalCollectorError(f"Set {COLLECTOR_TOKEN_ENV} to the Railway collector secret.")
    response = requests.post(
        f"{_server_url(server)}{path}",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
        timeout=90,
    )
    try:
        body = response.json()
    except ValueError as exc:
        raise LocalCollectorError("The dashboard returned an unreadable collector response.") from exc
    if not response.ok:
        raise LocalCollectorError(str(body.get("error") or "The dashboard rejected the collector request."))
    return body


def _status(server: str, token: str, provider: str, status: str, error_code: str = "") -> None:
    _post(server, token, "/api/analytics-connectors/local/status", {
        "provider": provider, "status": status, "error_code": error_code,
    })


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise LocalCollectorError(
            "Install the local collector with `python -m pip install -e '.[collector]'`, "
            "then run `playwright install chromium`."
        ) from exc
    return sync_playwright


def _browser_channel() -> str | None:
    """Prefer the installed Chrome release for owner-controlled provider sessions."""
    configured = os.environ.get(BROWSER_CHANNEL_ENV, "").strip()
    if configured:
        return None if configured.casefold() in {"bundled", "chromium"} else configured
    if sys.platform == "darwin" and Path("/Applications/Google Chrome.app").is_dir():
        return "chrome"
    if sys.platform.startswith("win") and any(
        (Path(root) / "Google/Chrome/Application/chrome.exe").is_file()
        for root in filter(None, (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")))
    ):
        return "chrome"
    if shutil.which("google-chrome") or shutil.which("google-chrome-stable"):
        return "chrome"
    return None


def _native_chrome_executable() -> str | None:
    if sys.platform == "darwin":
        candidate = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        return str(candidate) if candidate.is_file() else None
    if sys.platform.startswith("win"):
        for root in filter(None, (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"))):
            candidate = Path(root) / "Google/Chrome/Application/chrome.exe"
            if candidate.is_file():
                return str(candidate)
        return None
    return shutil.which("google-chrome") or shutil.which("google-chrome-stable")


def _available_loopback_port() -> int:
    """Select an ephemeral loopback port for the Chrome endpoint."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _collector_debug_port(
    profile_path: Path, *, create: bool = False, refresh: bool = False,
) -> int:
    path = profile_path / COLLECTOR_DEBUG_PORT_FILE
    try:
        port = int(path.read_text(encoding="utf-8").strip())
    except (FileNotFoundError, ValueError):
        port = 0
    if not refresh and 1 <= port <= 65535:
        return port
    if not create:
        return 0
    port = _available_loopback_port()
    path.write_text(str(port), encoding="utf-8")
    path.chmod(0o600)
    return port


def _configure_session_persistence(profile_path: Path) -> None:
    """Keep session-only provider cookies across dedicated Chrome restarts.

    Apple Podcasts Connect uses session-scoped Apple ID cookies. Chromium discards
    those when Chrome closes unless "Continue where you left off" is enabled. With
    that preference (and ``--restore-last-session``), the next scheduled run reuses
    the authenticated browser session instead of falling back to a password
    sign-in that Apple always challenges with MFA.
    """
    preferences_path = profile_path / "Default" / "Preferences"
    preferences_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        payload = json.loads(preferences_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    session = payload.get("session")
    if not isinstance(session, dict):
        session = {}
    if session.get("restore_on_startup") == 1:
        return
    session["restore_on_startup"] = 1
    payload["session"] = session
    temporary = preferences_path.with_name(f"{preferences_path.name}.collector-tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(preferences_path)


def _profile_lock_is_stale(lock_path: Path) -> bool:
    """Return True only when Chrome's profile lock names a dead process on this computer."""
    try:
        target = os.readlink(lock_path)
    except OSError:
        return False
    host, separator, pid_text = target.rpartition("-")
    if not separator or not pid_text.isdigit():
        return False
    local_host = socket.gethostname().split(".")[0].casefold()
    if host.split(".")[0].casefold() != local_host:
        return False
    try:
        os.kill(int(pid_text), 0)
    except ProcessLookupError:
        return True
    except (PermissionError, OverflowError):
        return False
    return False


def _launch_browser_context(playwright, *, profile_path: Path, headless: bool):
    _configure_session_persistence(profile_path)
    options = {
        "headless": headless,
        "accept_downloads": True,
        "args": ["--restore-last-session"],
    }
    channel = _browser_channel()
    if channel:
        options["channel"] = channel
    return playwright.chromium.launch_persistent_context(str(profile_path), **options)


@contextmanager
def _sync_browser_context(
    playwright, *, profile_path: Path, headless: bool, quiet_window: bool = False,
):
    """Reuse the owner's native Chrome session without a Playwright-owned launch.

    Some provider identity systems accept the dedicated profile in normal Chrome but
    invalidate the same session when Playwright launches the browser itself. Starting
    Chrome normally and attaching over its supported DevTools endpoint preserves the
    one-time owner login while keeping credentials and cookies on this computer.
    """
    native_chrome = _native_chrome_executable()
    if not native_chrome:
        context = _launch_browser_context(
            playwright, profile_path=profile_path, headless=headless,
        )
        try:
            yield context
        finally:
            context.close()
        return

    active_port_path = profile_path / "DevToolsActivePort"
    resident_port = _collector_debug_port(profile_path)
    active_port = 0
    try:
        active_port = int(active_port_path.read_text(encoding="utf-8").splitlines()[0])
    except (FileNotFoundError, IndexError, ValueError):
        active_port = 0
    candidate_ports: list[int] = []
    for port in (resident_port, active_port):
        if 1 <= port <= 65535 and port not in candidate_ports:
            candidate_ports.append(port)
    for port in candidate_ports:
        try:
            resident_browser = playwright.chromium.connect_over_cdp(
                f"http://127.0.0.1:{port}", timeout=5_000,
            )
        except Exception:
            resident_browser = None
        if resident_browser is not None and resident_browser.contexts:
            # Do not call browser.close(): Apple authentication is session-only, so
            # this owner-started browser intentionally remains available to later runs.
            yield resident_browser.contexts[0]
            return

    active_port_path.unlink(missing_ok=True)
    profile_lock_path = profile_path / "SingletonLock"
    if _profile_lock_is_stale(profile_lock_path):
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            (profile_path / name).unlink(missing_ok=True)
    if profile_lock_path.exists() or profile_lock_path.is_symlink():
        raise LocalCollectorError(
            "The dedicated Chrome window is open without collector access. Close that "
            "dedicated provider window once, then run the login command again. Future "
            "synchronizations will reuse the authenticated window automatically."
        )
    debug_port = _collector_debug_port(
        profile_path, create=True, refresh=bool(resident_port),
    )
    _configure_session_persistence(profile_path)
    arguments = [
        native_chrome,
        f"--user-data-dir={profile_path}",
        "--no-first-run",
        "--restore-last-session",
        f"--remote-debugging-port={debug_port}",
    ]
    if headless:
        arguments.append("--headless=new")
    elif quiet_window:
        # Native headed Chrome is required by the provider portals, but a scheduled
        # collection should not steal focus or cover the owner's work.
        arguments.extend(["--window-position=-32000,-32000", "--window-size=800,600"])
    arguments.append("about:blank")
    process = subprocess.Popen(
        arguments, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    browser = None
    try:
        deadline = time.monotonic() + 20
        port = debug_port
        while time.monotonic() < deadline and process.poll() is None:
            try:
                browser = playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{port}", timeout=1_000,
                )
                break
            except Exception:
                browser = None
                time.sleep(0.1)
                continue
        if browser is None:
            raise LocalCollectorError("The dedicated Chrome analytics session could not start.")
        if not browser.contexts:
            raise LocalCollectorError("The dedicated Chrome analytics session was unavailable.")
        yield browser.contexts[0]
    finally:
        if browser is not None:
            browser.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def _annotate_apple_export(csv_text: str, *, range_days: int | None, today: date | None = None) -> str:
    """Make Apple’s otherwise implicit analytics window explicit in every row."""
    if range_days is not None and not 1 <= range_days <= 366:
        raise LocalCollectorError("Apple Podcasts returned an unsupported analytics date range.")
    reader = csv.DictReader(StringIO(csv_text.lstrip("\ufeff")))
    headers = list(reader.fieldnames or [])
    if not headers:
        raise LocalCollectorError("Apple Podcasts returned an unreadable analytics report.")
    rows = list(reader)
    end = today or date.today()
    if range_days is None:
        release_dates = []
        for row in rows:
            raw = str(row.get("Release Date") or "").strip()
            for date_format in ("%Y-%m-%d", "%m/%d/%Y", "%Y%m%d"):
                try:
                    release_dates.append(datetime.strptime(raw[:10], date_format).date())
                    break
                except ValueError:
                    continue
        if not release_dates:
            raise LocalCollectorError("Apple Podcasts lifetime analytics did not include episode release dates.")
        start = min(release_dates)
    else:
        start = end - timedelta(days=range_days - 1)
    period_headers = ["Analytics Period Start", "Analytics Period End"]
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=[*headers, *period_headers], lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({
            **row,
            "Analytics Period Start": start.isoformat(),
            "Analytics Period End": end.isoformat(),
        })
    return output.getvalue()


def _annotate_spotify_episode_export(csv_text: str, *, today: date | None = None) -> str:
    """Attach an explicit lifetime window to Spotify's episode ranking export."""
    reader = csv.DictReader(StringIO(csv_text.lstrip("\ufeff")))
    headers = list(reader.fieldnames or [])
    required = {"Episode name", "Publish date", "Plays & downloads"}
    if not required.issubset(headers):
        raise LocalCollectorError("Spotify returned a different episode analytics report; nothing was uploaded.")
    rows = list(reader)
    end = today or date.today()
    output = StringIO()
    period_headers = ["Analytics Period Start", "Analytics Period End"]
    writer = csv.DictWriter(output, fieldnames=[*headers, *period_headers], lineterminator="\n")
    writer.writeheader()
    for row in rows:
        raw = str(row.get("Publish date") or "").strip()
        published = None
        for date_format in ("%m/%d/%Y", "%Y-%m-%d", "%b %d, %Y"):
            try:
                published = datetime.strptime(raw, date_format).date()
                break
            except ValueError:
                continue
        if published is None:
            raise LocalCollectorError("Spotify's episode export contained an unreadable publish date.")
        writer.writerow({**row, "Analytics Period Start": published.isoformat(),
                         "Analytics Period End": end.isoformat()})
    return output.getvalue()


def _spotify_reporting_window(csv_text: str) -> tuple[date, date]:
    reader = csv.DictReader(StringIO(csv_text.lstrip("\ufeff")))
    dates = []
    for row in reader:
        value = str(row.get("Date") or "").strip()
        for date_format in ("%m/%d/%Y", "%Y-%m-%d"):
            try:
                dates.append(datetime.strptime(value, date_format).date())
                break
            except ValueError:
                continue
    if not dates:
        raise LocalCollectorError("Spotify returned an analytics report without a valid reporting window.")
    return min(dates), max(dates)


def _annotate_analytics_window(csv_text: str, *, start: date, end: date) -> str:
    reader = csv.DictReader(StringIO(csv_text.lstrip("\ufeff")))
    headers = list(reader.fieldnames or [])
    if not headers:
        raise LocalCollectorError("The provider returned an unreadable analytics report.")
    output = StringIO()
    period_headers = ["Analytics Period Start", "Analytics Period End"]
    writer = csv.DictWriter(output, fieldnames=[*headers, *period_headers], lineterminator="\n")
    writer.writeheader()
    for row in reader:
        writer.writerow({
            **row,
            "Analytics Period Start": start.isoformat(),
            "Analytics Period End": end.isoformat(),
        })
    return output.getvalue()


def _spotify_dimension_schema(csv_text: str) -> str | None:
    headers = set(csv.DictReader(StringIO(csv_text.lstrip("\ufeff"))).fieldnames or [])
    for name, required in (
        ("audience", {"Date", "Total", "Returning", "New"}),
        ("gender", {"Gender", "Percentage"}),
        ("age", {"Age", "Total percentage"}),
        ("geography", {"Geo", "Percentage"}),
        ("apps", {"App", "Percentage"}),
    ):
        if required.issubset(headers):
            return name
    return None


def _visible_counter(page, label: str) -> int | None:
    """Read a labelled provider counter without depending on presentation markup."""
    text = page.locator("body").inner_text()
    number = r"([0-9][0-9,.]*[KkMm]?)"
    escaped = re.escape(label)
    for pattern in (
        rf"(?im)^\s*{escaped}\s*\n\s*{number}\s*$",
        rf"(?im)^\s*{number}\s*\n\s*{escaped}\s*$",
        rf"(?im)^\s*{escaped}\s+{number}\s*$",
        rf"(?im)^\s*{number}\s+{escaped}\s*$",
    ):
        match = re.search(pattern, text)
        if match:
            raw = match.group(1).replace(",", "")
            multiplier = 1
            if raw[-1:].casefold() == "k":
                multiplier, raw = 1_000, raw[:-1]
            elif raw[-1:].casefold() == "m":
                multiplier, raw = 1_000_000, raw[:-1]
            return round(float(raw) * multiplier)
    return None


def _audience_snapshot_csv(*, snapshot_date: date, followers: int | None, listeners: int | None) -> str | None:
    if followers is None and listeners is None:
        return None
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=["Snapshot Date", "Followers", "Listeners"], lineterminator="\n")
    writer.writeheader()
    writer.writerow({
        "Snapshot Date": snapshot_date.isoformat(),
        "Followers": "" if followers is None else followers,
        "Listeners": "" if listeners is None else listeners,
    })
    return output.getvalue()


def _spotify_home_url(analytics_url: str) -> str | None:
    match = re.search(r"/analytics/show/([^/?#]+)", analytics_url)
    if not match:
        return None
    return urljoin(analytics_url, f"/home/show/{match.group(1)}")


def _select_spotify_all_time(page) -> None:
    """Select Spotify's lifetime performance window before exporting."""
    semantic_trigger = page.get_by_role(
        "button", name=re.compile(r"^Select date range$", re.I),
    )
    visible_semantic_triggers = [
        semantic_trigger.nth(index)
        for index in range(semantic_trigger.count())
        if semantic_trigger.nth(index).is_visible()
    ]
    if len(visible_semantic_triggers) == 1:
        trigger = visible_semantic_triggers[0]
    elif len(visible_semantic_triggers) > 1:
        raise LocalCollectorError("Spotify exposed multiple performance range controls.")
    else:
        trigger = None
    labels = page.get_by_text("Last 30 days", exact=True)
    if trigger is None:
        for index in range(labels.count()):
            parent = labels.nth(index).locator("xpath=..")
            if parent.evaluate("(node) => node.tagName") == "BUTTON" and parent.is_visible():
                trigger = parent
                break
    if trigger is None:
        selected = page.get_by_text("All time", exact=True)
        for index in range(selected.count()):
            parent = selected.nth(index).locator("xpath=..")
            if parent.evaluate("(node) => node.tagName") == "BUTTON" and parent.is_visible():
                return
        raise LocalCollectorError("Spotify's performance range control was unavailable.")
    trigger.click()
    option = page.get_by_text("All time", exact=True)
    visible = [option.nth(index) for index in range(option.count()) if option.nth(index).is_visible()]
    if len(visible) != 1:
        raise LocalCollectorError("Spotify's all-time performance option was unavailable or ambiguous.")
    visible[0].click()
    page.wait_for_timeout(3_000)


def _spotify_export_after(heading):
    """Return the Export control that belongs to one Spotify analytics section.

    Spotify renders the Performance and Trends sections inside one shared panel, so
    the nearest ancestor holding an Export button contains both controls. Each
    section's own control is the first Export button after its heading.
    """
    return heading.locator("xpath=following::button[normalize-space()='Export'][1]")


def _select_apple_all_time(page) -> None:
    """Select Apple's lifetime episode window and fail closed if it is unavailable."""
    trigger = page.get_by_role("button", name="Choose a date range")
    trigger.wait_for(state="visible", timeout=30_000)
    if re.search(r"all\s*time", trigger.inner_text(), re.I):
        return
    trigger.click()
    option = page.get_by_text(re.compile(r"^All\s+Time$", re.I), exact=False)
    visible = [option.nth(index) for index in range(option.count()) if option.nth(index).is_visible()]
    if len(visible) != 1:
        raise LocalCollectorError("Apple Podcasts did not expose an unambiguous all-time analytics option.")
    visible[0].click()
    page.wait_for_timeout(3_000)


def _download_csv(page, control, directory: Path, *, prefix: str = "") -> tuple[str, str]:
    with page.expect_download(timeout=90_000) as download_info:
        control.click()
    download = download_info.value
    filename = Path(download.suggested_filename).name
    destination = directory / f"{prefix}{filename}"
    download.save_as(destination)
    return filename, destination.read_text(encoding="utf-8-sig")


def _validate_provider_export(provider: str, csv_text: str) -> None:
    """Fail closed before uploading a provider file whose schema changed."""
    try:
        headers = set(csv.DictReader(StringIO(csv_text.lstrip("\ufeff"))).fieldnames or [])
    except csv.Error as exc:
        raise LocalCollectorError("The provider download was not valid CSV.") from exc
    if provider == "spotify":
        show_report = {
            "Date", "Plays & downloads", "Plays (on Spotify)",
            "Downloads (everywhere else)", "Audience",
        }
        episode_report = {
            "Episode name", "Publish date", "Plays & downloads",
            "Analytics Period Start", "Analytics Period End",
        }
        if not show_report.issubset(headers) and not episode_report.issubset(headers):
            raise LocalCollectorError(
                "Spotify returned a different analytics report; nothing was uploaded."
            )
    elif provider == "apple_podcasts":
        legacy = {"Show ID", "Date"}.issubset(headers)
        current = {
            "Show Name", "Episode ID", "Episode Title", "Release Date",
            "Unique Listeners", "Unique Engaged Listeners", "Plays",
            "Average Consumption", "Analytics Period Start", "Analytics Period End",
        }.issubset(headers)
        if not legacy and not current:
            raise LocalCollectorError(
                "Apple Podcasts returned a different analytics report; nothing was uploaded."
            )


def _first_visible(page, selectors: tuple[str, ...]):
    """Return the first visible locator among safe CSS selectors, or None."""
    for selector in selectors:
        try:
            locator = page.locator(selector)
            for index in range(min(locator.count(), 4)):
                item = locator.nth(index)
                if item.is_visible():
                    return item
        except Exception:
            continue
    return None


def _fill_visible(page, selectors: tuple[str, ...], value: str) -> bool:
    field = _first_visible(page, selectors)
    if field is None:
        return False
    try:
        field.fill(value)
        return True
    except Exception:
        return False


def _click_visible(page, selectors: tuple[str, ...]) -> bool:
    control = _first_visible(page, selectors)
    if control is None:
        return False
    try:
        control.click()
        return True
    except Exception:
        return False


def _attempt_automatic_login(page, provider: str, credentials: dict[str, str]) -> str:
    """Best-effort provider sign-in from local Keychain credentials.

    Returns ``success``, ``mfa_required``, ``unavailable`` or ``failed``. It never
    logs or raises with credential details. Providers can still require MFA or a
    CAPTCHA; in that case the owner must complete the browser ceremony once.
    """
    email_fields = (
        "#account_name_text_field", "input#login-username", 'input[name="username"]',
        'input[name="login"]', 'input[type="email"]', 'input[autocomplete="username"]',
        'input[autocomplete="email"]',
    )
    password_fields = (
        "#account_password_text_field", "input#login-password",
        'input[name="password"]', 'input[type="password"]',
        'input[autocomplete="current-password"]',
    )
    continuations = (
        "#sign-in", 'button[type="submit"]', 'button:has-text("Continue")',
        'button:has-text("Next")', 'button:has-text("Sign in")',
        'button:has-text("Log in")', "#login-btn",
    )
    submit_controls = (
        "#sign-in", "#login-btn", 'button[type="submit"]',
        'button:has-text("Sign in")', 'button:has-text("Log in")',
    )
    try:
        if not _fill_visible(page, email_fields, credentials["email"]):
            return "unavailable"
        if _first_visible(page, password_fields) is None:
            _click_visible(page, continuations)
            page.wait_for_timeout(2_000)
        if not _fill_visible(page, password_fields, credentials["password"]):
            return "unavailable"
        if not _click_visible(page, submit_controls):
            password_field = _first_visible(page, password_fields)
            if password_field is not None:
                password_field.press("Enter")
        page.wait_for_timeout(5_000)
        try:
            body_text = page.locator("body").inner_text(timeout=5_000).casefold()
        except Exception:
            body_text = ""
        mfa_markers = (
            "two-factor", "two factor", "verification code", "enter the code",
            "one-time code", "authentication code", "enter verification code",
            "check your device", "approve this sign-in", "verify your identity",
        )
        if (
            _first_visible(page, ('input[autocomplete="one-time-code"]', 'input[name="code"]')) is not None
            or any(marker in body_text for marker in mfa_markers)
        ):
            return "mfa_required"
        try:
            current_url = str(page.url or "")
        except Exception:
            current_url = ""
        if _first_visible(page, password_fields) is not None or re.search(
            r"/(?:login|signin|sign-in|IDMSWebAuth)(?:/|\?|$)", current_url, re.I
        ):
            return "failed"
        return "success"
    except Exception:
        return "failed"


def login(provider: str, *, profile_root: Path, url: str) -> None:
    """Open a dedicated local browser for a user-controlled login and MFA ceremony."""
    profile = _profile_path(profile_root, provider)
    native_chrome = _native_chrome_executable()
    if native_chrome:
        if sys.platform == "darwin":
            debug_port = _collector_debug_port(profile, create=True)
            _configure_session_persistence(profile)
            subprocess.Popen(
                [
                    native_chrome, f"--user-data-dir={profile}", "--no-first-run",
                    "--restore-last-session",
                    f"--remote-debugging-port={debug_port}", url,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            input(
                "Complete provider login and MFA in the dedicated Chrome window, "
                "leave that window open or minimized for automatic sync, then press Enter here: "
            )
            return
        process = subprocess.Popen(
            [native_chrome, f"--user-data-dir={profile}", "--no-first-run", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            input("Complete provider login and MFA in Chrome, then press Enter here to retain the local session: ")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
        return

    sync_playwright = _playwright()
    with sync_playwright() as playwright:
        context = _launch_browser_context(
            playwright,
            profile_path=profile,
            headless=False,
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=90_000)
        input("Complete provider login and MFA in the browser, then press Enter here to retain the local session: ")
        context.close()


def _select_spotify_audience_exports(
    raw_exports: dict[str, tuple[str, str]], *, window_start: date, window_end: date,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Annotate available Spotify breakdowns and name the ones that cannot be uploaded.

    Spotify suppresses some breakdowns below its privacy thresholds or while its UI
    hydrates. Missing breakdowns must not block the show and episode reports; each
    uploaded breakdown still carries its own exact window. Audience, gender and age
    share the recent window that only the audience export states.
    """
    recent_window = (
        _spotify_reporting_window(raw_exports["audience"][1]) if "audience" in raw_exports else None
    )
    selected: dict[str, tuple[str, str]] = {}
    for name in SPOTIFY_AUDIENCE_EXPORTS:
        if name not in raw_exports:
            continue
        if name in {"audience", "gender", "age"}:
            if recent_window is None:
                continue
            start, end = recent_window
        else:
            start, end = window_start, window_end
        export_name, export_csv = raw_exports[name]
        selected[name] = (export_name, _annotate_analytics_window(export_csv, start=start, end=end))
    missing = sorted(set(SPOTIFY_AUDIENCE_EXPORTS) - set(selected))
    return [selected[name] for name in sorted(selected)], missing


def sync_once(
    provider: str, *, server: str, token: str, profile_root: Path, url: str,
    headed: bool = False, quiet_window: bool = False,
) -> dict:
    """Download one explicitly labelled provider CSV and upload it through the safe ingestion boundary."""
    sync_playwright = _playwright()
    stage = "browser_session"
    status_reported = False
    try:
        uploads: list[tuple[str, str]] = []
        missing_reports: list[str] = []
        with sync_playwright() as playwright, tempfile.TemporaryDirectory(prefix="mirror-talk-analytics-") as temp_dir:
            with _sync_browser_context(
                playwright,
                profile_path=_profile_path(profile_root, provider),
                headless=not headed,
                quiet_window=quiet_window,
            ) as context:
                page = context.pages[0] if context.pages else context.new_page()
                stage = "provider_page"
                page.goto(url, wait_until="domcontentloaded", timeout=90_000)
                page.wait_for_timeout(3_000)
                password_fields = page.locator('input[type="password"]')
                visible_password = any(
                    password_fields.nth(index).is_visible()
                    for index in range(password_fields.count())
                )
                if visible_password or re.search(r"/(?:login|signin|sign-in|IDMSWebAuth|auth)(?:/|\?|$)", page.url, re.I):
                    login_path = urlsplit(page.url).path[:160]
                    credentials = _provider_credentials(provider)
                    if credentials:
                        stage = "provider_automatic_login"
                        outcome = _attempt_automatic_login(page, provider, credentials)
                        if outcome == "success":
                            page.goto(url, wait_until="domcontentloaded", timeout=90_000)
                            page.wait_for_timeout(2_500)
                            visible_password = any(
                                page.locator('input[type="password"]').nth(index).is_visible()
                                for index in range(page.locator('input[type="password"]').count())
                            )
                        if outcome == "mfa_required":
                            _status(server, token, provider, "reauth_required", "provider_mfa_required")
                            status_reported = True
                            _notify_owner(
                                provider,
                                "Extra verification is required. Complete the provider sign-in once in the dedicated Chrome window.",
                            )
                            raise ReauthenticationRequired(
                                f"Provider MFA is required at {login_path or '/'}. "
                                "Complete verification in the dedicated Chrome window."
                            )
                    if visible_password or re.search(
                        r"/(?:login|signin|sign-in|IDMSWebAuth|auth)(?:/|\?|$)", page.url, re.I
                    ):
                        _status(server, token, provider, "reauth_required", "provider_login_required")
                        status_reported = True
                        raise ReauthenticationRequired(
                            f"Provider login or MFA is required at {login_path or '/'}. "
                            "Save local Keychain credentials with the collector save-login command, "
                            "or run the collector login command once."
                        )
                if provider == "spotify":
                    stage = "spotify_overview"
                    analytics_url = page.url
                    home_url = _spotify_home_url(analytics_url)
                    if home_url:
                        page.goto(home_url, wait_until="networkidle", timeout=90_000)
                        spotify_snapshot = _audience_snapshot_csv(
                            snapshot_date=date.today(),
                            followers=_visible_counter(page, "Followers"),
                            listeners=None,
                        )
                        if spotify_snapshot:
                            uploads.append(("spotify-audience-snapshot.csv", spotify_snapshot))
                        page.goto(analytics_url, wait_until="networkidle", timeout=90_000)
                    _select_spotify_all_time(page)
                    performance_heading = page.get_by_role(
                        "heading", name="Performance", exact=True,
                    )
                    performance_heading.wait_for(state="visible", timeout=30_000)
                    export_control = _spotify_export_after(performance_heading)
                    trends_heading = page.get_by_role("heading", name="Trends", exact=True)
                    trends_heading.wait_for(state="visible", timeout=30_000)
                    spotify_episode_export = _spotify_export_after(trends_heading)
                    apple_range_days = 0
                elif provider == "apple_podcasts":
                    show_link = page.locator(
                        'a[href*="/analytics/show/"][href$="/overview"]'
                    ).first
                    show_link.wait_for(state="visible", timeout=30_000)
                    show_href = show_link.get_attribute("href") or ""
                    if not show_href:
                        raise LocalCollectorError(
                            "The Apple Podcasts show analytics link was unavailable."
                        )
                    show_url = urljoin(page.url, show_href)
                    page.goto(show_url, wait_until="networkidle", timeout=90_000)
                    apple_snapshot = _audience_snapshot_csv(
                        snapshot_date=date.today(),
                        followers=_visible_counter(page, "Followers"),
                        listeners=_visible_counter(page, "Listeners"),
                    )
                    if apple_snapshot:
                        uploads.append(("apple-audience-snapshot.csv", apple_snapshot))
                    episodes_url = show_url.removesuffix("/overview") + "/episodes"
                    page.goto(episodes_url, wait_until="networkidle", timeout=90_000)
                    _select_apple_all_time(page)
                    apple_range_days = None
                    export_control = page.locator('a[href^="blob:"]').first
                    export_control.wait_for(state="visible", timeout=30_000)
                else:
                    apple_range_days = 0
                    export_control = page.get_by_role(
                        "button", name=re.compile(r"^(Export|Download CSV)$", re.I)
                    ).or_(page.get_by_role("link", name=re.compile(r"^(Export|Download CSV)$", re.I)))
                visible = [export_control.nth(index) for index in range(export_control.count())
                           if export_control.nth(index).is_visible()]
                if not visible:
                    _status(server, token, provider, "error", "export_control_changed")
                    status_reported = True
                    raise LocalCollectorError(
                        "The provider export control was not found; no control was clicked. "
                        "Run a headed sync to review the provider page."
                    )
                if len(visible) > 1 and provider != "spotify":
                    _status(server, token, provider, "error", "multiple_export_controls")
                    status_reported = True
                    raise LocalCollectorError(
                        f"The provider page exposed {len(visible)} export controls; no control was clicked. "
                        "The collector needs a more specific provider selector."
                    )
                # Spotify currently exposes a show-performance export followed by an episode-table
                # export. The first control is the supported daily show-level report.
                export_target = visible[0]
                stage = f"{provider}_show_export"
                filename, csv_text = _download_csv(page, export_target, Path(temp_dir))
                if provider == "apple_podcasts":
                    csv_text = _annotate_apple_export(
                        csv_text, range_days=apple_range_days,
                    )
                _validate_provider_export(provider, csv_text)
                uploads.append((filename, csv_text))
                if provider == "spotify":
                    window_start, window_end = _spotify_reporting_window(csv_text)
                    stage = "spotify_episode_export"
                    episode_name, episode_csv = _download_csv(
                        page, spotify_episode_export, Path(temp_dir), prefix="episodes-",
                    )
                    episode_csv = _annotate_spotify_episode_export(episode_csv)
                    _validate_provider_export(provider, episode_csv)
                    uploads.append((episode_name, episode_csv))
                    stage = "spotify_audience_exports"
                    page.get_by_role("tab", name="Audience", exact=True).click()
                    page.get_by_text("Audience breakdowns", exact=True).wait_for(
                        state="visible", timeout=30_000,
                    )
                    # The old tab panel remains briefly in the DOM while Spotify
                    # hydrates the five audience export controls.
                    page.wait_for_timeout(2_500)
                    # Spotify's audience exports are native buttons, but Chromium's
                    # CDP accessibility tree does not consistently expose their role.
                    audience_exports = page.locator("button").filter(
                        has_text=re.compile(r"^Export$")
                    )
                    raw_audience_exports: dict[str, tuple[str, str]] = {}
                    for index in range(audience_exports.count()):
                        control = audience_exports.nth(index)
                        if not control.is_visible():
                            continue
                        export_name, export_csv = _download_csv(
                            page, control, Path(temp_dir), prefix=f"audience-{index}-",
                        )
                        schema = _spotify_dimension_schema(export_csv)
                        if schema:
                            raw_audience_exports[schema] = (export_name, export_csv)
                    dimension_uploads, missing_reports = _select_spotify_audience_exports(
                        raw_audience_exports, window_start=window_start, window_end=window_end,
                    )
                    uploads.extend(dimension_uploads)
        totals = {"inserted": 0, "duplicates": 0, "submitted": 0}
        stage = "dashboard_upload"
        for upload_name, upload_csv in uploads:
            result = _post(server, token, "/api/analytics-connectors/local/ingest", {
                "provider": provider,
                "source_reference": upload_name,
                "csv_text": upload_csv,
            })
            for key in totals:
                totals[key] += int(result.get(key) or 0)
        if missing_reports:
            stage = "dashboard_status"
            _status(
                server, token, provider, "degraded",
                "missing_reports_" + "_".join(missing_reports),
            )
            return {"status": "degraded", "missing_reports": missing_reports, **totals}
        return {"status": "completed", **totals}
    except LocalCollectorError:
        if not status_reported:
            # Without this, a local failure leaves the dashboard showing the last success.
            safe_stage = re.sub(r"[^a-z0-9_]+", "_", stage.casefold()).strip("_")[:64] or "unknown"
            try:
                _status(server, token, provider, "error", f"collector_failed:{safe_stage}")
            except (LocalCollectorError, requests.exceptions.RequestException):
                pass
        raise
    except Exception as exc:
        safe_stage = re.sub(r"[^a-z0-9_]+", "_", stage.casefold()).strip("_")[:64] or "unknown"
        detail = (
            "Reports may already have been saved; rerunning the collector skips duplicates."
            if stage == "dashboard_upload"
            else "Reports were saved, but the dashboard did not record which reports were missing."
            if stage == "dashboard_status" else "No reports were uploaded."
        )
        try:
            _status(server, token, provider, "error", f"collector_failed:{safe_stage}")
        except (LocalCollectorError, requests.exceptions.RequestException):
            detail += " The dashboard did not acknowledge the failure status."
        raise LocalCollectorError(
            f"The local provider collection failed during {safe_stage.replace('_', ' ')}. {detail}"
        ) from exc


def scheduled_sync(
    provider: str, *, server: str, token: str, profile_root: Path, url: str,
    attempts: int = 3, retry_delays: tuple[float, ...] = (20, 90),
) -> dict:
    """Run one quiet, non-overlapping scheduled collection with bounded retries."""
    if attempts < 1:
        raise LocalCollectorError("The scheduled collector requires at least one attempt.")
    lock_dir = profile_root.expanduser().resolve() / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = lock_dir / f"{provider}.lock"
    with lock_path.open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "already_running", "inserted": 0, "duplicates": 0}
        last_error: LocalCollectorError | None = None
        last_result: dict | None = None
        for attempt in range(attempts):
            try:
                result = sync_once(
                    provider, server=server, token=token, profile_root=profile_root,
                    url=url, headed=True, quiet_window=True,
                )
            except ReauthenticationRequired:
                # MFA and login are owner actions. Repeating them in the background
                # only creates noise and can trigger provider security controls.
                _notify_owner(
                    provider,
                    "Sign-in or MFA is required. Run the collector login command once to resume daily updates.",
                )
                raise
            except LocalCollectorError as exc:
                last_error, last_result = exc, None
            else:
                if result.get("status") != "degraded":
                    return result
                # Saved reports are kept; a later attempt may expose the missing breakdowns.
                last_error, last_result = None, result
            if attempt + 1 >= attempts:
                break
            delay = retry_delays[min(attempt, len(retry_delays) - 1)] if retry_delays else 0
            time.sleep(max(0, delay))
        if last_result is not None:
            return last_result
        _notify_owner(
            provider,
            "Daily analytics collection failed after automatic retries. Check Podcast Reach for details.",
        )
        raise last_error or LocalCollectorError("The scheduled collector did not complete.")


def _notify_owner(provider: str, message: str) -> None:
    """Show a local macOS notification; never let alerting break collection."""
    if sys.platform != "darwin":
        return
    label = {"spotify": "Spotify", "apple_podcasts": "Apple Podcasts"}.get(provider, "Podcast")
    try:
        # Values are passed as argv so they are never interpreted as AppleScript.
        subprocess.run(
            [
                "osascript",
                "-e", "on run argv",
                "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                "-e", "end run",
                f"Mirror Talk {label} analytics", message,
            ],
            check=False, capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _launch_agent_payload(
    provider: str, *, server: str, profile_root: Path, hour: int = 6, minute: int = 15,
    python_executable: str | None = None, logs_dir: Path | None = None,
) -> dict:
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise LocalCollectorError("Schedule hour and minute must form a valid local time.")
    server = _server_url(server)
    logs = (logs_dir or (Path.home() / "Library" / "Logs" / "MirrorTalkAnalyticsCollector")).expanduser()
    label = f"{LAUNCH_AGENT_PREFIX}.{provider}"
    return {
        "Label": label,
        "ProgramArguments": [
            python_executable or sys.executable,
            "-m", "guest_database_manager.local_analytics_collector",
            "scheduled-sync", provider,
            # Provider analytics portals deliberately vary or suppress export controls
            # in headless Chrome. A normal, owner-visible Chrome session also reuses
            # the authentication ceremony that the collector is designed to retain.
            "--headed",
            "--server", server,
            "--profile-root", str(profile_root.expanduser().resolve()),
        ],
        "RunAtLoad": True,
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        # The collector drives an owner-visible provider portal. Marking it as a
        # background process causes macOS to background-throttle Chrome and some
        # portals omit their authenticated export UI under that launch context.
        "ProcessType": "Interactive",
        "LowPriorityIO": True,
        "Nice": 10,
        "ThrottleInterval": 300,
        "StandardOutPath": str(logs / f"{provider}.log"),
        "StandardErrorPath": str(logs / f"{provider}.error.log"),
    }


def install_schedule(
    provider: str, *, server: str, profile_root: Path, hour: int = 6, minute: int = 15,
    launch_agent_dir: Path | None = None, logs_dir: Path | None = None,
    load: bool = True,
) -> Path:
    """Install a daily, user-scoped macOS LaunchAgent for one provider."""
    if sys.platform != "darwin" and load:
        raise LocalCollectorError("Automatic local collector scheduling is currently supported on macOS only.")
    if load and len(_collector_token()) < 32:
        raise LocalCollectorError("Save the Railway collector token in macOS Keychain first.")
    agent_dir = (launch_agent_dir or (Path.home() / "Library" / "LaunchAgents")).expanduser()
    logs = (logs_dir or (Path.home() / "Library" / "Logs" / "MirrorTalkAnalyticsCollector")).expanduser()
    agent_dir.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    path = agent_dir / f"{LAUNCH_AGENT_PREFIX}.{provider}.plist"
    payload = _launch_agent_payload(
        provider, server=server, profile_root=profile_root, hour=hour, minute=minute,
        logs_dir=logs,
    )
    with path.open("wb") as handle:
        plistlib.dump(payload, handle, sort_keys=True)
    path.chmod(0o600)
    if load:
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", domain, str(path)], check=False, capture_output=True)
        result = subprocess.run(
            ["launchctl", "bootstrap", domain, str(path)], check=False, capture_output=True, text=True
        )
        if result.returncode != 0:
            raise LocalCollectorError("The daily collector schedule could not be loaded by macOS.")
    return path


def uninstall_schedule(
    provider: str, *, launch_agent_dir: Path | None = None, unload: bool = True,
) -> bool:
    if sys.platform != "darwin" and unload:
        raise LocalCollectorError("Automatic local collector scheduling is currently supported on macOS only.")
    path = (launch_agent_dir or (Path.home() / "Library" / "LaunchAgents")).expanduser() / (
        f"{LAUNCH_AGENT_PREFIX}.{provider}.plist"
    )
    if unload and path.exists():
        subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}", str(path)],
            check=False, capture_output=True,
        )
    if path.exists():
        path.unlink()
        return True
    return False


def setup_automation(*, server: str, profile_root: Path) -> list[Path]:
    """Perform the one-time owner ceremony and install both daily collectors."""
    if sys.platform != "darwin":
        raise LocalCollectorError("One-command analytics setup is currently supported on macOS only.")
    if len(_collector_token()) < 32:
        save_collector_token()
    token = _collector_token()
    if len(token) < 32:
        raise LocalCollectorError("The collector token was not available after secure setup.")

    paths: list[Path] = []
    for index, (provider, url) in enumerate(DEFAULT_URLS.items()):
        _post(server, token, "/api/analytics-connectors/local/register", {"provider": provider})
        login(provider, profile_root=profile_root, url=url)
        paths.append(install_schedule(
            provider,
            server=server,
            profile_root=profile_root,
            hour=6,
            minute=15 + index * 15,
        ))
    return paths


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mirror Talk local private-analytics collector")
    parser.add_argument(
        "command",
        choices=("setup", "save-token", "save-login", "delete-login", "login", "sync", "scheduled-sync", "install-schedule", "uninstall-schedule"),
    )
    parser.add_argument("provider", nargs="?", choices=tuple(DEFAULT_URLS))
    parser.add_argument("--server", default=os.environ.get("MIRROR_TALK_PUBLIC_URL", ""))
    parser.add_argument("--url", default="")
    parser.add_argument(
        "--profile-root", type=Path,
        default=Path.home() / "Library" / "Application Support" / "MirrorTalkAnalyticsCollector",
    )
    parser.add_argument("--headed", action="store_true", help="Show the provider page during synchronization")
    parser.add_argument("--hour", type=int, default=6, help="Local hour for the daily scheduled sync")
    parser.add_argument("--minute", type=int, default=15, help="Local minute for the daily scheduled sync")
    return parser


def main() -> None:
    args = create_parser().parse_args()
    if args.command == "setup":
        try:
            paths = setup_automation(server=args.server, profile_root=args.profile_root)
            print(f"Podcast analytics automation is active for {len(paths)} providers.")
        except LocalCollectorError as exc:
            print(f"Collector stopped: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.command == "save-token":
        try:
            save_collector_token()
            print("Collector token saved in macOS Keychain.")
        except LocalCollectorError as exc:
            print(f"Collector stopped: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        return
    if args.command == "delete-login":
        if not args.provider:
            raise SystemExit("A provider is required for this command.")
        try:
            removed = delete_provider_credentials(args.provider)
        except LocalCollectorError as exc:
            print(f"Collector stopped: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(f"Stored {args.provider} login {'removed' if removed else 'was not present'}.")
        return
    if not args.provider:
        raise SystemExit("A provider is required for this command.")
    url = args.url or DEFAULT_URLS[args.provider]
    if args.command == "save-login":
        try:
            save_provider_credentials(args.provider)
        except LocalCollectorError as exc:
            print(f"Collector stopped: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(f"{args.provider} login saved in macOS Keychain (never uploaded).")
        return
    try:
        if args.command == "login":
            login(args.provider, profile_root=args.profile_root, url=url)
            token = _collector_token()
            if args.server and len(token) >= 32:
                result = sync_once(
                    args.provider, server=args.server, token=token,
                    profile_root=args.profile_root, url=url, headed=True,
                )
                print(
                    f"{args.provider} authentication verified and synchronization completed: "
                    f"{result.get('inserted', 0)} inserted, {result.get('duplicates', 0)} duplicates."
                )
            else:
                print(
                    f"Local {args.provider} browser session retained; run sync once to verify it "
                    "because no server or saved collector credential was available."
                )
            print(f"No {args.provider} password was stored by Mirror Talk.")
            return
        if args.command == "install-schedule":
            path = install_schedule(
                args.provider, server=args.server, profile_root=args.profile_root,
                hour=args.hour, minute=args.minute,
            )
            print(f"Daily {args.provider} synchronization installed: {path}")
            return
        if args.command == "uninstall-schedule":
            removed = uninstall_schedule(args.provider)
            print(f"Daily {args.provider} synchronization {'removed' if removed else 'was not installed'}.")
            return
        runner = scheduled_sync if args.command == "scheduled-sync" else sync_once
        run_options = {
            "server": args.server, "token": _collector_token(),
            "profile_root": args.profile_root, "url": url,
        }
        if runner is sync_once:
            run_options["headed"] = args.headed
        result = runner(args.provider, **run_options)
        if result.get("status") == "already_running":
            print(f"{args.provider} synchronization is already running; this invocation exited quietly.")
            return
        print(f"{args.provider} synchronization completed: {result.get('inserted', 0)} inserted, "
              f"{result.get('duplicates', 0)} duplicates.")
    except LocalCollectorError as exc:
        print(f"Collector stopped: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
