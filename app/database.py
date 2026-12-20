"""Storage layer.

Uses PostgreSQL when DATABASE_URL is set (production on Render + Neon, data survives
restarts), otherwise a local SQLite file (development and tests).
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
import sqlite3
import string
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from app.schemas import EventData

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "events.db"
ALPHABET = string.ascii_lowercase + string.digits
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")

_initialized: set[str] = set()


# ---------- connection handling ----------

def _database_url() -> str:
    return (os.getenv("DATABASE_URL") or "").strip()


def get_db_path() -> Path:
    env_path = os.getenv("DB_PATH")
    path = Path(env_path) if env_path else DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def backend_name() -> str:
    return "postgres" if _database_url() else "sqlite"


class _Conn:
    """Tiny wrapper so the queries below are written once with `?` placeholders."""

    def __init__(self, raw, is_pg: bool):
        self.raw = raw
        self.is_pg = is_pg

    def execute(self, sql: str, params: tuple = ()):
        if self.is_pg:
            sql = sql.replace("?", "%s")
        cur = self.raw.cursor()
        cur.execute(sql, params)
        return cur


@contextmanager
def _db() -> Iterator[_Conn]:
    url = _database_url()
    if url:
        import psycopg
        from psycopg.rows import dict_row

        raw = psycopg.connect(url, row_factory=dict_row, connect_timeout=15)
        conn = _Conn(raw, True)
        key = "pg:" + url
    else:
        raw = sqlite3.connect(get_db_path())
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys = ON")
        conn = _Conn(raw, False)
        key = "sqlite:" + str(get_db_path())
    try:
        if key not in _initialized:
            _create_schema(conn)
            raw.commit()
            _initialized.add(key)
        yield conn
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.close()


def _is_unique_violation(exc: Exception) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    return type(exc).__name__ == "UniqueViolation"


def _create_schema(conn: _Conn) -> None:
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
            created_at TEXT NOT NULL,
            edit_key TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            view_count INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    if not conn.is_pg:
        # Older local databases were created before these columns existed.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(shared_events)").fetchall()}
        for name, ddl in (
            ("edit_key", "TEXT NOT NULL DEFAULT ''"),
            ("updated_at", "TEXT NOT NULL DEFAULT ''"),
            ("view_count", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE shared_events ADD COLUMN {name} {ddl}")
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


def init_db() -> None:
    with _db():
        pass


# ---------- helpers ----------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _generate_short_id(length: int = 6) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def _row_to_event(row) -> EventData:
    return EventData(
        title=row["title"],
        start_time=row["start_time"],
        end_time=row["end_time"],
        location=row["location"],
        url=row["url"],
        notes=row["notes"],
        reminder_minutes=row["reminder_minutes"],
    )


# ---------- shared events ----------

def save_shared_event(event: EventData) -> str:
    short_id, _ = save_shared_event_with_key(event)
    return short_id


def save_shared_event_with_key(event: EventData) -> tuple[str, str]:
    created_at = _now()
    edit_key = secrets.token_urlsafe(16)
    values = (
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
    )
    for _ in range(10):
        short_id = _generate_short_id()
        try:
            with _db() as conn:
                conn.execute(
                    """
                    INSERT INTO shared_events (
                        short_id, title, start_time, end_time,
                        location, url, notes, reminder_minutes, created_at, edit_key, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (short_id, *values),
                )
            return short_id, edit_key
        except Exception as exc:  # noqa: BLE001
            if _is_unique_violation(exc):
                continue
            raise
    raise RuntimeError("無法產生唯一的分享短網址代碼，請稍後再試。")


def update_shared_event(short_id: str, edit_key: str, event: EventData) -> bool:
    """Update an event in place so everyone who opened / subscribed sees the change."""
    with _db() as conn:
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
    return True


def get_shared_event(short_id: str, count_view: bool = False) -> Optional[EventData]:
    with _db() as conn:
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
    return _row_to_event(row) if row else None


def get_view_count(short_id: str) -> int:
    with _db() as conn:
        row = conn.execute("SELECT view_count FROM shared_events WHERE short_id = ?", (short_id,)).fetchone()
    return int(row["view_count"]) if row else 0


# ---------- personal subscription feeds ----------

def is_valid_token(token: str) -> bool:
    return bool(token and TOKEN_PATTERN.match(token))


def create_feed() -> str:
    token = secrets.token_urlsafe(18)
    with _db() as conn:
        conn.execute("INSERT INTO feeds (token, created_at) VALUES (?, ?)", (token, _now()))
    return token


def feed_exists(token: str) -> bool:
    if not is_valid_token(token):
        return False
    with _db() as conn:
        row = conn.execute("SELECT 1 AS ok FROM feeds WHERE token = ?", (token,)).fetchone()
    return row is not None


def add_event_to_feed(token: str, short_id: str) -> bool:
    if not is_valid_token(token):
        return False
    with _db() as conn:
        if not conn.execute("SELECT 1 AS ok FROM feeds WHERE token = ?", (token,)).fetchone():
            return False
        if not conn.execute("SELECT 1 AS ok FROM shared_events WHERE short_id = ?", (short_id,)).fetchone():
            return False
        conn.execute(
            "INSERT INTO feed_events (token, short_id, added_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            (token, short_id, _now()),
        )
    return True


def remove_event_from_feed(token: str, short_id: str) -> bool:
    if not is_valid_token(token):
        return False
    with _db() as conn:
        cur = conn.execute("DELETE FROM feed_events WHERE token = ? AND short_id = ?", (token, short_id))
        return cur.rowcount > 0


def list_feed_events(token: str) -> list[tuple[str, EventData]]:
    if not is_valid_token(token):
        return []
    with _db() as conn:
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
