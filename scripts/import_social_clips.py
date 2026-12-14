#!/usr/bin/env python3
"""Import prepared short clips into the Mirror Talk Social Studio.

Run locally so the 7 GB of source video is uploaded once to Bundle.social; the
application stores only Bundle media IDs and clip metadata.
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import time
from pathlib import Path

import requests

DEFAULT_FOLDER = Path("/Users/tobi/Documents/PODCAST/Podcast Videos")
DEFAULT_MANIFEST = DEFAULT_FOLDER / "_clip_manifest.csv"
DEFAULT_BASE = "https://guest-processing-production.up.railway.app"
MAX_SECONDS = 90.0

GUEST_MAP = {
    "BB": "Ben Barbic",
    "BC": "Beatty Carmichael",
    "CH": "Cristine Hull",
    "DA": "Dale Atkinson",
    "EB": "Eric Brotman",
    "GD": "Garth Delikan",
    "JB": "Justin Buonomo",
    "KL": "Kris Land",
    "JGH": "John Graham Harper",
    "KA": "Kelsey Aida",
    "MO": "Meredith Oke",
    "MS": "Marty Simon",
    "PAF": "Paige Arnof-Fenn",
    "RR": "Richard Riccardi",
    "SP": "Srini Pillay",
    "TC": "Teesha Carter",
    "XB": "Xenia Brandstetter",
}


def railway_values() -> dict:
    try:
        raw = subprocess.run(
            ["railway", "variables", "--json"], capture_output=True, text=True, check=True
        ).stdout
        return json.loads(raw)
    except Exception:
        return {}


def login(session: requests.Session, base: str, values: dict) -> None:
    response = session.post(
        f"{base}/api/dashboard/login",
        json={
            "username": values.get("MIRROR_TALK_DASHBOARD_USERNAME", ""),
            "password": values.get("MIRROR_TALK_DASHBOARD_PASSWORD", ""),
        },
        timeout=30,
    )
    if response.status_code != 200:
        raise SystemExit(f"Dashboard login failed: {response.status_code} {response.text[:200]}")


def existing_filenames(session: requests.Session, base: str) -> set[str]:
    response = session.get(f"{base}/api/social/library", timeout=60)
    response.raise_for_status()
    return {
        item["source_filename"]
        for item in response.json().get("clips", [])
        if item.get("bundle_upload_id")
    }


def upload_clip(api_key: str, team_id: str, path: Path) -> str:
    headers = {"x-api-key": api_key, "accept": "application/json"}
    for attempt in range(3):
        try:
            with open(path, "rb") as handle:
                response = requests.post(
                    "https://api.bundle.social/api/v1/upload/",
                    headers=headers,
                    data={"teamId": team_id},
                    files={"file": (path.name, handle, "video/mp4")},
                    timeout=600,
                )
            if response.ok:
                return str(response.json().get("id") or "")
            print(f"  upload failed {response.status_code}: {response.text[:160]}")
        except requests.RequestException as exc:
            print(f"  upload error: {exc}")
        time.sleep(5 * (attempt + 1))
    return ""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--initials", default="", help="Comma-separated initials, e.g. GD,XB")
    parser.add_argument("--upload", action="store_true", help="Upload media to Bundle.social")
    parser.add_argument("--register", action="store_true", help="Register metadata in the app")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    values = railway_values()
    api_key = values.get("BUNDLE_SOCIAL_API_KEY", "").strip()
    team_id = values.get("BUNDLE_SOCIAL_TEAM_ID", "").strip()
    rows = []
    with open(args.manifest, encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            duration = float(row.get("duration_seconds") or 0)
            if duration <= 0 or duration > MAX_SECONDS:
                continue
            initials = row.get("initials", "").strip().upper()
            if args.initials and initials not in {item.strip().upper() for item in args.initials.split(",") if item.strip()}:
                continue
            path = args.folder / row["file"]
            if not path.exists():
                continue
            rows.append({
                "source_filename": row["file"],
                "initials": initials,
                "guest_name": GUEST_MAP.get(initials, row.get("guest") or ""),
                "topic": row.get("topic", "").strip(),
                "duration_seconds": duration,
                "width": int(row.get("width") or 0) or None,
                "height": int(row.get("height") or 0) or None,
                "size_bytes": path.stat().st_size,
                "_path": path,
            })
    if args.limit:
        rows = rows[: args.limit]
    print(f"short clips selected: {len(rows)}")

    session = requests.Session()
    login(session, args.base, values)
    csrf = session.cookies.get("dashboard_csrf") or ""
    already = existing_filenames(session, args.base) if args.register else set()
    rows = [row for row in rows if row["source_filename"] not in already]
    print(f"remaining after existing uploads: {len(rows)}")

    prepared = []
    for index, row in enumerate(rows, 1):
        path = row.pop("_path")
        upload_id = ""
        if args.upload and not args.dry_run:
            if not api_key or not team_id:
                raise SystemExit("Bundle.social credentials are missing.")
            print(f"[{index}/{len(rows)}] uploading {path.name} ({path.stat().st_size / 1e6:.0f} MB)")
            upload_id = upload_clip(api_key, team_id, path)
            if not upload_id:
                print("  skipped: upload failed")
                continue
        row["bundle_upload_id"] = upload_id
        prepared.append(row)

    if args.register and not args.dry_run and prepared:
        for start in range(0, len(prepared), 100):
            chunk = prepared[start : start + 100]
            response = session.post(
                f"{args.base}/api/social/clips/import",
                json={"clips": chunk},
                headers={"X-CSRF-Token": csrf},
                timeout=120,
            )
            if not response.ok:
                raise SystemExit(f"Registration failed: {response.status_code} {response.text[:300]}")
            print(f"registered {min(start + 100, len(prepared))}/{len(prepared)}")
    print("done")
    print(json.dumps({"selected": len(rows), "prepared": len(prepared), "uploaded": bool(args.upload)}, indent=1))


if __name__ == "__main__":
    main()
