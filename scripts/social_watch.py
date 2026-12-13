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

DEFAULT_FOLDER = Path.home() / "Documents" / "PODCAST" / "Podcast Videos"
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
    response = session.post(
        BASE_URL + "/api/dashboard/login",
        json={
            "username": values.get("MIRROR_TALK_DASHBOARD_USERNAME", ""),
            "password": values.get("MIRROR_TALK_DASHBOARD_PASSWORD", ""),
        },
        timeout=30,
    )
    response.raise_for_status()
    return session.cookies.get("dashboard_csrf", "")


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
    for path in candidate_files(folder, initials):
        if args.dry_run:
            meta = probe(path)
            print(f"  would inspect {path.name}: {meta.get('duration_seconds')}s")
            continue
        description = describe(path)
        if description:
            items.append(description)
    if args.dry_run or not items:
        return {"scanned": len(items), "dry_run": args.dry_run}

    response = session.post(
        BASE_URL + "/api/social/ingest",
        json={"items": items, "auto_schedule": not args.no_schedule},
        headers={"X-CSRF-Token": csrf},
        timeout=120,
    )
    print(f"intake HTTP {response.status_code}")
    if not response.ok:
        print(response.text[:500])
        return {"error": response.status_code}
    result = response.json()

    staged = 0
    if not args.no_stage:
        for entry in result.get("results") or []:
            clip_id = entry.get("clip_id")
            item = next((row for row in items if row["filename"] == entry.get("filename")), None)
            if not clip_id or not item:
                continue
            if entry.get("schedule", {}).get("status") not in {"scheduled", "waiting_for_platform"}:
                continue
            if stage(session, csrf, int(clip_id), Path(item["path"])):
                staged += 1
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
        if stage(session, csrf, int(entry["clip_id"]), path):
            staged += 1
            print(f"  staged {path.name} for clip {entry['clip_id']}")
    return staged


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", default=str(DEFAULT_FOLDER))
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
        if args.interval <= 0:
            return 0
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    sys.exit(main())
