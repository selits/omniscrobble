"""Versioned SQLite persistence for incident-aware failure alert deduplication."""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.clocks import Clock, resolve_clock
from app.services.failure_alerts import FailureAlertContext, FailureAlertMode, build_incident_key

logger = logging.getLogger("notification_incidents")
NOTIFICATION_INCIDENTS_SCHEMA_VERSION = 1
_STALE_IN_FLIGHT_SECONDS = 60.0
_FAILED_CHANNEL_BACKOFF_SECONDS = 300.0
_MAX_CONSECUTIVE_CHANNEL_FAILURES = 3
_MAX_MEMORY_INCIDENTS = 500
_MAX_DB_INCIDENTS = 500


@dataclass(frozen=True)
class ReservationResult:
    incident_key: str
    token: str
    allowed_channels: frozenset[str]
    is_reminder: bool
    suppressed: bool
    suppressed_count_before: int = 0


class NotificationIncidentStore:
    """Thread-safe, restart-safe incident deduplication store with bounded memory fallback."""

    def __init__(self, db_path: Path | None = None, *, clock: Clock | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else None
        self._clock = resolve_clock(clock)
        self._lock = threading.RLock()
        self._future_schema_version: int | None = None
        self._degraded = False
        self._observed_schema_version: int | None = None
        self._memory_incidents: dict[str, dict[str, Any]] = {}
        self._memory_deliveries: dict[tuple[str, str], dict[str, Any]] = {}
        if self.db_path is not None:
            try:
                self._initialize()
            except Exception:
                self._degraded = True
                logger.warning("Notification incident store unavailable; falling back to in-memory throttling.")

    @property
    def available(self) -> bool:
        return self.db_path is not None and not self._degraded and self._future_schema_version is None

    def _connect(self) -> sqlite3.Connection:
        assert self.db_path is not None
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _secure_files(self) -> None:
        if self.db_path is None:
            return
        for path in (self.db_path, Path(f"{self.db_path}-wal"), Path(f"{self.db_path}-shm")):
            try:
                if path.exists():
                    os.chmod(path, 0o600)
            except FileNotFoundError:
                continue
            except OSError:
                logger.warning("Could not apply owner-only permissions on notification incident store.")

    def _initialize(self) -> None:
        assert self.db_path is not None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            self._observed_schema_version = version
            if version > NOTIFICATION_INCIDENTS_SCHEMA_VERSION:
                self._future_schema_version = version
                logger.warning(
                    "Notification incident store uses newer schema version %s; using read-only memory fallback.",
                    version,
                )
                return
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    incident_key TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    tracker TEXT NOT NULL,
                    account_scope TEXT NOT NULL,
                    operation_kind TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    status TEXT NOT NULL,
                    first_seen_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    last_notified_at REAL,
                    resolved_at REAL,
                    suppressed_count INTEGER NOT NULL DEFAULT 0,
                    delivery_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS channel_deliveries (
                    incident_key TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    in_flight_token TEXT,
                    in_flight_since REAL,
                    last_delivered_at REAL,
                    last_attempt_at REAL,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (incident_key, channel)
                )
                """
            )
            conn.execute(f"PRAGMA user_version = {NOTIFICATION_INCIDENTS_SCHEMA_VERSION}")
            conn.execute("COMMIT")
            self._observed_schema_version = NOTIFICATION_INCIDENTS_SCHEMA_VERSION
        self._secure_files()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    @staticmethod
    def _channel_eligible(
        row: dict[str, Any] | None,
        *,
        first_seen_at: float,
        mode: FailureAlertMode,
        cooldown_seconds: float,
        reminder_seconds: float | None,
        now: float,
    ) -> tuple[bool, bool, bool]:
        """Return (eligible, is_reminder, in_flight)."""
        if row is None:
            return True, False, False
        in_flight_token = row.get("in_flight_token")
        in_flight_since = row.get("in_flight_since")
        if (
            in_flight_token
            and in_flight_since is not None
            and (now - float(in_flight_since)) < _STALE_IN_FLIGHT_SECONDS
        ):
            return False, False, True

        last_delivered_at = row.get("last_delivered_at")
        if last_delivered_at is not None:
            delivered_ts = float(last_delivered_at)
            if mode == "first_incident":
                if delivered_ts >= first_seen_at:
                    if (
                        reminder_seconds is not None
                        and reminder_seconds > 0
                        and (now - delivered_ts) >= reminder_seconds
                    ):
                        return True, True, False
                    return False, False, False
                return True, False, False
            if (now - delivered_ts) < cooldown_seconds:
                return False, False, False
            return True, False, False

        failures = int(row.get("consecutive_failures") or 0)
        last_attempt = row.get("last_attempt_at")
        if (
            failures >= _MAX_CONSECUTIVE_CHANNEL_FAILURES
            and last_attempt is not None
            and (now - float(last_attempt)) < _FAILED_CHANNEL_BACKOFF_SECONDS
        ):
            return False, False, False
        return True, False, False

    def begin_delivery(
        self,
        ctx: FailureAlertContext,
        channels: frozenset[str],
        mode: FailureAlertMode,
        *,
        cooldown_seconds: float = 1800.0,
        reminder_seconds: float | None = None,
        now: float | None = None,
    ) -> ReservationResult:
        ts = float(self._clock() if now is None else now)
        incident_key = build_incident_key(ctx)
        if mode == "off" or not channels:
            return ReservationResult(incident_key, "", frozenset(), False, True, 0)

        with self._lock:
            if self.available:
                try:
                    result = self._begin_delivery_db(
                        ctx,
                        incident_key,
                        channels,
                        mode,
                        cooldown_seconds=cooldown_seconds,
                        reminder_seconds=reminder_seconds,
                        now=ts,
                    )
                    self._secure_files()
                    return result
                except Exception:
                    self._degraded = True
                    logger.warning("Notification incident DB write failed; using bounded memory throttling.")

            return self._begin_delivery_memory(
                ctx,
                incident_key,
                channels,
                mode,
                cooldown_seconds=cooldown_seconds,
                reminder_seconds=reminder_seconds,
                now=ts,
            )

    def _begin_delivery_db(
        self,
        ctx: FailureAlertContext,
        incident_key: str,
        channels: frozenset[str],
        mode: FailureAlertMode,
        *,
        cooldown_seconds: float,
        reminder_seconds: float | None,
        now: float,
    ) -> ReservationResult:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM incidents WHERE incident_key = ?", (incident_key,)).fetchone()
            if row is None or row["status"] == "resolved":
                first_seen_at = now
                suppressed_before = 0
                conn.execute(
                    """
                    INSERT INTO incidents (
                        incident_key, category, tracker, account_scope, operation_kind, reason_code,
                        status, first_seen_at, last_seen_at, last_notified_at, resolved_at,
                        suppressed_count, delivery_count
                    ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, NULL, NULL, 0, 0)
                    ON CONFLICT(incident_key) DO UPDATE SET
                        category=excluded.category,
                        tracker=excluded.tracker,
                        account_scope=excluded.account_scope,
                        operation_kind=excluded.operation_kind,
                        reason_code=excluded.reason_code,
                        status='open',
                        first_seen_at=excluded.first_seen_at,
                        last_seen_at=excluded.last_seen_at,
                        last_notified_at=NULL,
                        resolved_at=NULL,
                        suppressed_count=0,
                        delivery_count=0
                    """,
                    (
                        incident_key,
                        ctx.category,
                        ctx.tracker,
                        ctx.account_scope,
                        ctx.operation_kind,
                        ctx.reason_code,
                        first_seen_at,
                        now,
                    ),
                )
                conn.execute("DELETE FROM channel_deliveries WHERE incident_key = ?", (incident_key,))
            else:
                first_seen_at = float(row["first_seen_at"])
                suppressed_before = int(row["suppressed_count"] or 0)
                conn.execute(
                    "UPDATE incidents SET last_seen_at = ?, reason_code = ? WHERE incident_key = ?",
                    (max(float(row["last_seen_at"]), now), ctx.reason_code, incident_key),
                )

            deliveries = {
                d["channel"]: dict(d)
                for d in conn.execute(
                    "SELECT * FROM channel_deliveries WHERE incident_key = ?", (incident_key,)
                ).fetchall()
            }
            allowed: list[str] = []
            any_reminder = False
            any_suppressed = False
            for channel in sorted(channels):
                eligible, is_rem, in_flight = self._channel_eligible(
                    deliveries.get(channel),
                    first_seen_at=first_seen_at,
                    mode=mode,
                    cooldown_seconds=cooldown_seconds,
                    reminder_seconds=reminder_seconds,
                    now=now,
                )
                if eligible:
                    allowed.append(channel)
                    any_reminder = any_reminder or is_rem
                elif not in_flight:
                    any_suppressed = True

            if not allowed:
                if any_suppressed:
                    conn.execute(
                        "UPDATE incidents SET suppressed_count = suppressed_count + 1 WHERE incident_key = ?",
                        (incident_key,),
                    )
                return ReservationResult(incident_key, "", frozenset(), False, True, suppressed_before)

            token = secrets.token_hex(8)
            for channel in allowed:
                conn.execute(
                    """
                    INSERT INTO channel_deliveries (
                        incident_key, channel, in_flight_token, in_flight_since,
                        last_delivered_at, last_attempt_at, consecutive_failures
                    ) VALUES (?, ?, ?, ?, NULL, ?, 0)
                    ON CONFLICT(incident_key, channel) DO UPDATE SET
                        in_flight_token=excluded.in_flight_token,
                        in_flight_since=excluded.in_flight_since,
                        last_attempt_at=excluded.last_attempt_at
                    """,
                    (incident_key, channel, token, now, now),
                )
            return ReservationResult(
                incident_key,
                token,
                frozenset(allowed),
                any_reminder,
                False,
                suppressed_before,
            )

    def _begin_delivery_memory(
        self,
        ctx: FailureAlertContext,
        incident_key: str,
        channels: frozenset[str],
        mode: FailureAlertMode,
        *,
        cooldown_seconds: float,
        reminder_seconds: float | None,
        now: float,
    ) -> ReservationResult:
        existing = self._memory_incidents.get(incident_key)
        if existing is None or existing["status"] == "resolved":
            if len(self._memory_incidents) >= _MAX_MEMORY_INCIDENTS:
                oldest_key = next(iter(self._memory_incidents))
                del self._memory_incidents[oldest_key]
                for key in [k for k in self._memory_deliveries if k[0] == oldest_key]:
                    del self._memory_deliveries[key]
            existing = {
                "incident_key": incident_key,
                "category": ctx.category,
                "tracker": ctx.tracker,
                "account_scope": ctx.account_scope,
                "operation_kind": ctx.operation_kind,
                "reason_code": ctx.reason_code,
                "status": "open",
                "first_seen_at": now,
                "last_seen_at": now,
                "last_notified_at": None,
                "resolved_at": None,
                "suppressed_count": 0,
                "delivery_count": 0,
            }
            self._memory_incidents[incident_key] = existing
            for key in [k for k in self._memory_deliveries if k[0] == incident_key]:
                del self._memory_deliveries[key]
        else:
            existing["last_seen_at"] = max(float(existing["last_seen_at"]), now)
            existing["reason_code"] = ctx.reason_code

        first_seen_at = float(existing["first_seen_at"])
        suppressed_before = int(existing["suppressed_count"])
        allowed: list[str] = []
        any_reminder = False
        any_suppressed = False
        for channel in sorted(channels):
            eligible, is_rem, in_flight = self._channel_eligible(
                self._memory_deliveries.get((incident_key, channel)),
                first_seen_at=first_seen_at,
                mode=mode,
                cooldown_seconds=cooldown_seconds,
                reminder_seconds=reminder_seconds,
                now=now,
            )
            if eligible:
                allowed.append(channel)
                any_reminder = any_reminder or is_rem
            elif not in_flight:
                any_suppressed = True

        if not allowed:
            if any_suppressed:
                existing["suppressed_count"] += 1
            return ReservationResult(incident_key, "", frozenset(), False, True, suppressed_before)

        token = secrets.token_hex(8)
        for channel in allowed:
            row = self._memory_deliveries.setdefault(
                (incident_key, channel),
                {
                    "incident_key": incident_key,
                    "channel": channel,
                    "in_flight_token": None,
                    "in_flight_since": None,
                    "last_delivered_at": None,
                    "last_attempt_at": None,
                    "consecutive_failures": 0,
                },
            )
            row["in_flight_token"] = token
            row["in_flight_since"] = now
            row["last_attempt_at"] = now
        return ReservationResult(incident_key, token, frozenset(allowed), any_reminder, False, suppressed_before)

    def finish_delivery(
        self,
        incident_key: str,
        token: str,
        channel_results: dict[str, bool],
        *,
        now: float | None = None,
    ) -> None:
        if not token:
            return
        ts = float(self._clock() if now is None else now)
        with self._lock:
            if self.available:
                try:
                    with self._tx() as conn:
                        any_success = False
                        for channel, ok in channel_results.items():
                            if ok:
                                cur = conn.execute(
                                    """
                                    UPDATE channel_deliveries
                                    SET in_flight_token = NULL,
                                        in_flight_since = NULL,
                                        last_delivered_at = ?,
                                        consecutive_failures = 0
                                    WHERE incident_key = ? AND channel = ? AND in_flight_token = ?
                                    """,
                                    (ts, incident_key, channel, token),
                                )
                                if cur.rowcount > 0:
                                    any_success = True
                            else:
                                conn.execute(
                                    """
                                    UPDATE channel_deliveries
                                    SET in_flight_token = NULL,
                                        in_flight_since = NULL,
                                        consecutive_failures = consecutive_failures + 1
                                    WHERE incident_key = ? AND channel = ? AND in_flight_token = ?
                                    """,
                                    (incident_key, channel, token),
                                )
                        conn.execute(
                            """
                            UPDATE channel_deliveries
                            SET in_flight_token = NULL, in_flight_since = NULL
                            WHERE incident_key = ? AND in_flight_token = ?
                            """,
                            (incident_key, token),
                        )
                        if any_success:
                            conn.execute(
                                """
                                UPDATE incidents
                                SET last_notified_at = ?, delivery_count = delivery_count + 1
                                WHERE incident_key = ?
                                """,
                                (ts, incident_key),
                            )
                    return
                except Exception:
                    self._degraded = True
                    logger.warning("Notification incident DB finish failed; updating memory fallback.")

            any_success = False
            for channel, ok in channel_results.items():
                row = self._memory_deliveries.get((incident_key, channel))
                if row and row.get("in_flight_token") == token:
                    row["in_flight_token"] = None
                    row["in_flight_since"] = None
                    if ok:
                        row["last_delivered_at"] = ts
                        row["consecutive_failures"] = 0
                        any_success = True
                    else:
                        row["consecutive_failures"] = int(row.get("consecutive_failures") or 0) + 1
            for (k_inc, _ch), row in self._memory_deliveries.items():
                if k_inc == incident_key and row.get("in_flight_token") == token:
                    row["in_flight_token"] = None
                    row["in_flight_since"] = None
            if any_success and incident_key in self._memory_incidents:
                inc = self._memory_incidents[incident_key]
                inc["last_notified_at"] = ts
                inc["delivery_count"] = int(inc.get("delivery_count") or 0) + 1

    def record_recovery(
        self,
        tracker: str,
        account_scope: str,
        operation_kind: str,
        *,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        ts = float(self._clock() if now is None else now)
        norm_tracker = str(tracker or "").strip().lower()
        norm_scope = str(account_scope or "primary").strip()
        norm_op = str(operation_kind or "").strip().lower()
        resolved: list[dict[str, Any]] = []
        with self._lock:
            if self.available:
                try:
                    with self._tx() as conn:
                        rows = conn.execute(
                            """
                            SELECT incident_key, category, tracker, account_scope, operation_kind,
                                   reason_code, suppressed_count, delivery_count
                            FROM incidents
                            WHERE status = 'open'
                              AND tracker = ?
                              AND account_scope = ?
                              AND operation_kind = ?
                            """,
                            (norm_tracker, norm_scope, norm_op),
                        ).fetchall()
                        for row in rows:
                            resolved.append(dict(row))
                            conn.execute(
                                "UPDATE incidents SET status = 'resolved', resolved_at = ? WHERE incident_key = ?",
                                (ts, row["incident_key"]),
                            )
                            conn.execute(
                                "DELETE FROM channel_deliveries WHERE incident_key = ?",
                                (row["incident_key"],),
                            )
                    return resolved
                except Exception:
                    self._degraded = True
                    logger.warning("Notification incident DB recovery update failed; using memory fallback.")

            for inc_key, inc in list(self._memory_incidents.items()):
                if (
                    inc.get("status") == "open"
                    and inc.get("tracker") == norm_tracker
                    and inc.get("account_scope") == norm_scope
                    and inc.get("operation_kind") == norm_op
                ):
                    inc["status"] = "resolved"
                    inc["resolved_at"] = ts
                    for key in [k for k in self._memory_deliveries if k[0] == inc_key]:
                        del self._memory_deliveries[key]
                    resolved.append(dict(inc))
            return resolved

    def reset_incident(self, incident_key: str, *, now: float | None = None) -> bool:
        ts = float(self._clock() if now is None else now)
        with self._lock:
            if self.available:
                try:
                    with self._tx() as conn:
                        cur = conn.execute(
                            "UPDATE incidents SET status = 'resolved', resolved_at = ? WHERE incident_key = ?",
                            (ts, incident_key),
                        )
                        conn.execute("DELETE FROM channel_deliveries WHERE incident_key = ?", (incident_key,))
                        return cur.rowcount > 0
                except Exception:
                    self._degraded = True
                    logger.warning("Notification incident DB reset failed.")
            inc = self._memory_incidents.get(incident_key)
            if inc is not None:
                inc["status"] = "resolved"
                inc["resolved_at"] = ts
                for key in [k for k in self._memory_deliveries if k[0] == incident_key]:
                    del self._memory_deliveries[key]
                return True
            return False

    @staticmethod
    def _format_row(row: dict[str, Any]) -> dict[str, Any]:
        def iso(value: Any) -> str | None:
            if value is None:
                return None
            return datetime.fromtimestamp(float(value), timezone.utc).isoformat()

        return {
            "incident_key": str(row["incident_key"]),
            "category": str(row["category"]),
            "tracker": str(row["tracker"]),
            "account_scope": str(row["account_scope"]),
            "operation_kind": str(row["operation_kind"]),
            "reason_code": str(row["reason_code"]),
            "status": str(row["status"]),
            "first_seen_at": iso(row["first_seen_at"]),
            "last_seen_at": iso(row["last_seen_at"]),
            "last_notified_at": iso(row["last_notified_at"]),
            "resolved_at": iso(row["resolved_at"]),
            "suppressed_count": int(row["suppressed_count"] or 0),
            "delivery_count": int(row["delivery_count"] or 0),
        }

    def list_incidents(self, *, limit: int = 50, include_resolved: bool = True) -> list[dict[str, Any]]:
        safe_limit = max(1, min(200, int(limit)))
        with self._lock:
            if self.available:
                try:
                    with closing(self._connect()) as conn:
                        where = "" if include_resolved else "WHERE status = 'open'"
                        rows = conn.execute(
                            f"""
                            SELECT * FROM incidents
                            {where}
                            ORDER BY (status = 'open') DESC, last_seen_at DESC
                            LIMIT ?
                            """,
                            (safe_limit,),
                        ).fetchall()
                        return [self._format_row(dict(row)) for row in rows]
                except Exception:
                    self._degraded = True
            rows = [row for row in self._memory_incidents.values() if include_resolved or row.get("status") == "open"]
            rows.sort(key=lambda r: (r.get("status") == "open", float(r.get("last_seen_at") or 0.0)), reverse=True)
            return [self._format_row(row) for row in rows[:safe_limit]]

    def summary(self, *, limit: int = 25) -> dict[str, Any]:
        safe_limit = max(1, min(200, int(limit)))
        with self._lock:
            rows = self.list_incidents(limit=safe_limit, include_resolved=True)
            open_count = sum(1 for row in rows if row["status"] == "open")
            total_suppressed = sum(row["suppressed_count"] for row in rows)
            last_notified_at = next(
                (row["last_notified_at"] for row in rows if row["last_notified_at"] is not None),
                None,
            )
            if self.available:
                try:
                    with closing(self._connect()) as conn:
                        agg = conn.execute(
                            """
                            SELECT
                                COALESCE(SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END), 0) AS open_count,
                                COALESCE(SUM(suppressed_count), 0) AS total_suppressed,
                                MAX(last_notified_at) AS last_notified_at
                            FROM incidents
                            """
                        ).fetchone()
                        if agg is not None:
                            open_count = int(agg["open_count"] or 0)
                            total_suppressed = int(agg["total_suppressed"] or 0)
                            last_ts = agg["last_notified_at"]
                            last_notified_at = (
                                datetime.fromtimestamp(float(last_ts), timezone.utc).isoformat()
                                if last_ts is not None
                                else None
                            )
                except Exception:
                    self._degraded = True
            else:
                mem_rows = list(self._memory_incidents.values())
                open_count = sum(1 for row in mem_rows if row.get("status") == "open")
                total_suppressed = sum(int(row.get("suppressed_count") or 0) for row in mem_rows)
                notified_ts = [float(row["last_notified_at"]) for row in mem_rows if row.get("last_notified_at")]
                last_notified_at = (
                    datetime.fromtimestamp(max(notified_ts), timezone.utc).isoformat() if notified_ts else None
                )
        return {
            "open_count": open_count,
            "total_suppressed": total_suppressed,
            "last_notified_at": last_notified_at,
            "incidents": rows,
            "store_status": (
                "available" if self.available else ("memory_fallback" if self.db_path is None else "degraded")
            ),
        }

    def prune(self, *, now: float | None = None, max_age_seconds: float = 30 * 86400) -> int:
        ts = float(self._clock() if now is None else now)
        cutoff = ts - max_age_seconds
        with self._lock:
            if self.available:
                try:
                    with self._tx() as conn:
                        cur = conn.execute(
                            "DELETE FROM incidents WHERE status = 'resolved' AND last_seen_at < ?",
                            (cutoff,),
                        )
                        conn.execute(
                            """
                            DELETE FROM incidents
                            WHERE incident_key NOT IN (
                                SELECT incident_key FROM incidents
                                ORDER BY (status = 'open') DESC, last_seen_at DESC
                                LIMIT ?
                            )
                            """,
                            (_MAX_DB_INCIDENTS,),
                        )
                        conn.execute(
                            "DELETE FROM channel_deliveries "
                            "WHERE incident_key NOT IN (SELECT incident_key FROM incidents)"
                        )
                        return cur.rowcount
                except Exception:
                    self._degraded = True
            removed = 0
            for inc_key, inc in list(self._memory_incidents.items()):
                if inc.get("status") == "resolved" and float(inc.get("last_seen_at") or 0.0) < cutoff:
                    del self._memory_incidents[inc_key]
                    for key in [k for k in self._memory_deliveries if k[0] == inc_key]:
                        del self._memory_deliveries[key]
                    removed += 1
            return removed

    def schema_status(self) -> dict[str, Any]:
        if self.db_path is None:
            return {
                "observed_version": None,
                "current_version": NOTIFICATION_INCIDENTS_SCHEMA_VERSION,
                "status": "in_memory",
            }
        if self._future_schema_version is not None:
            return {
                "observed_version": self._future_schema_version,
                "current_version": NOTIFICATION_INCIDENTS_SCHEMA_VERSION,
                "status": "unsupported",
            }
        if self._degraded:
            return {
                "observed_version": self._observed_schema_version,
                "current_version": NOTIFICATION_INCIDENTS_SCHEMA_VERSION,
                "status": "unavailable",
            }
        return {
            "observed_version": self._observed_schema_version or NOTIFICATION_INCIDENTS_SCHEMA_VERSION,
            "current_version": NOTIFICATION_INCIDENTS_SCHEMA_VERSION,
            "status": "supported",
        }
