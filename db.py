"""SQLite database layer for The Lost & Found Detective platform."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Generator, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_DATA_DIR = "/tmp/data" if os.environ.get("VERCEL") else os.path.join(BASE_DIR, "data")
DATA_DIR = os.environ.get("DATA_DIR") or _DEFAULT_DATA_DIR
UPLOAD_DIR = os.environ.get("UPLOAD_DIR") or os.path.join(DATA_DIR, "uploads")
DB_PATH = os.environ.get("DB_PATH") or os.path.join(DATA_DIR, "lost_and_found.db")


def ensure_dirs(db_path: str = DB_PATH) -> None:
    """Ensure data and upload directories exist."""
    db_dir = os.path.dirname(os.path.abspath(db_path))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    os.makedirs(UPLOAD_DIR, exist_ok=True)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@contextmanager
def get_conn(db_path: str = DB_PATH) -> Generator[sqlite3.Connection, None, None]:
    """Yield a SQLite connection with row factory and foreign keys enabled."""
    ensure_dirs(db_path)
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str = DB_PATH) -> None:
    """Initialize all database tables if they do not exist."""
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_type TEXT NOT NULL CHECK(report_type IN ('lost', 'found')),
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                brand TEXT DEFAULT '',
                color TEXT DEFAULT '',
                distinguishing_marks TEXT DEFAULT '',
                private_clues TEXT DEFAULT '',
                location_zone TEXT NOT NULL,
                location_detail TEXT DEFAULT '',
                event_time TEXT NOT NULL,
                reporter_name TEXT NOT NULL,
                reporter_contact TEXT NOT NULL,
                image_path TEXT DEFAULT '',
                vision_features TEXT DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'OPEN'
                    CHECK(status IN ('OPEN', 'MATCH_FOUND', 'VERIFYING', 'VERIFIED', 'RECOVERED')),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lost_item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                found_item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                total_score REAL NOT NULL,
                visual_score REAL NOT NULL,
                text_score REAL NOT NULL,
                spatial_score REAL NOT NULL,
                temporal_score REAL NOT NULL,
                explanation TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK(status IN ('PENDING', 'ADMIN_REVIEW', 'VERIFYING', 'VERIFIED', 'REJECTED', 'RECOVERED')),
                created_at TEXT NOT NULL,
                UNIQUE(lost_item_id, found_item_id)
            );

            CREATE TABLE IF NOT EXISTS verifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
                questions_json TEXT NOT NULL,
                answers_json TEXT DEFAULT '[]',
                score REAL DEFAULT 0.0,
                attempts INTEGER NOT NULL DEFAULT 0,
                verdict TEXT NOT NULL DEFAULT 'AWAITING_USER'
                    CHECK(verdict IN ('AWAITING_USER', 'VERIFIED', 'NEEDS_REVIEW', 'REJECTED')),
                reasoning TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS recoveries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id INTEGER NOT NULL UNIQUE REFERENCES matches(id) ON DELETE CASCADE,
                pickup_code TEXT NOT NULL,
                desk_location TEXT NOT NULL,
                handoff_instructions TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'READY_FOR_PICKUP'
                    CHECK(status IN ('READY_FOR_PICKUP', 'COMPLETED')),
                created_at TEXT NOT NULL,
                completed_at TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient_contact TEXT NOT NULL,
                recipient_role TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'INFO',
                related_match_id INTEGER,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agent_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workflow_id TEXT NOT NULL,
                agent_name TEXT NOT NULL,
                action TEXT NOT NULL,
                details TEXT NOT NULL,
                confidence REAL DEFAULT 1.0,
                created_at TEXT NOT NULL
            );
            """
        )


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    """Convert a sqlite3.Row to a plain dictionary, parsing JSON fields if present."""
    if row is None:
        return None
    d = dict(row)
    for json_col in ("vision_features", "questions_json", "answers_json"):
        if json_col in d and isinstance(d[json_col], str):
            try:
                d[json_col] = json.loads(d[json_col])
            except json.JSONDecodeError:
                pass
    return d


def rows_to_list(rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
    """Convert a list of sqlite3.Row objects to a list of dictionaries."""
    return [row_to_dict(r) for r in rows if r is not None]
