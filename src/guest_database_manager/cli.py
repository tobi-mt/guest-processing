# SPDX-FileCopyrightText: 2024-present Guest Database Manager <admin@example.com>
#
# SPDX-License-Identifier: MIT
"""Command-line interface for Guest Database Manager."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

from guest_database_manager.constants import DEFAULT_DB_PATH
from guest_database_manager.database import GuestDatabase
from guest_database_manager.maintenance import (
    build_integrity_report,
    build_sqlite_scale_report,
    compact_rss_metadata_sync_audit,
    enable_wal_mode,
    prune_automation_runs,
    prune_pre_deploy_backups,
    vacuum_database,
    verify_backup_restore,
)
from guest_database_manager.podcast_release_readiness import PodcastReachReleaseReadiness
from guest_database_manager.web_interface import run_web_interface
from guest_database_manager.web_interface import GuestWebService


def create_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""
    parser = argparse.ArgumentParser(description="Guest Database Manager - Manage guest data from CSV/Excel files")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # Run Streamlit app
    app_parser = subparsers.add_parser("app", help="Launch the Streamlit web application")
    app_parser.add_argument("--port", type=int, default=8501, help="Port to run the Streamlit app on (default: 8501)")
    app_parser.add_argument(
        "--host", type=str, default="localhost", help="Host to run the Streamlit app on (default: localhost)"
    )

    web_parser = subparsers.add_parser("web", help="Launch the direct HTML/CSS/JS web interface")
    web_parser.add_argument("--port", type=int, default=8601, help="Port to run the web interface on (default: 8601)")
    web_parser.add_argument(
        "--host", type=str, default="127.0.0.1", help="Host to run the web interface on (default: 127.0.0.1)"
    )
    web_parser.add_argument(
        "--db",
        type=Path,
        default=Path(DEFAULT_DB_PATH),
        help=f"Database file path (default: {DEFAULT_DB_PATH})",
    )
    web_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Start the web interface without opening a browser automatically",
    )

    # Import data
    import_parser = subparsers.add_parser("import", help="Import data from a file")
    import_parser.add_argument("file", type=Path, help="Path to CSV or Excel file to import")
    import_parser.add_argument(
        "--db",
        type=Path,
        default=Path(DEFAULT_DB_PATH),
        help=f"Database file path (default: {DEFAULT_DB_PATH})",
    )

    # Show stats
    stats_parser = subparsers.add_parser("stats", help="Show database statistics")
    stats_parser.add_argument(
        "--db",
        type=Path,
        default=Path(DEFAULT_DB_PATH),
        help=f"Database file path (default: {DEFAULT_DB_PATH})",
    )

    # Clean database
    clean_parser = subparsers.add_parser("clean", help="Clean the database")
    clean_parser.add_argument(
        "--db",
        type=Path,
        default=Path(DEFAULT_DB_PATH),
        help=f"Database file path (default: {DEFAULT_DB_PATH})",
    )

    reminders_parser = subparsers.add_parser("reminders", help="Send weekly interview reminder emails")
    reminders_parser.add_argument(
        "--db",
        type=Path,
        default=Path(DEFAULT_DB_PATH),
        help=f"Database file path (default: {DEFAULT_DB_PATH})",
    )
    reminders_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview which reminders would be sent without sending emails",
    )

    calendar_sync_parser = subparsers.add_parser("calendar-sync", help="Sync Google Calendar interviews into podcast operations")
    calendar_sync_parser.add_argument(
        "--db",
        type=Path,
        default=Path(DEFAULT_DB_PATH),
        help=f"Database file path (default: {DEFAULT_DB_PATH})",
    )
    calendar_sync_parser.add_argument(
        "--days-ahead",
        type=int,
        default=30,
        help="How many days ahead to pull interview events from Google Calendar",
    )
    calendar_sync_parser.add_argument(
        "--query",
        type=str,
        default="",
        help="Optional Google Calendar search query to narrow synced events",
    )
    calendar_sync_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview which calendar events would sync without writing interviews",
    )

    integrity_parser = subparsers.add_parser("integrity", help="Run a read-only database integrity audit")
    integrity_parser.add_argument("--db", type=Path, default=Path(DEFAULT_DB_PATH))

    backup_parser = subparsers.add_parser("verify-backup", help="Verify backup and restore in temporary files")
    backup_parser.add_argument("--db", type=Path, default=Path(DEFAULT_DB_PATH))
    scale_parser = subparsers.add_parser("scale-report", help="Measure observable SQLite exit signals")
    scale_parser.add_argument("--db", type=Path, default=Path(DEFAULT_DB_PATH))
    prune_parser = subparsers.add_parser(
        "prune-backups", help="Delete old pre-deploy backups, keeping the newest N"
    )
    prune_parser.add_argument(
        "--dir",
        type=Path,
        default=Path(DEFAULT_DB_PATH).parent / "backups",
        help="Backup directory (default: <database directory>/backups)",
    )
    prune_parser.add_argument("--keep", type=int, default=3, help="Number of newest pre-deploy backups to keep")
    maintenance_parser = subparsers.add_parser(
        "maintenance",
        help="Compact repeated RSS sync audit snapshots, prune noisy automation history, and optionally reclaim space",
    )
    maintenance_parser.add_argument("--db", type=Path, default=Path(DEFAULT_DB_PATH))
    maintenance_parser.add_argument(
        "--apply", action="store_true",
        help="Write changes. Without this flag the command reports what would change only.",
    )
    maintenance_parser.add_argument(
        "--retention-days", type=int, default=7,
        help="Days of completed email-outbox automation history to keep (default: 7).",
    )
    maintenance_parser.add_argument(
        "--stale-hours", type=int, default=24,
        help="Mark running automation records older than this as failed (default: 24).",
    )
    maintenance_parser.add_argument(
        "--vacuum", action="store_true",
        help="Rebuild the SQLite file after applying changes to reclaim freed pages.",
    )
    maintenance_parser.add_argument(
        "--wal", action="store_true",
        help="Switch the database journal to WAL after applying changes.",
    )
    podcast_release_parser = subparsers.add_parser(
        "podcast-release-readiness",
        help="Fail unless Podcast Reach distribution and analytics are release-ready",
    )
    podcast_release_parser.add_argument("--db", type=Path, default=Path(DEFAULT_DB_PATH))

    return parser


def run_streamlit_app(host: str = "localhost", port: int = 8501) -> None:
    """Launch the Streamlit application."""
    try:
        # Get the path to the app module
        app_path = Path(__file__).parent / "app.py"
        src_root = app_path.parent.parent

        # Run streamlit
        cmd = [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            str(app_path),
            "--server.address",
            host,
            "--server.port",
            str(port),
        ]
        env = os.environ.copy()
        existing_pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            f"{src_root}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else str(src_root)
        )

        print(f"🚀 Starting Streamlit app at http://{host}:{port}")
        subprocess.run(cmd, check=False, env=env)

    except ImportError:
        print("❌ Streamlit is not installed. Please install it with: pip install streamlit")
        sys.exit(1)
    except (subprocess.SubprocessError, OSError) as e:
        print(f"❌ Error starting Streamlit app: {e}")
        sys.exit(1)


def import_data(file_path: Path, db_path: Path) -> None:
    """Import data from a file."""
    if not file_path.exists():
        print(f"❌ File not found: {file_path}")
        sys.exit(1)

    print(f"📁 Importing data from {file_path}")

    try:
        db = GuestDatabase(db_path)
        result = db.add_guest_from_csv(file_path)

        if result["errors"] == 0:
            print("✅ Import successful!")
            print(f"   New guests: {result['imported']}")
            print(f"   Updated guests: {result['updated']}")
            print(f"   Skipped rows: {result['skipped']}")
            print(f"   Errors: {result['errors']}")
        else:
            print("❌ Import completed with errors.")
            print(f"   New guests: {result['imported']}")
            print(f"   Updated guests: {result['updated']}")
            print(f"   Skipped rows: {result['skipped']}")
            print(f"   Errors: {result['errors']}")
            sys.exit(1)

    except (OSError, ValueError) as e:
        print(f"❌ Error during import: {e}")
        sys.exit(1)


def show_stats(db_path: Path) -> None:
    """Show database statistics."""
    try:
        db = GuestDatabase(db_path)
        stats = db.get_guest_stats()

        print("📊 Guest Database Statistics")
        print("=" * 30)
        print(f"Total guests: {stats['total']}")
        print(f"Processed: {stats['processed']}")
        print(f"Unprocessed: {stats['unprocessed']}")

        if stats["total"] > 0:
            completion_rate = (stats["processed"] / stats["total"]) * 100
            print(f"Completion rate: {completion_rate:.1f}%")

    except (OSError, ValueError) as e:
        print(f"❌ Error getting statistics: {e}")
        sys.exit(1)


def clean_database(db_path: Path) -> None:
    """Clean the database."""
    try:
        db = GuestDatabase(db_path)

        print("🧹 Cleaning database...")
        result = db.clean_database()

        if result["removed"] or result["fixed"]:
            print("✅ Database cleaned successfully!")
            print(f"   Duplicates removed: {result['removed']}")
            print(f"   Records fixed: {result['fixed']}")
        else:
            print("ℹ️ Database was already clean.")

    except (OSError, ValueError) as e:
        print(f"❌ Error cleaning database: {e}")
        sys.exit(1)


def send_weekly_reminders(db_path: Path, dry_run: bool = False) -> None:
    """Send or preview weekly interview reminders."""
    try:
        service = GuestWebService(db_path)
        result = service.send_due_weekly_reminders(dry_run=dry_run)

        if dry_run:
            print(f"🗓️ Weekly reminder preview: {result['count']} interview(s) due")
            for interview in result["interviews"]:
                print(f" - {interview['guest_name']} | {interview['scheduled_for_display']}")
            return

        print(f"📨 Sent {result['count']} weekly reminder(s)")
        for sent_interview in result["sent"]:
            print(f" - {sent_interview['guest_name']} | {sent_interview['scheduled_for_display']}")

        if result["errors"]:
            print("⚠️ Some reminders could not be sent:")
            for error in result["errors"]:
                print(f" - {error['guest_name']}: {error['error']}")

    except (OSError, ValueError) as e:
        print(f"❌ Error sending reminders: {e}")
        sys.exit(1)


def sync_google_calendar(db_path: Path, days_ahead: int = 30, query: str = "", dry_run: bool = False) -> None:
    """Sync Google Calendar interviews into the operations tracker."""
    try:
        service = GuestWebService(db_path)
        result = service.sync_google_calendar_interviews(days_ahead=days_ahead, query=query, dry_run=dry_run)

        if dry_run:
            print(f"🗓️ Google Calendar sync preview: {result['count']} interview event(s) found")
        else:
            print(f"🔄 Google Calendar sync complete: {result['count']} interview event(s) synced")

        for interview in result["interviews"]:
            action = interview.get("sync_action", "previewed")
            print(f" - {interview['guest_name']} | {interview['scheduled_for_display']} | {action}")

    except (OSError, ValueError) as e:
        print(f"❌ Error syncing Google Calendar: {e}")
        sys.exit(1)


def run_integrity_audit(db_path: Path) -> None:
    """Print a machine-readable, read-only integrity report."""
    report = build_integrity_report(db_path)
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["status"] != "ok":
        raise SystemExit(2)


def run_backup_verification(db_path: Path) -> None:
    """Exercise SQLite backup and restore without replacing the source file."""
    result = verify_backup_restore(db_path)
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["status"] != "ok":
        raise SystemExit(2)


def run_scale_report(db_path: Path) -> None:
    print(json.dumps(build_sqlite_scale_report(db_path), indent=2, sort_keys=True))


def run_backup_pruning(backups_dir: Path, keep: int) -> None:
    result = prune_pre_deploy_backups(backups_dir, keep=keep)
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["status"] == "partial":
        raise SystemExit(2)


def run_database_maintenance(
    db_path: Path,
    *,
    apply: bool = False,
    retention_days: int = 7,
    stale_hours: int = 24,
    vacuum: bool = False,
    wal: bool = False,
) -> None:
    result = {
        "apply": bool(apply),
        "rss_sync_audit": compact_rss_metadata_sync_audit(db_path, apply=apply),
        "automation_runs": prune_automation_runs(
            db_path, retention_days=retention_days, stale_hours=stale_hours, apply=apply
        ),
    }
    if apply and vacuum:
        result["vacuum"] = vacuum_database(db_path)
    if apply and wal:
        result["wal"] = enable_wal_mode(db_path)
    print(json.dumps(result, indent=2, sort_keys=True))
    if any(
        isinstance(value, dict) and value.get("status") == "failed"
        for value in result.values()
    ):
        raise SystemExit(2)


def run_podcast_release_readiness(db_path: Path) -> None:
    report = PodcastReachReleaseReadiness(db_path).report()
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["status"] != "ready":
        raise SystemExit(2)


def main() -> None:
    """Main CLI entry point."""
    parser = create_parser()
    args = parser.parse_args()

    if not args.command:
        # Default to running the app
        run_streamlit_app()
        return

    if args.command == "app":
        run_streamlit_app(args.host, args.port)
    elif args.command == "web":
        run_web_interface(args.host, args.port, args.db, open_browser=not args.no_browser)
    elif args.command == "import":
        import_data(args.file, args.db)
    elif args.command == "stats":
        show_stats(args.db)
    elif args.command == "clean":
        clean_database(args.db)
    elif args.command == "reminders":
        send_weekly_reminders(args.db, args.dry_run)
    elif args.command == "calendar-sync":
        sync_google_calendar(args.db, args.days_ahead, args.query, args.dry_run)
    elif args.command == "integrity":
        run_integrity_audit(args.db)
    elif args.command == "verify-backup":
        run_backup_verification(args.db)
    elif args.command == "scale-report":
        run_scale_report(args.db)
    elif args.command == "prune-backups":
        run_backup_pruning(args.dir, args.keep)
    elif args.command == "maintenance":
        run_database_maintenance(
            args.db,
            apply=args.apply,
            retention_days=args.retention_days,
            stale_hours=args.stale_hours,
            vacuum=args.vacuum,
            wal=args.wal,
        )
    elif args.command == "podcast-release-readiness":
        run_podcast_release_readiness(args.db)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
