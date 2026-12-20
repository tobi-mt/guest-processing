#!/usr/bin/env python3
"""Generate bespoke AI artwork for episodes that have no podcast feed artwork yet."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from guest_database_manager.social_ai import backfill_generated_artwork  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=os.environ.get("MIRROR_TALK_DB_PATH")
        or ("/app/data/guest_database.db" if Path("/app/data/guest_database.db").is_file() else str(ROOT / "guest_database.db")),
    )
    parser.add_argument("--limit", type=int, default=0, help="Maximum number of images to generate (0 = all)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--force", action="store_true", help="Regenerate existing generated artwork")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--scheduled", action="store_true", help="Include unreleased scheduled episodes as well")
    args = parser.parse_args()
    summary = backfill_generated_artwork(
        args.db,
        limit=args.limit,
        workers=args.workers,
        force=args.force,
        dry_run=args.dry_run,
        include_scheduled=args.scheduled,
        log=lambda line: print(line, flush=True),
    )
    print(json.dumps({key: summary[key] for key in ("total_candidates", "generated", "failed", "skipped", "dry_run", "model", "dir")}, indent=2))
    return 0 if summary.get("failed", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
