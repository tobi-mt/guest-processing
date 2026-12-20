"""Shared SQLite connection policy for every application component."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_BUSY_TIMEOUT_MS = 30_000


def connect_database(path: str | Path, **kwargs: Any) -> sqlite3.Connection:
    """Open SQLite with referential integrity and generous bounded lock waiting.

    Background workers and web requests share one SQLite file. A 30 second busy
    timeout lets a short writer wait out another worker's transaction instead of
    failing with "database is locked"; callers may still override ``timeout``.
    """
    try:
        timeout = float(os.environ.get("MIRROR_TALK_SQLITE_TIMEOUT_SECONDS", "") or DEFAULT_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SECONDS
    try:
        busy_ms = int(float(os.environ.get("MIRROR_TALK_SQLITE_BUSY_TIMEOUT_MS", "") or DEFAULT_BUSY_TIMEOUT_MS))
    except (TypeError, ValueError):
        busy_ms = DEFAULT_BUSY_TIMEOUT_MS
    kwargs.setdefault("timeout", max(1.0, timeout))
    conn = sqlite3.connect(str(path), **kwargs)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {max(1000, int(busy_ms))}")
    return conn
