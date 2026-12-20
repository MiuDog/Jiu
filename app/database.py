from __future__ import annotations

import hmac
import os
import re
import secrets
import sqlite3
import string
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.schemas import EventData

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "events.db"
ALPHABET = string.ascii_lowercase + string.digits
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def get_db_path() -> Path:
    env_path = os.getenv("DB_PATH")
    path = Path(env_path) if env_path else DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS shared_events (
                short_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                reminder_minutes INTEGER NOT NULL DEFAULT 60,
                created_at TEXT NOT NULL
            )
            """
        )
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(shared_events)")}
        if "edit_key" not in columns:
            conn.execute("ALTER TABLE shared_events ADD COLUMN edit_key TEXT NOT NULL DEFAULT ''")
        if "updated_at" not in columns:
            conn.execute("ALTER TABLE shared_events ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        if "view_count" not in columns:
            conn.execute("ALTER TABLE shared_events ADD COLUMN view_count INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS feeds (
                token TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS feed_events (
                token TEXT NOT NULL REFERENCES feeds(token) ON DELETE CASCADE,
                short_id TEXT NOT NULL REFERENCES shared_events(short_id) ON DELETE CASCADE,
                added_at TEXT NOT NULL,
                PRIMARY KEY (token, short_id)
            )
            """
        )
        conn.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _generate_short_id(length: int = 6) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def _row_to_event(row: sqlite3.Row) -> EventData:
    return EventData(
        title=row["title"],
        start_time=row["start_time"],
        end_time=row["end_time"],
        location=row["location"],
        url=row["url"],
        notes=row["notes"],
        reminder_minutes=row["reminder_minutes"],
    )


def save_shared_event(event: EventData) -> str:
    short_id, _ = save_shared_event_with_key(event)
    return short_id


def save_shared_event_with_key(event: EventData) -> tuple[str, str]:
    init_db()
    created_at = _now()
    edit_key = secrets.token_urlsafe(16)
    with _connect() as conn:
        for _ in range(10):
            short_id = _generate_short_id()
            try:
                conn.execute(
                    """
                    INSERT INTO shared_events (
                        short_id, title, start_time, end_time,
                        location, url, notes, reminder_minutes, created_at, edit_key, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        short_id,
                        event.title.strip(),
                        event.start_time.strip(),
                        event.end_time.strip(),
                        event.location.strip(),
                        event.url.strip(),
                        event.notes.strip(),
                        event.reminder_minutes,
                        created_at,
                        edit_key,
                        created_at,
                    ),
                )
                conn.commit()
                return short_id, edit_key
            except sqlite3.IntegrityError:
                continue
    raise RuntimeError("無法產生唯一的分享短網址代碼，請稍後再試。")


def update_shared_event(short_id: str, edit_key: str, event: EventData) -> bool:
    """Update an event in place so everyone who opened / subscribed sees the change."""
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT edit_key FROM shared_events WHERE short_id = ?", (short_id,)).fetchone()
        if not row or not row["edit_key"] or not hmac.compare_digest(row["edit_key"], edit_key or ""):
            return False
        conn.execute(
            """
            UPDATE shared_events
            SET title = ?, start_time = ?, end_time = ?, location = ?, url = ?, notes = ?,
                reminder_minutes = ?, updated_at = ?
            WHERE short_id = ?
            """,
            (
                event.title.strip(),
                event.start_time.strip(),
                event.end_time.strip(),
                event.location.strip(),
                event.url.strip(),
                event.notes.strip(),
                event.reminder_minutes,
                _now(),
                short_id,
            ),
        )
        conn.commit()
    return True


def get_shared_event(short_id: str, count_view: bool = False) -> Optional[EventData]:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT title, start_time, end_time, location, url, notes, reminder_minutes
            FROM shared_events
            WHERE short_id = ?
            """,
            (short_id.strip(),),
        ).fetchone()
        if row and count_view:
            conn.execute("UPDATE shared_events SET view_count = view_count + 1 WHERE short_id = ?", (short_id,))
            conn.commit()
    return _row_to_event(row) if row else None


def get_view_count(short_id: str) -> int:
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT view_count FROM shared_events WHERE short_id = ?", (short_id,)).fetchone()
    return int(row["view_count"]) if row else 0


# ---------- personal subscription feeds ----------

def is_valid_token(token: str) -> bool:
    return bool(token and TOKEN_PATTERN.match(token))


def create_feed() -> str:
    init_db()
    token = secrets.token_urlsafe(18)
    with _connect() as conn:
        conn.execute("INSERT INTO feeds (token, created_at) VALUES (?, ?)", (token, _now()))
        conn.commit()
    return token


def feed_exists(token: str) -> bool:
    if not is_valid_token(token):
        return False
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT 1 FROM feeds WHERE token = ?", (token,)).fetchone()
    return row is not None


def add_event_to_feed(token: str, short_id: str) -> bool:
    if not feed_exists(token):
        return False
    with _connect() as conn:
        exists = conn.execute("SELECT 1 FROM shared_events WHERE short_id = ?", (short_id,)).fetchone()
        if not exists:
            return False
        conn.execute(
            "INSERT OR IGNORE INTO feed_events (token, short_id, added_at) VALUES (?, ?, ?)",
            (token, short_id, _now()),
        )
        conn.commit()
    return True


def remove_event_from_feed(token: str, short_id: str) -> bool:
    if not feed_exists(token):
        return False
    with _connect() as conn:
        cur = conn.execute("DELETE FROM feed_events WHERE token = ? AND short_id = ?", (token, short_id))
        conn.commit()
    return cur.rowcount > 0


def list_feed_events(token: str) -> list[tuple[str, EventData]]:
    if not feed_exists(token):
        return []
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT e.short_id, e.title, e.start_time, e.end_time, e.location, e.url, e.notes, e.reminder_minutes
            FROM feed_events f
            JOIN shared_events e ON e.short_id = f.short_id
            WHERE f.token = ?
            ORDER BY e.start_time ASC
            """,
            (token,),
        ).fetchall()
    return [(row["short_id"], _row_to_event(row)) for row in rows]
