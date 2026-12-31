"""Versioned SQLite WAL store for durable, indexed activity event history."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from app.services.retained_activity import visible_activity_rows

logger = logging.getLogger("omniscrobble.event_store")

EVENTS_SCHEMA_VERSION = 1


class EventStore:
    """Thread-safe SQLite activity store preserving newest-first event order."""

    def __init__(self, db_path: Path, *, legacy_json_path: Path | None = None) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._future_schema_version: int | None = None
        self._observed_schema_version: int = 0
        self._initialize()
        if legacy_json_path is not None and self._future_schema_version is None:
            self.migrate_from_json_if_needed(Path(legacy_json_path))

    @property
    def future_schema_version(self) -> int | None:
        return self._future_schema_version

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL")
        self._secure_files()
        return conn

    def _secure_files(self) -> None:
        for path in (self.db_path, Path(f"{self.db_path}-wal"), Path(f"{self.db_path}-shm")):
            try:
                if path.exists():
                    os.chmod(path, 0o600)
            except FileNotFoundError:
                continue
            except OSError:
                logger.warning("Could not apply owner-only permissions on event store.")

    def _initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, closing(self._connect()) as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            self._observed_schema_version = version
            if version > EVENTS_SCHEMA_VERSION:
                self._future_schema_version = version
                logger.warning(
                    "Events database uses newer schema version %s; refusing writes with this version.",
                    version,
                )
                return
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS events (
                        sort_order INTEGER NOT NULL,
                        event_id TEXT,
                        timestamp TEXT NOT NULL DEFAULT '',
                        user_key TEXT NOT NULL DEFAULT '',
                        media_type TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT '',
                        source_type TEXT NOT NULL DEFAULT '',
                        payload_json TEXT NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_events_sort_order ON events(sort_order)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_events_event_id ON events(event_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_events_user_key ON events(user_key)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_events_status ON events(status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_events_source_type ON events(source_type)")
                conn.execute(f"PRAGMA user_version = {EVENTS_SCHEMA_VERSION}")
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            self._secure_files()

    def _require_writable(self) -> None:
        if self._future_schema_version is not None:
            raise RuntimeError(
                f"Events database uses newer schema version {self._future_schema_version}; refusing to modify it."
            )

    @staticmethod
    def _row_values(sort_order: int, event: dict[str, Any]) -> tuple[Any, ...]:
        event_id = str(event.get("event_id")).strip() if event.get("event_id") is not None else None
        timestamp = str(event.get("timestamp") or event.get("time") or "")
        user_key = str(event.get("user") or "").strip().lower()
        media_type = str(event.get("type") or "").strip().lower()
        status = str(event.get("delivery_status") or event.get("result_status") or "").strip().lower()
        source_type = str(event.get("source_type") or "").strip().lower()
        payload_json = json.dumps(event, ensure_ascii=False)
        return (sort_order, event_id, timestamp, user_key, media_type, status, source_type, payload_json)

    def has_events(self) -> bool:
        try:
            with self._lock, closing(self._connect()) as conn:
                row = conn.execute("SELECT 1 FROM events LIMIT 1").fetchone()
                return row is not None
        except sqlite3.OperationalError:
            if self._future_schema_version is not None:
                return False
            raise

    def count(self) -> int:
        try:
            with self._lock, closing(self._connect()) as conn:
                return int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        except sqlite3.OperationalError:
            if self._future_schema_version is not None:
                return 0
            raise

    def migrate_from_json_if_needed(self, legacy_json_path: Path) -> int:
        """One-time migration from legacy events.json when the SQLite table is empty."""
        if not legacy_json_path.is_file():
            return 0
        with self._lock:
            self._require_writable()
            if self.has_events():
                return 0
            try:
                raw = json.loads(legacy_json_path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Could not migrate legacy events JSON (%s).", type(exc).__name__)
                return 0
            if not isinstance(raw, list):
                logger.warning("Legacy events JSON is not a list; skipping migration.")
                return 0
            dicts = visible_activity_rows(raw)
            if not dicts:
                return 0
            self.replace_all(dicts)
            return len(dicts)

    def load_events(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Load persisted events in newest-first order."""
        try:
            with self._lock, closing(self._connect()) as conn:
                if limit is not None:
                    safe_limit = max(0, int(limit))
                    rows = conn.execute(
                        "SELECT payload_json FROM events ORDER BY sort_order ASC LIMIT ?",
                        (safe_limit,),
                    ).fetchall()
                else:
                    rows = conn.execute("SELECT payload_json FROM events ORDER BY sort_order ASC").fetchall()
        except sqlite3.OperationalError:
            if self._future_schema_version is not None:
                return []
            raise
        events: list[dict[str, Any]] = []
        for row in rows:
            try:
                parsed = json.loads(row[0])
            except Exception:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
        return events

    def query_events(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        source_type: str | None = None,
        user: str | None = None,
        status: str | None = None,
        media_type: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Query events using indexed columns and return (rows, total_matching)."""
        clauses: list[str] = []
        params: list[Any] = []
        if source_type:
            clauses.append("source_type = ?")
            params.append(source_type.strip().lower())
        if user:
            clauses.append("user_key = ?")
            params.append(user.strip().lower())
        if status:
            clauses.append("status = ?")
            params.append(status.strip().lower())
        if media_type:
            clauses.append("media_type = ?")
            params.append(media_type.strip().lower())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_offset = max(0, int(offset))

        try:
            with self._lock, closing(self._connect()) as conn:
                total = int(conn.execute(f"SELECT COUNT(*) FROM events {where_sql}", params).fetchone()[0])
                if limit is not None:
                    safe_limit = max(0, int(limit))
                    rows = conn.execute(
                        f"SELECT payload_json FROM events {where_sql} ORDER BY sort_order ASC LIMIT ? OFFSET ?",
                        [*params, safe_limit, safe_offset],
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT payload_json FROM events {where_sql} ORDER BY sort_order ASC LIMIT -1 OFFSET ?",
                        [*params, safe_offset],
                    ).fetchall()
        except sqlite3.OperationalError:
            if self._future_schema_version is not None:
                return [], 0
            raise
        events: list[dict[str, Any]] = []
        for row in rows:
            try:
                parsed = json.loads(row[0])
            except Exception:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
        return events, total

    def replace_all(self, events: Sequence[dict[str, Any]]) -> None:
        """Atomically replace stored events preserving sequence order."""
        with self._lock:
            self._require_writable()
            rows = [self._row_values(idx, ev) for idx, ev in enumerate(events) if isinstance(ev, dict)]
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute("DELETE FROM events")
                    if rows:
                        conn.executemany(
                            """
                            INSERT INTO events (
                                sort_order, event_id, timestamp, user_key, media_type, status, source_type, payload_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            rows,
                        )
                    conn.execute("COMMIT")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
                self._secure_files()

    def clear(self) -> None:
        """Atomically remove all stored events."""
        self.replace_all(())

    def export_json_bytes(self) -> bytes:
        """Serialize stored events as UTF-8 JSON bytes for portable backups."""
        return json.dumps(self.load_events(), indent=2, ensure_ascii=False).encode("utf-8")

    def restore_from_json_bytes(self, payload: bytes) -> int:
        """Restore stored events from a JSON array payload."""
        parsed = json.loads(payload.decode("utf-8"))
        if not isinstance(parsed, list):
            raise ValueError("Events payload must be a JSON array.")
        dicts = [item for item in parsed if isinstance(item, dict)]
        self.replace_all(dicts)
        return len(dicts)
