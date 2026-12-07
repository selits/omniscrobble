"""Versioned, private SQLite persistence for Incognito decisions."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

logger = logging.getLogger("incognito_store")
INCOGNITO_SCHEMA_VERSION = 1
NONEMPTY_PAUSE_SQL = """(pause.expires_at IS NULL OR pause.expires_at > pause.started_at)
                       AND (pause.resumed_at IS NULL OR pause.resumed_at > pause.started_at)"""
_INVALID_SNAPSHOT = "Incognito protection backup failed validation."
_PAUSE_COLUMNS = ("pause_id", "scope", "owner_id", "started_at", "expires_at", "resumed_at", "updated_at")
_DECISION_COLUMNS = (
    "decision_id",
    "identity_key",
    "owner_id",
    "source_service",
    "server_instance_id",
    "upstream_account_id",
    "playback_session_id",
    "player_id",
    "native_item_id",
    "upstream_event_id",
    "identity_confidence",
    "media_type",
    "canonical_ids",
    "season_number",
    "episode_number",
    "started_at",
    "ended_at",
    "decision",
    "reason_code",
    "source_event_ids",
    "created_at",
    "updated_at",
)


def confirmed_session_key(service: str, server: str, account: str, session: str) -> str:
    return hashlib.sha256("\x1f".join(("session", service, server, account, session)).encode()).hexdigest()


class IncognitoStoreError(RuntimeError):
    """The protection store cannot safely read or persist Incognito state."""


class IncognitoStore:
    """Own a versioned SQLite store and serialize every state mutation."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._initialization_marker = self.db_path.with_name(f".{self.db_path.name}.initialized")
        self._lock = threading.RLock()
        self._future_schema_version: int | None = None
        self._initialization_error: Exception | None = None
        try:
            self._initialize()
        except Exception as error:
            # Keep the app available for unrelated work; callers fail closed for
            # protected viewing writes when this store cannot be trusted.
            self._initialization_error = error
            logger.error("Incognito protection store is unavailable; viewing writes will be held.")

    @property
    def available(self) -> bool:
        return self._initialization_error is None and self._future_schema_version is None

    def _secure_files(self) -> None:
        for path in (self.db_path, Path(f"{self.db_path}-wal"), Path(f"{self.db_path}-shm")):
            try:
                if path.exists():
                    os.chmod(path, 0o600)
            except FileNotFoundError:
                # SQLite can remove a WAL/SHM file between the existence check
                # and chmod while another connection checkpoints or closes.
                continue
            except OSError:
                raise IncognitoStoreError("Incognito protection store permissions could not be secured.")

    def _ensure_private_file(self, *, allow_create: bool) -> None:
        if self.db_path.is_symlink():
            raise IncognitoStoreError("Incognito protection store cannot be a symbolic link.")
        if not self.db_path.exists():
            if not allow_create:
                raise IncognitoStoreError("An initialized Incognito protection store is missing.")
            try:
                descriptor = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            except FileExistsError:
                if self.db_path.is_symlink():
                    raise IncognitoStoreError("Incognito protection store cannot be a symbolic link.") from None
            else:
                os.close(descriptor)
        self._secure_files()

    def _record_initialization(self) -> None:
        try:
            descriptor = os.open(self._initialization_marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if self._initialization_marker.is_symlink() or not self._initialization_marker.is_file():
                raise IncognitoStoreError("Incognito initialization marker is invalid.") from None
        else:
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        if os.name != "nt":
            directory = os.open(self.db_path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def _open_existing(self, *, read_only: bool) -> sqlite3.Connection:
        if self._initialization_error is not None:
            raise IncognitoStoreError("Incognito protection state is unavailable.") from self._initialization_error
        if self._future_schema_version is not None:
            raise IncognitoStoreError("Incognito protection state uses a newer schema.")
        if self.db_path.is_symlink():
            raise IncognitoStoreError("Incognito protection store cannot be a symbolic link.")
        mode = "ro" if read_only else "rw"
        connection = sqlite3.connect(f"{self.db_path.absolute().as_uri()}?mode={mode}", uri=True, timeout=5.0)
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version != INCOGNITO_SCHEMA_VERSION:
                raise IncognitoStoreError("Incognito protection state uses an unsupported schema.")
        except BaseException:
            connection.close()
            raise
        connection.row_factory = sqlite3.Row
        return connection

    def _connect(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._open_existing(read_only=False)
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA busy_timeout=5000")
            self._secure_files()
            return connection
        except (sqlite3.Error, IncognitoStoreError) as error:
            if connection is not None:
                connection.close()
            raise IncognitoStoreError("Incognito protection state is unavailable.") from error

    def _initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self._initialization_marker.is_symlink():
            raise IncognitoStoreError("Incognito initialization marker is invalid.")
        initialized = self._initialization_marker.exists()
        self._ensure_private_file(allow_create=not initialized)
        uri = self.db_path.absolute().as_uri()
        with closing(sqlite3.connect(f"{uri}?mode=ro", uri=True)) as probe:
            version = int(probe.execute("PRAGMA user_version").fetchone()[0])
        if version > INCOGNITO_SCHEMA_VERSION:
            self._future_schema_version = version
            logger.error("Incognito protection schema %s is newer; writes are disabled.", version)
            return
        if version == 0 and not initialized:
            self._create_schema()
        # A versioned database with missing metadata is not a fresh store.
        with self.read_transaction() as connection:
            coverage = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
            if coverage is None or coverage["value"] not in {"complete", "incomplete"}:
                raise IncognitoStoreError("Incognito protection coverage is unavailable.")
            connection.execute("SELECT 1 FROM pauses LIMIT 1").fetchone()
            connection.execute("SELECT 1 FROM session_decisions LIMIT 1").fetchone()
        self._secure_files()
        self._record_initialization()

    def _create_schema(self) -> None:
        uri = self.db_path.absolute().as_uri()
        with closing(sqlite3.connect(f"{uri}?mode=rw", uri=True, timeout=10.0)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.executescript(
                f"""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS pauses (
                    pause_id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL CHECK (scope IN ('global', 'personal')),
                    owner_id TEXT,
                    started_at REAL NOT NULL,
                    expires_at REAL,
                    resumed_at REAL,
                    updated_at REAL NOT NULL,
                    CHECK ((scope = 'global' AND owner_id IS NULL) OR
                           (scope = 'personal' AND owner_id IS NOT NULL)),
                    CHECK (expires_at IS NULL OR expires_at > started_at),
                    CHECK (resumed_at IS NULL OR resumed_at >= started_at)
                );
                CREATE INDEX IF NOT EXISTS idx_incognito_pauses_owner_time
                    ON pauses(scope, owner_id, started_at, expires_at, resumed_at);
                CREATE TABLE IF NOT EXISTS session_decisions (
                    decision_id TEXT PRIMARY KEY,
                    identity_key TEXT UNIQUE,
                    owner_id TEXT,
                    source_service TEXT NOT NULL,
                    server_instance_id TEXT,
                    upstream_account_id TEXT,
                    playback_session_id TEXT,
                    player_id TEXT,
                    native_item_id TEXT,
                    upstream_event_id TEXT,
                    identity_confidence TEXT NOT NULL CHECK
                        (identity_confidence IN ('confirmed', 'possible', 'unknown')),
                    media_type TEXT,
                    canonical_ids TEXT NOT NULL DEFAULT '{{}}',
                    season_number INTEGER,
                    episode_number INTEGER,
                    started_at REAL,
                    ended_at REAL,
                    decision TEXT NOT NULL CHECK
                        (decision IN ('allowed', 'private', 'ambiguous')),
                    reason_code TEXT NOT NULL,
                    source_event_ids TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    CHECK (started_at IS NULL OR ended_at IS NULL OR ended_at >= started_at)
                );
                CREATE INDEX IF NOT EXISTS idx_incognito_decisions_owner
                    ON session_decisions(owner_id, source_service, server_instance_id);
                CREATE INDEX IF NOT EXISTS idx_incognito_decisions_media
                    ON session_decisions(media_type, season_number, episode_number);
                CREATE TABLE IF NOT EXISTS store_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                INSERT OR IGNORE INTO store_meta(key, value) VALUES ('protection_coverage', 'complete');
                PRAGMA user_version = {INCOGNITO_SCHEMA_VERSION};
                COMMIT;
                """
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield an immediate transaction and release its connection and lock."""
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                try:
                    self._secure_files()
                finally:
                    connection.close()

    @contextmanager
    def read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Open a consistent read of committed state without creating a database."""
        with closing(self._open_existing(read_only=True)) as connection:
            connection.execute("BEGIN")
            yield connection

    def backup_snapshot(self) -> bytes:
        """Copy committed state, including WAL pages, for the application backup."""
        with self._lock, TemporaryDirectory() as directory:
            snapshot = Path(directory) / "incognito.db"
            try:
                with closing(self._open_existing(read_only=True)) as source:
                    with closing(sqlite3.connect(snapshot)) as target:
                        source.backup(target)
                return snapshot.read_bytes()
            except (OSError, sqlite3.Error, IncognitoStoreError) as error:
                raise IncognitoStoreError("Incognito protection state could not be backed up.") from error

    @property
    def coverage_complete(self) -> bool:
        """Whether restored history is known to include all protection decisions."""
        if not self.available:
            return False
        try:
            with self.read_transaction() as connection:
                row = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
                return bool(row and row["value"] == "complete")
        except (IncognitoStoreError, OSError, sqlite3.Error):
            return False

    def mark_restore_incomplete(self) -> None:
        """Fail closed after restoring an archive without Incognito provenance."""
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO store_meta(key, value) VALUES ('protection_coverage', 'incomplete')
                   ON CONFLICT(key) DO UPDATE SET value='incomplete'"""
            )

    @staticmethod
    def _validate_snapshot_rows(pauses: list[sqlite3.Row], decisions: list[sqlite3.Row]) -> None:
        def timestamp(value: object) -> bool:
            return isinstance(value, (float, int)) and math.isfinite(value) and value >= 0

        def identifier(value: object) -> bool:
            return isinstance(value, str) and bool(value.strip())

        for row in pauses:
            start, expires, resumed = row["started_at"], row["expires_at"], row["resumed_at"]
            if (
                not identifier(row["pause_id"])
                or row["scope"] not in {"global", "personal"}
                or (row["owner_id"] is not None if row["scope"] == "global" else not identifier(row["owner_id"]))
                or not timestamp(start)
                or not timestamp(row["updated_at"])
                or (expires is not None and (not timestamp(expires) or expires <= start))
                or (resumed is not None and (not timestamp(resumed) or resumed < start))
            ):
                raise ValueError(_INVALID_SNAPSHOT)

        for row in decisions:
            start, end = row["started_at"], row["ended_at"]
            confidence = row["identity_confidence"]
            try:
                catalog_ids = json.loads(row["canonical_ids"])
                event_ids = json.loads(row["source_event_ids"])
            except (TypeError, ValueError) as exc:
                raise ValueError(_INVALID_SNAPSHOT) from exc
            if (
                not all(identifier(row[name]) for name in ("decision_id", "source_service", "reason_code"))
                or confidence not in {"confirmed", "possible", "unknown"}
                or row["decision"] not in {"allowed", "private", "ambiguous"}
                or row["media_type"] not in {None, "movie", "episode", "series"}
                or any(
                    row[name] is not None and not identifier(row[name])
                    for name in (
                        "identity_key",
                        "owner_id",
                        "server_instance_id",
                        "upstream_account_id",
                        "playback_session_id",
                        "player_id",
                        "native_item_id",
                        "upstream_event_id",
                    )
                )
                or (
                    confidence == "confirmed"
                    and not all(
                        identifier(row[name])
                        for name in (
                            "identity_key",
                            "server_instance_id",
                            "upstream_account_id",
                            "playback_session_id",
                        )
                    )
                )
                or not all(timestamp(row[name]) for name in ("created_at", "updated_at"))
                or (start is not None and not timestamp(start))
                or (end is not None and (not timestamp(end) or (start is not None and end < start)))
                or any(
                    row[name] is not None and (type(row[name]) is not int or row[name] < 0)
                    for name in ("season_number", "episode_number")
                )
                or not isinstance(catalog_ids, dict)
                or not all(identifier(provider) and identifier(value) for provider, value in catalog_ids.items())
                or not isinstance(event_ids, list)
                or not all(identifier(event_id) for event_id in event_ids)
            ):
                raise ValueError(_INVALID_SNAPSHOT)

        for rows, column in ((pauses, "pause_id"), (decisions, "decision_id"), (decisions, "identity_key")):
            keys = [row[column] for row in rows if row[column] is not None]
            if len(keys) != len(set(keys)):
                raise ValueError(_INVALID_SNAPSHOT)

    @staticmethod
    def read_snapshot(content: bytes) -> tuple[str, list[sqlite3.Row], list[sqlite3.Row]]:
        """Read a versioned backup without touching the live protection store."""
        with TemporaryDirectory() as directory:
            snapshot = Path(directory) / "incognito.db"
            try:
                snapshot.write_bytes(content)
                with closing(sqlite3.connect(snapshot.resolve().as_uri() + "?mode=ro", uri=True)) as source:
                    source.row_factory = sqlite3.Row
                    integrity = source.execute("PRAGMA quick_check").fetchone()[0]
                    version = int(source.execute("PRAGMA user_version").fetchone()[0])
                    tables = {
                        row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    }
                    if (
                        integrity != "ok"
                        or version != INCOGNITO_SCHEMA_VERSION
                        or not {
                            "pauses",
                            "session_decisions",
                            "store_meta",
                        }.issubset(tables)
                    ):
                        raise ValueError(_INVALID_SNAPSHOT)
                    coverage_row = source.execute(
                        "SELECT value FROM store_meta WHERE key='protection_coverage'"
                    ).fetchone()
                    if coverage_row is None or coverage_row["value"] not in {"complete", "incomplete"}:
                        raise ValueError(_INVALID_SNAPSHOT)
                    source_coverage = coverage_row["value"]
                    pause_rows = source.execute(f"SELECT {', '.join(_PAUSE_COLUMNS)} FROM pauses").fetchall()
                    decision_rows = source.execute(
                        f"SELECT {', '.join(_DECISION_COLUMNS)} FROM session_decisions"
                    ).fetchall()
                    IncognitoStore._validate_snapshot_rows(pause_rows, decision_rows)
            except (sqlite3.Error, OSError) as error:
                raise ValueError(_INVALID_SNAPSHOT) from error
        return source_coverage, pause_rows, decision_rows

    @staticmethod
    def lookup_decision(
        connection: sqlite3.Connection, key: str, native_item: str | None
    ) -> tuple[str, sqlite3.Row | None]:
        row = connection.execute("SELECT * FROM session_decisions WHERE identity_key=?", (key,)).fetchone()
        if row and row["identity_confidence"] == "confirmed" and native_item and row["native_item_id"]:
            if native_item != row["native_item_id"]:
                # Existing activity keeps its original key when the provider
                # reports a conflicting item under the same playback ID.
                key = hashlib.sha256(f"item\x1f{key}\x1f{native_item}".encode()).hexdigest()
                row = connection.execute("SELECT * FROM session_decisions WHERE identity_key=?", (key,)).fetchone()
        return key, row

    def restore_snapshot(self, content: bytes) -> dict[str, str]:
        """Union protections and return changed keys for restored activity."""
        source_coverage, pause_rows, decision_rows = self.read_snapshot(content)
        restored_keys: dict[str, str] = {}
        with self.transaction() as connection:
            target_coverage = connection.execute(
                "SELECT value FROM store_meta WHERE key='protection_coverage'"
            ).fetchone()
            if source_coverage != "complete" or target_coverage is None or target_coverage["value"] != "complete":
                connection.execute(
                    """INSERT INTO store_meta(key, value) VALUES ('protection_coverage', 'incomplete')
                       ON CONFLICT(key) DO UPDATE SET value='incomplete'"""
                )
            for row in pause_rows:
                existing = connection.execute("SELECT * FROM pauses WHERE pause_id=?", (row["pause_id"],)).fetchone()
                if existing is None:
                    connection.execute(
                        f"INSERT INTO pauses ({', '.join(_PAUSE_COLUMNS)}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        tuple(row[name] for name in _PAUSE_COLUMNS),
                    )
                elif any(existing[name] != row[name] for name in ("scope", "owner_id", "started_at", "expires_at")):
                    raise ValueError(_INVALID_SNAPSHOT)
                elif (
                    existing["resumed_at"] is not None
                    and row["resumed_at"] is not None
                    and float(row["resumed_at"]) > float(existing["resumed_at"])
                ):
                    connection.execute(
                        "UPDATE pauses SET resumed_at=?, updated_at=? WHERE pause_id=?",
                        (
                            row["resumed_at"],
                            max(float(existing["updated_at"]), float(row["updated_at"])),
                            row["pause_id"],
                        ),
                    )
            names = ", ".join(_DECISION_COLUMNS)
            placeholders = ", ".join("?" for _ in _DECISION_COLUMNS)
            for row in decision_rows:
                original_key = row["identity_key"]
                key = original_key
                existing = None
                if key:
                    session = row["playback_session_id"]
                    native_item = row["native_item_id"]
                    if row["identity_confidence"] == "confirmed" and session and native_item:
                        key = confirmed_session_key(
                            row["source_service"], row["server_instance_id"], row["upstream_account_id"], session
                        )
                    key, existing = self.lookup_decision(connection, key, native_item)
                    if original_key != key:
                        restored_keys[original_key] = key
                decision_id = row["decision_id"]
                if existing is None:
                    existing, decision_id = self._resolve_restored_decision_id(connection, row, key)
                if existing is None:
                    values = {name: row[name] for name in _DECISION_COLUMNS}
                    values.update(identity_key=key, decision_id=decision_id)
                    connection.execute(
                        f"INSERT INTO session_decisions ({names}) VALUES ({placeholders})",
                        tuple(values[name] for name in _DECISION_COLUMNS),
                    )
                    continue
                priority = {"allowed": 0, "ambiguous": 1, "private": 2}
                decision = max((existing["decision"], row["decision"]), key=priority.__getitem__)
                reason = existing["reason_code"] if decision == existing["decision"] else row["reason_code"]
                old_events = json.loads(existing["source_event_ids"])
                new_events = json.loads(row["source_event_ids"])
                event_ids = list(dict.fromkeys([*old_events, *new_events]))[:32]
                old_start, new_start = existing["started_at"], row["started_at"]
                old_end, new_end = existing["ended_at"], row["ended_at"]
                started_at = min(old_start, new_start) if old_start is not None and new_start is not None else None
                ended_at = max(old_end, new_end) if old_end is not None and new_end is not None else None
                connection.execute(
                    """UPDATE session_decisions SET decision=?, reason_code=?, source_event_ids=?,
                       started_at=?, ended_at=?, updated_at=? WHERE decision_id=?""",
                    (
                        decision,
                        reason,
                        json.dumps(event_ids, separators=(",", ":")),
                        started_at,
                        ended_at,
                        max(float(existing["updated_at"]), float(row["updated_at"])),
                        existing["decision_id"],
                    ),
                )
            # An imported pause can protect a session that was only observed
            # in the live store. Apply the merged intervals before allowing
            # any reader to use either store's earlier decision.
            connection.execute(
                f"""WITH bounds AS (
                       SELECT decision_id, COALESCE(started_at,
                           CASE WHEN reason_code='observed_live_start' THEN created_at END) AS earliest_start
                       FROM session_decisions WHERE decision='allowed'
                   )
                   UPDATE session_decisions AS session
                   SET decision='ambiguous', reason_code='restored_pause_overlap'
                   WHERE session.decision='allowed' AND EXISTS (
                       SELECT 1 FROM pauses AS pause, bounds
                       WHERE bounds.decision_id=session.decision_id
                         AND {NONEMPTY_PAUSE_SQL}
                         AND (pause.scope='global' OR session.owner_id IS NULL OR pause.owner_id=session.owner_id)
                         AND (session.ended_at IS NULL OR pause.started_at < session.ended_at)
                         AND (bounds.earliest_start IS NULL OR (
                             (pause.expires_at IS NULL OR bounds.earliest_start < pause.expires_at)
                             AND (pause.resumed_at IS NULL OR bounds.earliest_start < pause.resumed_at)
                         ))
                   )"""
            )
        return restored_keys

    @staticmethod
    def _resolve_restored_decision_id(
        connection: sqlite3.Connection, row: sqlite3.Row, key: str | None
    ) -> tuple[sqlite3.Row | None, str]:
        fields = (
            "created_at",
            "source_service",
            "server_instance_id",
            "upstream_account_id",
            "playback_session_id",
            "native_item_id",
            "upstream_event_id",
            "media_type",
            "canonical_ids",
            "season_number",
            "episode_number",
        )
        decision_id = row["decision_id"]
        existing = connection.execute("SELECT * FROM session_decisions WHERE decision_id=?", (decision_id,)).fetchone()
        if existing is None or (
            key == existing["identity_key"] and all(existing[name] == row[name] for name in fields)
        ):
            return existing, decision_id

        # A restore can rekey a row for a different native item. Give a true
        # ID collision a deterministic replacement so repeating the restore
        # does not create duplicate exclusions.
        material = json.dumps([decision_id, key, *(row[name] for name in fields)], separators=(",", ":"))
        decision_id = hashlib.sha256(material.encode()).hexdigest()[:24]
        existing = connection.execute("SELECT * FROM session_decisions WHERE decision_id=?", (decision_id,)).fetchone()
        if existing is not None and (
            key != existing["identity_key"] or any(existing[name] != row[name] for name in fields)
        ):
            raise ValueError(_INVALID_SNAPSHOT)
        return existing, decision_id

    def rows(self, table: str) -> list[dict[str, Any]]:
        if table not in {"pauses", "session_decisions"}:
            raise ValueError("Unknown Incognito store table.")
        with self.read_transaction() as connection:
            return [dict(row) for row in connection.execute(f"SELECT * FROM {table}").fetchall()]
