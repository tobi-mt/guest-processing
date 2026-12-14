#!/usr/bin/env python3
"""Watch the podcast clips folder and feed Social Studio automatically.

Scans for new short clips, fingerprints them so renames never double-post them,
reads duration and dimensions with ffprobe, registers them with the Social Studio
intake API, and stages the media the publisher needs for the next day.

Examples
--------
    python scripts/social_watch.py --dry-run
    python scripts/social_watch.py --once
    python scripts/social_watch.py --interval 900
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import requests

DEFAULT_FOLDER = Path.home() / "Documents" / "PODCAST" / "Podcast Videos" / "shorts"
DEFAULT_POSTED_FOLDER = Path.home() / "Documents" / "PODCAST" / "Podcast Videos" / "posted short clips"
CACHE_PATH = Path.home() / ".mirrortalk" / "social_watch_cache.json"
BASE_URL = "https://guest-processing-production.up.railway.app"
MAX_SECONDS = 90.0


def railway_values() -> dict:
    try:
        raw = subprocess.run(
            ["railway", "variables", "--json"], capture_output=True, text=True, check=True
        ).stdout
        return json.loads(raw)
    except Exception:
        return {}


def login(session: requests.Session, values: dict) -> str:
    last_error = ""
    for attempt in range(6):
        try:
            response = session.post(
                BASE_URL + "/api/dashboard/login",
                json={
                    "username": values.get("MIRROR_TALK_DASHBOARD_USERNAME", ""),
                    "password": values.get("MIRROR_TALK_DASHBOARD_PASSWORD", ""),
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            last_error = str(exc)
        else:
            if response.status_code < 500:
                response.raise_for_status()
                return session.cookies.get("dashboard_csrf", "")
            last_error = f"HTTP {response.status_code}"
        time.sleep(15)
    raise RuntimeError(f"Social Studio login failed after retries: {last_error}")


def fingerprint(path: Path, sample: int = 1024 * 1024) -> str:
    import hashlib

    size = path.stat().st_size
    digest = hashlib.sha256(str(size).encode())
    with path.open("rb") as handle:
        digest.update(handle.read(sample))
        if size > sample:
            handle.seek(max(sample, size - sample))
            digest.update(handle.read(sample))
    return digest.hexdigest()


def probe(path: Path) -> dict:
    try:
        raw = subprocess.run(
            [
                "ffprobe", "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(path),
            ],
            capture_output=True, text=True, check=True, timeout=120,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return {}
    info = json.loads(raw)
    streams = info.get("streams") or []
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
    try:
        duration = float((info.get("format") or {}).get("duration") or video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return {
        "duration_seconds": round(duration, 2),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "has_audio": has_audio,
    }


def candidate_files(folder: Path, initials: set[str]) -> list[Path]:
    files = sorted(
        path for path in folder.glob("*.mp4")
        if not path.name.startswith(".")
    )
    if not initials:
        return files
    selected = []
    for path in files:
        prefix = path.stem.split(" - ", 1)[0].strip().upper()
        if prefix in initials:
            selected.append(path)
    return selected


def load_cache() -> dict:
    try:
        return json.loads(CACHE_PATH.read_text())
    except Exception:
        return {}


def save_cache(cache: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(cache, indent=1))


def cached_description(path: Path, cache: dict) -> tuple[dict | None, bool]:
    """Return (description, already_sent) using size and mtime to avoid re-probing."""
    key = str(path.resolve())
    stat = path.stat()
    entry = cache.get(key) or {}
    unchanged = (
        entry.get("size") == stat.st_size
        and abs(float(entry.get("mtime") or 0) - stat.st_mtime) < 1
        and entry.get("content_hash")
    )
    if unchanged:
        return {
            "filename": path.name,
            "path": key,
            "content_hash": entry["content_hash"],
            "duration_seconds": entry.get("duration_seconds") or 0,
            "width": entry.get("width") or 0,
            "height": entry.get("height") or 0,
            "size_bytes": stat.st_size,
        }, bool(entry.get("sent"))
    description = describe(path)
    if not description:
        return None, False
    cache[key] = {
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "content_hash": description["content_hash"],
        "duration_seconds": description["duration_seconds"],
        "width": description["width"],
        "height": description["height"],
        "sent": False,
    }
    return description, False


def describe(path: Path) -> dict | None:
    meta = probe(path)
    if not meta:
        return None
    return {
        "filename": path.name,
        "path": str(path),
        "content_hash": fingerprint(path),
        "duration_seconds": meta["duration_seconds"],
        "width": meta["width"],
        "height": meta["height"],
        "size_bytes": path.stat().st_size,
    }


def trim_clip(source: Path, target_seconds: float) -> Path | None:
    """Cut a copy that fits a stricter platform, without re-encoding."""
    import tempfile

    handle = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
    handle.close()
    output = Path(handle.name)
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", str(source), "-t", f"{target_seconds:.2f}",
                "-c", "copy", "-avoid_negative_ts", "make_zero", str(output),
            ],
            capture_output=True, check=True, timeout=300,
        )
    except (subprocess.SubprocessError, OSError):
        output.unlink(missing_ok=True)
        return None
    return output


def move_posted(session: requests.Session, folder: Path, posted_folder: Path) -> int:
    """Move clips whose posts have all been published out of the active folder."""
    response = session.get(BASE_URL + "/api/social/clips/completed", timeout=60)
    if not response.ok:
        return 0
    moved = 0
    for entry in response.json().get("clips") or []:
        name = str(entry.get("source_filename") or "")
        if not name:
            continue
        source = folder / name
        if not source.is_file():
            continue
        posted_folder.mkdir(parents=True, exist_ok=True)
        target = posted_folder / name
        if target.exists():
            stem, suffix = target.stem, target.suffix
            counter = 1
            while (posted_folder / f"{stem} ({counter}){suffix}").exists():
                counter += 1
            target = posted_folder / f"{stem} ({counter}){suffix}"
        source.replace(target)
        moved += 1
        print(f"  moved posted clip {name} -> {target.parent.name}/")
    return moved


def stage_post(session: requests.Session, csrf: str, post_id: int, path: Path) -> bool:
    response = session.post(
        f"{BASE_URL}/api/social/media/post/{post_id}",
        data=path.read_bytes(),
        headers={
            "X-CSRF-Token": csrf,
            "Content-Type": "video/mp4",
            "Content-Length": str(path.stat().st_size),
        },
        timeout=600,
    )
    return response.status_code in {200, 201}


def stage(session: requests.Session, csrf: str, clip_id: int, path: Path) -> bool:
    response = session.post(
        f"{BASE_URL}/api/social/media/{clip_id}",
        data=path.read_bytes(),
        headers={
            "X-CSRF-Token": csrf,
            "Content-Type": "video/mp4",
            "Content-Length": str(path.stat().st_size),
        },
        timeout=600,
    )
    return response.status_code in {200, 201}


def run_once(args: argparse.Namespace, session: requests.Session, csrf: str) -> dict:
    folder = Path(args.folder).expanduser()
    initials = {item.strip().upper() for item in (args.initials or "").split(",") if item.strip()}
    items = []
    active_hashes: list[str] = []
    cache = load_cache()
    pending_paths: list[str] = []
    for path in candidate_files(folder, initials):
        if args.dry_run:
            meta = probe(path)
            print(f"  would inspect {path.name}: {meta.get('duration_seconds')}s")
            continue
        description, already_sent = cached_description(path, cache)
        if not description:
            continue
        active_hashes.append(description["content_hash"])
        if not already_sent:
            items.append(description)
            pending_paths.append(str(path.resolve()))
    if args.dry_run:
        save_cache(cache)
        return {"scanned": len(active_hashes), "dry_run": True, "new": len(items)}
    if not items and not active_hashes:
        save_cache(cache)
        return {"scanned": 0, "new": 0}

    response = session.post(
        BASE_URL + "/api/social/ingest",
        json={
            "items": items,
            "auto_schedule": not args.no_schedule,
            "active_hashes": active_hashes,
        },
        headers={"X-CSRF-Token": csrf},
        timeout=120,
    )
    print(f"intake HTTP {response.status_code}")
    if not response.ok:
        print(response.text[:500])
        return {"error": response.status_code}
    result = response.json()
    accepted = {
        str(entry.get("filename"))
        for entry in (result.get("results") or [])
        if entry.get("status") in {"registered", "duplicate"}
    }
    for key in pending_paths:
        if key in cache and Path(key).name in accepted:
            cache[key]["sent"] = True
    save_cache(cache)

    staged = 0
    if not args.no_stage:
        staged = stage_due(args, session, csrf)
    result["staged"] = staged
    return result


def stage_due(args: argparse.Namespace, session: requests.Session, csrf: str) -> int:
    folder = Path(args.folder).expanduser()
    response = session.get(BASE_URL + "/api/social/posts/staging?within_hours=36", timeout=60)
    if not response.ok:
        return 0
    staged = 0
    for entry in response.json().get("clips") or []:
        name = entry.get("source_filename") or ""
        path = folder / name
        if not path.is_file():
            candidates = list(folder.glob(f"*{Path(name).stem}*.mp4"))
            if not candidates:
                print(f"  missing local file for clip {entry.get('clip_id')}: {name}")
                continue
            path = candidates[0]
        trim = entry.get("trim_to_seconds")
        if trim:
            cut = trim_clip(path, float(trim))
            if not cut:
                print(f"  could not trim {path.name} for post {entry.get('post_id')}")
                continue
            try:
                if stage_post(session, csrf, int(entry["post_id"]), cut):
                    staged += 1
                    print(f"  staged trimmed {float(trim):.0f}s cut of {path.name} for post {entry['post_id']}")
            finally:
                cut.unlink(missing_ok=True)
            continue
        if stage(session, csrf, int(entry["clip_id"]), path):
            staged += 1
            print(f"  staged {path.name} for clip {entry['clip_id']}")
    return staged


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", default=str(DEFAULT_FOLDER))
    parser.add_argument("--posted-folder", default=str(DEFAULT_POSTED_FOLDER))
    parser.add_argument("--initials", default="", help="Comma-separated initials, e.g. GD,XB")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--once", action="store_true", help="Run a single pass (default)")
    parser.add_argument("--interval", type=int, default=0, help="Seconds between passes, 0 for one pass")
    parser.add_argument("--no-schedule", action="store_true", help="Register clips without scheduling")
    parser.add_argument("--no-stage", action="store_true", help="Register without uploading media")
    parser.add_argument("--stage-only", action="store_true", help="Only stage media for clips due soon")
    args = parser.parse_args()

    if args.dry_run:
        return 0 if run_once(args, requests.Session(), "") else 1

    session = requests.Session()
    values = railway_values()
    if not values:
        print("Could not read the dashboard credentials from Railway.")
        return 2
    csrf = login(session, values)

    while True:
        if args.stage_only:
            print(f"staged {stage_due(args, session, csrf)} clip(s)")
        else:
            result = run_once(args, session, csrf)
            print(json.dumps({key: value for key, value in result.items() if key != "results"}, indent=1))
            for entry in (result.get("results") or [])[:20]:
                schedule = entry.get("schedule") or {}
                slots = ", ".join(
                    f"{slot.get('platform')} {slot.get('date')} {slot.get('local_time')}"
                    for slot in (schedule.get("slots") or [])
                )
                print(
                    f"  {entry.get('filename')}: {entry.get('status')} "
                    f"guest={entry.get('guest') or '?'} conf={entry.get('confidence')} {slots}"
                )
            print(f"  staged for publishing: {result.get('staged', 0)}")
        moved = move_posted(session, Path(args.folder).expanduser(), Path(args.posted_folder).expanduser())
        if moved:
            print(f"  moved {moved} posted clip(s) to {args.posted_folder}")
        if args.interval <= 0:
            return 0
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    sys.exit(main())
