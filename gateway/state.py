import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from .config import settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind, id DESC);
CREATE TABLE IF NOT EXISTS lessons (
  id TEXT PRIMARY KEY, at TEXT NOT NULL, text TEXT NOT NULL);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, db_path: str) -> None:
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._lock = threading.Lock()
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
            self._conn.commit()

    def log_event(self, kind: str, payload: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events(kind,at,payload) VALUES(?,?,?)",
                (kind, _now(), json.dumps(payload)),
            )
            self._conn.commit()

    def recent_events(self, kind: str, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT at,payload FROM events WHERE kind=? ORDER BY id DESC LIMIT ?",
                (kind, limit),
            ).fetchall()
        return [{"at": at, "payload": json.loads(p)} for at, p in rows]

    def add_lesson(self, text: str) -> dict:
        lesson = {"id": uuid.uuid4().hex[:8], "at": _now(), "text": text}
        with self._lock:
            self._conn.execute(
                "INSERT INTO lessons(id,at,text) VALUES(?,?,?)",
                (lesson["id"], lesson["at"], lesson["text"]),
            )
            self._conn.commit()
        return lesson

    def lessons(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id,at,text FROM lessons ORDER BY at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{"id": i, "at": at, "text": t} for i, at, t in rows]

    def close(self) -> None:
        self._conn.close()


_store: Store | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store(settings.db_path)
    return _store
