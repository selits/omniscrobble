import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Optional, cast
from uuid import uuid4

from app.clients.trakt_client import TraktClient
from app.clocks import Clock, resolve_clock
from app.config import Config
from app.operations import TimeValue
from app.plex_parser import ParsedMedia
from app.services.atomic_writer import atomic_write_text
from app.services.completion_policy import NATIVE_WATCH_THRESHOLD, CompletionPolicy
from app.services.eligibility import (
    EligibilityDecision,
    blocked_media_send,
    media_file_path,
    send_with_eligibility,
)
from app.services.log_manager import sanitize_credentials
from app.services.operation_conversion import ELIGIBILITY_MEDIA_KEY as ELIGIBILITY_MEDIA_KEY
from app.services.operation_conversion import LegacyQueueOperation, from_queue_record, source_facts_from_media
from app.services.result_normalizer import (
    RetryDisposition,
    delivery_outcome,
    is_definite_identity_rejection,
    normalize_result,
    trakt_history_confirmed,
    trakt_history_result,
    trakt_rating_result,
)
from app.services.user_manager import is_valid_named_profile

logger = logging.getLogger("queue_manager")
# Version 4 protects profile-scoped Simkl writes from v3 workers, which
# always resolve Simkl history against the primary account.
QUEUE_SCHEMA_VERSION = 4
QUEUE_CLAIM_LEASE_SECONDS = 300
_WAIT_LOG_INTERVAL_SECONDS = 300
SIMKL_QUEUE_EVENT_TYPES = ("simkl_sync_history", "simkl_scrobble_stop")
SECONDARY_TRACKER_EVENT_TYPES = (
    "anilist_update_progress",
    "anilist_update_rating",
    "mal_update_progress",
    "mal_update_rating",
    "tmdb_sync_rating",
    "tmdb_sync_watchlist",
)
_SECONDARY_TRACKER_MAP: dict[str, tuple[str, str]] = {
    "anilist_update_progress": ("anilist", "progress"),
    "anilist_update_rating": ("anilist", "ratings"),
    "mal_update_progress": ("mal", "progress"),
    "mal_update_rating": ("mal", "ratings"),
    "tmdb_sync_rating": ("tmdb", "ratings"),
    "tmdb_sync_watchlist": ("tmdb", "watchlist"),
}
DUPLICATE_SENSITIVE_EVENT_TYPES = {"sync_history", "scrobble_stop", *SIMKL_QUEUE_EVENT_TYPES}
_SOURCE_CONTEXT = "_source_context"


def _decode_queue_payload(value: str) -> tuple[Any, Any]:
    """Keep stored filter metadata separate from the original provider request."""
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        return {}, None
    metadata = payload.pop(ELIGIBILITY_MEDIA_KEY, None) if isinstance(payload, dict) else None
    return payload, metadata


def _is_live_completion(event_type: str, eligibility: Any) -> bool:
    return (
        event_type in DUPLICATE_SENSITIVE_EVENT_TYPES
        and isinstance(eligibility, dict)
        and eligibility.get("live_completion") is True
    )


def _derived_failed_status(event_type: str, raw_payload: str) -> str:
    """Derive UI/inspector subtype from raw SQLite ``status='failed'`` row."""
    _, eligibility = _decode_queue_payload(raw_payload)
    if isinstance(eligibility, dict) and eligibility.get("failure_class") == "identity_repair_required":
        return "repair_required"
    if str(event_type) in DUPLICATE_SENSITIVE_EVENT_TYPES:
        return "confirm_required"
    return "failed"


def _completion_identity_signature(payload: Any) -> tuple[Any, ...]:
    """Extract a canonical comparable identity tuple from a Trakt or Simkl payload."""
    if not isinstance(payload, dict):
        return ()
    item: dict[str, Any] | None = None
    kind = ""
    season: Any = None
    episode: Any = None
    extra_show_ids: dict[str, Any] = {}
    if isinstance(payload.get("movie"), dict):
        kind, item = "movie", payload["movie"]
    elif isinstance(payload.get("show"), dict):
        kind, item = "episode" if isinstance(payload.get("episode"), dict) else "show", payload["show"]
        if isinstance(payload.get("episode"), dict):
            ep = payload["episode"]
            season = ep.get("season")
            episode = ep.get("number")
            if isinstance(ep.get("ids"), dict):
                extra_show_ids = ep["ids"]
    elif isinstance(payload.get("episode"), dict):
        kind, item = "episode", payload["episode"]
        season = item.get("season")
        episode = item.get("number")
    elif isinstance(payload.get("media"), dict):
        media = payload["media"]
        kind = str(media.get("media_type") or "")
        item = media
        season = media.get("season")
        episode = media.get("episode")
        if isinstance(media.get("show_ids"), dict):
            extra_show_ids = media["show_ids"]
    else:
        for bucket, k in (("movies", "movie"), ("shows", "show"), ("episodes", "episode")):
            entries = payload.get(bucket)
            if isinstance(entries, list) and entries and isinstance(entries[0], dict):
                kind, item = k, entries[0]
                if k == "show":
                    seasons = item.get("seasons")
                    if isinstance(seasons, list) and seasons and isinstance(seasons[0], dict):
                        s0 = seasons[0]
                        season = s0.get("number")
                        eps = s0.get("episodes")
                        if isinstance(eps, list) and eps and isinstance(eps[0], dict):
                            episode = eps[0].get("number")
                            kind = "episode"
                break
    if item is None:
        return ()
    raw_ids = item.get("ids")
    id_map: dict[str, Any] = raw_ids if isinstance(raw_ids, dict) else {}
    norm_ids = tuple(sorted((str(k).lower(), str(v).lower()) for k, v in id_map.items() if v is not None and v != ""))
    norm_show_ids = tuple(
        sorted((str(k).lower(), str(v).lower()) for k, v in extra_show_ids.items() if v is not None and v != "")
    )
    title = str(item.get("show_title") if kind == "episode" else item.get("title") or "").strip().casefold()
    year = item.get("show_year") if kind == "episode" else item.get("year")
    if season is None:
        season = item.get("season")
    if episode is None:
        episode = item.get("episode")
    return (kind, title, year, norm_ids, norm_show_ids, season, episode)


def _extract_nested_watched_at(payload: dict[str, Any]) -> str | None:
    """Find an existing ``watched_at`` timestamp inside Trakt/Simkl history payloads."""
    if isinstance(payload.get("watched_at"), str) and payload["watched_at"].strip():
        return str(payload["watched_at"]).strip()
    for bucket in ("movies", "episodes", "shows"):
        entries = payload.get(bucket)
        if not isinstance(entries, list) or not entries or not isinstance(entries[0], dict):
            continue
        first = entries[0]
        if isinstance(first.get("watched_at"), str) and first["watched_at"].strip():
            return str(first["watched_at"]).strip()
        if bucket == "shows":
            seasons = first.get("seasons")
            if isinstance(seasons, list) and seasons and isinstance(seasons[0], dict):
                eps = seasons[0].get("episodes")
                if isinstance(eps, list) and eps and isinstance(eps[0], dict):
                    ep_wa = eps[0].get("watched_at")
                    if isinstance(ep_wa, str) and ep_wa.strip():
                        return ep_wa.strip()
    return None


def _shares_primary_tokens(client: Any, primary_client: Any) -> bool:
    client_file = getattr(client, "tokens_file", None)
    primary_file = getattr(primary_client, "tokens_file", None)
    if isinstance(client_file, Path) and isinstance(primary_file, Path):
        return client_file.resolve() == primary_file.resolve()
    return False


@dataclass(frozen=True)
class LiveCompletionRetry:
    event_type: str
    item_id: int
    state: str
    reason: str


@dataclass(frozen=True)
class PreparedSimklCompletion:
    item_id: int
    operation_id: str
    watched_at: str
    native_stop: bool


class QueueRestoreBusy(RuntimeError):
    """A delivery is using the queue that would be replaced."""


class QueueManager:
    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        clock: Clock | None = None,
        sanitize_error: Callable[[str], str] = sanitize_credentials,
        on_change: Callable[[], Any] | None = None,
    ):
        self._clock = resolve_clock(clock)
        self.sanitize_error = sanitize_error
        self.db_path = db_path or Config.QUEUE_DB_FILE
        self._future_schema_version: int | None = None
        self._active_deliveries = 0
        self._restore_in_progress = False
        self._last_wait_log: dict[tuple[str, str], float] = {}
        self.next_worker_check_at: float | None = None
        self._on_change = on_change
        self.init_db()

    def _notify_change(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def _log_delivery_waits(self, waits: dict[tuple[str, str], int]) -> None:
        if not waits:
            return
        now = self._clock()
        for (tracker, reason), count in waits.items():
            last_log = self._last_wait_log.get((tracker, reason))
            if last_log is not None and 0 <= now - last_log < _WAIT_LOG_INTERVAL_SECONDS:
                continue
            self._last_wait_log[tracker, reason] = now
            if reason == "unavailable":
                logger.info("Offline queue: %d item(s) waiting because %s is unavailable.", count, tracker)
            else:
                logger.warning(
                    "Offline queue: %d item(s) waiting for %s authentication or reauthorization.", count, tracker
                )

    def _get_connection(self) -> sqlite3.Connection:
        if self._future_schema_version is not None:
            raise RuntimeError("Offline queue uses a newer schema; access is disabled with this version.")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > QUEUE_SCHEMA_VERSION:
            self._future_schema_version = version
            conn.close()
            raise RuntimeError("Offline queue uses a newer schema; access is disabled with this version.")
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def backup_snapshot(self) -> bytes | None:
        """Copy committed SQLite state, including pages that are still in the WAL."""
        if not self.db_path.exists():
            return None
        uri = self.db_path.resolve().as_uri() + "?mode=ro"
        with TemporaryDirectory() as directory:
            snapshot = Path(directory) / "queue.db"
            with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(snapshot)) as target:
                source.backup(target)
            return snapshot.read_bytes()

    @contextmanager
    def _validated_snapshot(self, content: bytes) -> Iterator[str]:
        with TemporaryDirectory() as directory:
            snapshot = Path(directory) / "queue.db"
            snapshot.write_bytes(content)
            uri = snapshot.as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as source:
                source.execute("PRAGMA trusted_schema=OFF")
                if source.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError("The offline queue snapshot failed SQLite integrity validation.")
                version = int(source.execute("PRAGMA user_version").fetchone()[0])
                if version > QUEUE_SCHEMA_VERSION:
                    raise ValueError("The offline queue snapshot uses a newer schema.")
                columns = {row[1] for row in source.execute("PRAGMA table_info(queued_events)")}
                required = {"id", "event_type", "payload", "created_at", "retry_count", "last_error", "status"}
                if not required <= columns:
                    raise ValueError("The offline queue snapshot is missing required columns.")
                objects = set(
                    source.execute("SELECT type, name, tbl_name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'")
                )
                allowed = {
                    ("table", "queued_events", "queued_events"),
                    ("index", "idx_queued_events_status", "queued_events"),
                    ("index", "idx_queued_events_completed_at", "queued_events"),
                }
                if ("table", "queued_events", "queued_events") not in objects or objects - allowed:
                    raise ValueError("The offline queue snapshot contains unsupported schema objects.")
            restored = QueueManager(snapshot)
            if restored._future_schema_version is not None:
                raise ValueError("The offline queue snapshot uses a newer schema.")
            yield uri

    def validate_snapshot(self, content: bytes) -> None:
        """Validate a backup queue and its migration without touching the live queue."""
        with self._validated_snapshot(content):
            pass

    def restore_snapshot(self, content: bytes) -> None:
        """Replace the queue through SQLite so stale WAL pages cannot overlay the restored rows."""
        self.require_idle_for_restore()
        with self._validated_snapshot(content) as uri:
            with closing(sqlite3.connect(uri, uri=True)) as source:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(self.db_path, timeout=10.0)) as target:
                    source.backup(target)
        self._future_schema_version = None

    def require_idle_for_restore(self) -> None:
        if self._active_deliveries:
            raise QueueRestoreBusy("A queue delivery is in progress. Retry restore once it finishes.")

    @property
    def restore_hold_path(self) -> Path:
        return self.db_path.with_name(f"{self.db_path.name}.restore-pending")

    @property
    def restore_blocks_claims(self) -> bool:
        return self._restore_in_progress or self.restore_hold_path.is_symlink() or self.restore_hold_path.exists()

    def require_matching_restore(self, archive_digest: str) -> None:
        path = self.restore_hold_path
        try:
            if path.is_symlink():
                raise OSError("Queue restore marker is a symbolic link.")
            if path.exists() and not path.is_file():
                raise OSError("Queue restore marker is not a regular file.")
            with path.open(encoding="ascii") as marker:
                if marker.read(65) != archive_digest:
                    raise QueueRestoreBusy("Queue delivery is paused after a partial restore. Retry the same backup.")
        except FileNotFoundError:
            return
        except (OSError, UnicodeError) as exc:
            raise QueueRestoreBusy("Queue restore status is unavailable. Check the restore marker.") from exc

    @contextmanager
    def pause_claims_for_restore(self) -> Iterator[None]:
        self._restore_in_progress = True
        try:
            yield
        finally:
            self._restore_in_progress = False

    def hold_claims_until_restored(self, archive_digest: str) -> None:
        self.require_matching_restore(archive_digest)
        atomic_write_text(self.restore_hold_path, archive_digest, encoding="ascii")

    def finish_restore_hold(self) -> None:
        self.restore_hold_path.unlink(missing_ok=True)

    def init_db(self) -> None:
        """Create the queued_events table and indexes if they do not exist."""
        if self.db_path.exists():
            with sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True) as probe:
                version = int(probe.execute("PRAGMA user_version").fetchone()[0])
            if version > QUEUE_SCHEMA_VERSION:
                self._future_schema_version = version
                logger.error("Offline queue schema %s is newer than supported; access is disabled.", version)
                return
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if schema_version > QUEUE_SCHEMA_VERSION:
                self._future_schema_version = schema_version
                logger.error("Offline queue schema %s is newer than supported; leaving it unchanged.", schema_version)
                return
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS queued_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL DEFAULT 'default',
                    event_type TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    completed_at INTEGER DEFAULT NULL,
                    event_id TEXT DEFAULT NULL,
                    claimed_at INTEGER DEFAULT NULL,
                    source_context TEXT DEFAULT NULL
                )
                """
            )
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(queued_events)")}
            additions = {
                "username": "TEXT DEFAULT 'default'",
                "completed_at": "INTEGER DEFAULT NULL",
                "event_id": "TEXT DEFAULT NULL",
                "claimed_at": "INTEGER DEFAULT NULL",
                "source_context": "TEXT DEFAULT NULL",
            }
            for name, definition in additions.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE queued_events ADD COLUMN {name} {definition}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_queued_events_status ON queued_events(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_queued_events_completed_at ON queued_events(completed_at)")
            conn.execute(f"PRAGMA user_version = {QUEUE_SCHEMA_VERSION}")
            conn.commit()

    def enqueue(
        self,
        event_type: str,
        payload: dict[str, Any],
        error: str = "",
        username: str = "default",
        event_id: Optional[str] = None,
        status: str = "pending",
        eligibility_media: Optional[ParsedMedia] = None,
        *,
        source_service: str | None = None,
        occurred_at: TimeValue | None = None,
        live_completion: bool | None = None,
        in_flight: bool = False,
        household: bool = False,
        prepared_completion_id: str | None = None,
        require_item_confirmation: bool = False,
        watched_at: str | None = None,
    ) -> int:
        """Insert a failed event into the offline retry queue."""
        if status not in {"pending", "failed"}:
            raise ValueError("Queue entries may only be enqueued as pending or failed.")
        if (in_flight or prepared_completion_id is not None) and (
            not live_completion or event_type not in DUPLICATE_SENSITIVE_EVENT_TYPES
        ):
            raise ValueError("Only live history completions may reserve an initial delivery.")
        queue_payload = dict(payload)
        source_context = None
        if eligibility_media is not None:
            queue_payload[ELIGIBILITY_MEDIA_KEY] = {
                "media_type": eligibility_media.media_type,
                "duration_ms": eligibility_media.duration_ms,
                "progress": eligibility_media.progress,
                "live_completion": (
                    eligibility_media.event == "media.scrobble" if live_completion is None else bool(live_completion)
                ),
                "library_section_title": eligibility_media.library_section_title,
                "file_path": media_file_path(eligibility_media) or None,
            }
            if eligibility_media._plex_corroborated_watched:
                queue_payload[ELIGIBILITY_MEDIA_KEY]["corroborated_plex_watched"] = True
                queue_payload[ELIGIBILITY_MEDIA_KEY]["progress"] = None
            if household:
                queue_payload[ELIGIBILITY_MEDIA_KEY]["household"] = True
            if prepared_completion_id is not None:
                queue_payload[ELIGIBILITY_MEDIA_KEY]["prepared_completion_id"] = prepared_completion_id
            if eligibility_media._requires_filter_evidence:
                queue_payload[ELIGIBILITY_MEDIA_KEY]["require_filter_evidence"] = True
            if require_item_confirmation:
                queue_payload[ELIGIBILITY_MEDIA_KEY]["require_item_confirmation"] = True
            if watched_at:
                queue_payload[ELIGIBILITY_MEDIA_KEY]["watched_at"] = watched_at
            source_context = json.dumps(
                source_facts_from_media(eligibility_media, service=source_service, occurred_at=occurred_at)
            )
        elif require_item_confirmation or watched_at:
            meta_env: dict[str, Any] = {}
            if require_item_confirmation:
                meta_env["require_item_confirmation"] = True
            if watched_at:
                meta_env["watched_at"] = watched_at
            queue_payload[ELIGIBILITY_MEDIA_KEY] = meta_env
        payload_str = json.dumps(queue_payload)
        now = int(self._clock())
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO queued_events
                    (username, event_type, payload, created_at, retry_count, last_error, status, event_id,
                     source_context, claimed_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    username or "default",
                    event_type,
                    payload_str,
                    now,
                    self.sanitize_error(error),
                    "processing" if in_flight else status,
                    event_id,
                    source_context,
                    now if in_flight or prepared_completion_id is not None else None,
                ),
            )
            conn.commit()
            item_id = cursor.lastrowid or 0
        logger.debug("%s %s queue operation (id: %s)", "Reserved" if in_flight else "Enqueued", event_type, item_id)
        self._notify_change()
        return item_id

    @staticmethod
    def _simkl_completion_payload(media: ParsedMedia, watched_at: str) -> dict[str, Any]:
        return {
            "media": media.model_dump(
                mode="json",
                include={
                    "event",
                    "username",
                    "media_type",
                    "title",
                    "year",
                    "show_title",
                    "show_year",
                    "season",
                    "episode",
                    "ids",
                    "show_ids",
                    "ids_scope",
                    "progress",
                },
            ),
            "watched_at": watched_at,
        }

    def prepare_simkl_completion(
        self, media: ParsedMedia, *, native_stop: bool, watched_at: str, source_service: str | None
    ) -> PreparedSimklCompletion:
        """Save an unsent Simkl completion while the webhook is still delivering to Trakt."""
        operation_id = uuid4().hex
        item_id = self.enqueue(
            "simkl_scrobble_stop" if native_stop else "simkl_sync_history",
            self._simkl_completion_payload(media, watched_at),
            eligibility_media=media,
            source_service=source_service,
            occurred_at=watched_at,
            live_completion=True,
            prepared_completion_id=operation_id,
        )
        return PreparedSimklCompletion(item_id, operation_id, watched_at, native_stop)

    @staticmethod
    def _matches_prepared_completion(eligibility: Any, prepared: PreparedSimklCompletion) -> bool:
        return isinstance(eligibility, dict) and eligibility.get("prepared_completion_id") == prepared.operation_id

    def _prepared_payload(self, conn: sqlite3.Connection, prepared: PreparedSimklCompletion) -> str | None:
        row = conn.execute("SELECT payload FROM queued_events WHERE id = ?", (prepared.item_id,)).fetchone()
        if row is None:
            return None
        payload = row["payload"]
        _, eligibility = _decode_queue_payload(payload)
        return payload if self._matches_prepared_completion(eligibility, prepared) else None

    def _claim_prepared_completion(self, prepared: PreparedSimklCompletion, event_type: str) -> int | None:
        now = int(self._clock())
        with self._get_connection() as conn:
            payload = self._prepared_payload(conn, prepared)
            if payload is None:
                return None
            cursor = conn.execute(
                """UPDATE queued_events SET status = 'processing', claimed_at = ?
                   WHERE id = ? AND payload = ? AND event_type = ? AND status = 'pending'
                     AND claimed_at = created_at""",
                (now, prepared.item_id, payload, event_type),
            )
            conn.commit()
            return now if cursor.rowcount == 1 else None

    async def send_simkl_completion(
        self,
        media: ParsedMedia,
        send: Callable[[], Awaitable[Any]],
        *,
        native_stop: bool,
        watched_at: str,
        event_id: str | None = None,
        on_interrupted: Callable[[LiveCompletionRetry], None] | None = None,
        household_profile: str | None = None,
        source_service: str | None = None,
        prepared: PreparedSimklCompletion | None = None,
    ) -> tuple[Any, LiveCompletionRetry | None]:
        """Reserve the original operation before starting a duplicate-sensitive provider call."""
        if (blocked := blocked_media_send()) is not None:
            return blocked, None
        if household_profile is not None and not is_valid_named_profile(household_profile):
            return {"status": "skipped", "reason": "Household Simkl delivery requires a valid named profile."}, None
        event_type = "simkl_scrobble_stop" if native_stop else "simkl_sync_history"
        claimed_at = None
        if prepared is not None:
            claimed_at = self._claim_prepared_completion(prepared, event_type)
            if claimed_at is None:
                saved = self.get_item(prepared.item_id, include_eligibility=True)
                if saved is None or not self._matches_prepared_completion(saved.get(ELIGIBILITY_MEDIA_KEY), prepared):
                    return {"status": "skipped"}, None
                if saved["status"] in {"pending", "processing", "failed"}:
                    state = "failed" if saved["status"] == "failed" else "queued"
                    reason = saved["last_error"] or "Simkl completion is being handled by the queue."
                    return {"status": state, "reason": reason}, LiveCompletionRetry(
                        event_type, prepared.item_id, state, reason
                    )
                return {"status": "success" if saved["status"] == "completed" else "skipped"}, None
            reservation = self._track_live_completion(event_type, prepared.item_id, on_interrupted, claimed_at)
        else:
            reservation = self.reserve_live_completion(
                event_type,
                self._simkl_completion_payload(media, watched_at),
                media,
                username=household_profile or "default",
                event_id=event_id,
                source_service=source_service,
                occurred_at=watched_at if household_profile is None else None,
                on_interrupted=on_interrupted,
                household=household_profile is not None,
                watched_at=watched_at,
            )
        with reservation as item_id:
            try:
                response = await send()
            except Exception as exc:
                response = {"status": "error", "error": self.sanitize_error(str(exc)), "interrupted": True}
                retry = self.finish_live_completion(event_type, item_id, interrupted=True, claimed_at=claimed_at)
                return response, retry
            return response, self.finish_live_completion(
                event_type, item_id, response, retain_rejection=True, claimed_at=claimed_at
            )

    @contextmanager
    def reserve_live_completion(
        self,
        event_type: str,
        payload: dict[str, Any],
        media: ParsedMedia,
        *,
        username: str = "default",
        event_id: str | None = None,
        source_service: str | None = None,
        occurred_at: TimeValue | None = None,
        watched_at: str | None = None,
        on_interrupted: Callable[[LiveCompletionRetry], None] | None = None,
        household: bool = False,
    ) -> Iterator[int]:
        """Commit the exact history operation before its provider call starts."""
        item_id = self.enqueue(
            event_type,
            payload,
            username=username,
            event_id=event_id,
            eligibility_media=media,
            source_service=source_service,
            occurred_at=occurred_at,
            live_completion=True,
            in_flight=True,
            household=household,
            watched_at=watched_at,
        )
        with self._track_live_completion(event_type, item_id, on_interrupted) as reserved:
            yield reserved

    @contextmanager
    def _track_live_completion(
        self,
        event_type: str,
        item_id: int,
        on_interrupted: Callable[[LiveCompletionRetry], None] | None,
        claimed_at: int | None = None,
    ) -> Iterator[int]:
        self._active_deliveries += 1
        try:
            yield item_id
        except (asyncio.CancelledError, Exception):
            retry = self.finish_live_completion(event_type, item_id, interrupted=True, claimed_at=claimed_at)
            if retry is not None and on_interrupted is not None:
                on_interrupted(retry)
            raise
        finally:
            self._active_deliveries -= 1

    def finish_live_completion(
        self,
        event_type: str,
        item_id: int,
        response: Any = None,
        *,
        interrupted: bool = False,
        retain_rejection: bool = False,
        claimed_at: int | None = None,
    ) -> LiveCompletionRetry | None:
        outcome = delivery_outcome(response, duplicate_sensitive=True, interrupted=interrupted)
        provider = "Simkl" if event_type in SIMKL_QUEUE_EVENT_TYPES else "Trakt"
        identity_rejection = (not interrupted) and is_definite_identity_rejection(response)
        reason = ""
        if outcome.retry == RetryDisposition.AUTOMATIC:
            reason = f"HTTP 429: {provider} rate limited the completion. Saved for automatic retry."
        elif outcome.retry == RetryDisposition.CONFIRM_HISTORY:
            reason = f"Outcome uncertain after {provider} delivery; retry may duplicate watch history."
        elif outcome.status_code in {401, 403}:
            reason = f"HTTP {outcome.status_code}: {provider} authorization failed. Reauthorize before retrying."
        elif identity_rejection:
            code_part = f"HTTP {outcome.status_code}: " if outcome.status_code is not None else ""
            reason = f"{code_part}{provider} did not match the media item. Fix Match required."
        elif retain_rejection and outcome.legacy_state == "failed" and outcome.status_code is not None:
            if 400 <= outcome.status_code < 500:
                reason = f"HTTP {outcome.status_code}: {provider} rejected the completion."
        with self._get_connection() as conn:
            if not reason:
                conn.execute(
                    """DELETE FROM queued_events
                       WHERE id = ? AND status = 'processing' AND claimed_at = COALESCE(?, created_at)""",
                    (item_id, claimed_at),
                )
                conn.commit()
                return None
            if identity_rejection:
                existing = conn.execute(
                    """SELECT payload FROM queued_events
                       WHERE id = ? AND status = 'processing' AND claimed_at = COALESCE(?, created_at)""",
                    (item_id, claimed_at),
                ).fetchone()
                if not existing:
                    return None
                raw_payload, eligibility = _decode_queue_payload(existing["payload"])
                meta_env = dict(eligibility) if isinstance(eligibility, dict) else {}
                meta_env["failure_class"] = "identity_repair_required"
                meta_env["retry_disposition"] = "repair_identity"
                meta_env["rejection_reason"] = self.sanitize_error(reason)
                updated_payload = json.dumps({**raw_payload, ELIGIBILITY_MEDIA_KEY: meta_env})
                cursor = conn.execute(
                    """UPDATE queued_events SET status = ?, last_error = ?, payload = ?, claimed_at = NULL
                       WHERE id = ? AND status = 'processing' AND claimed_at = COALESCE(?, created_at)""",
                    (outcome.queue_status, reason, updated_payload, item_id, claimed_at),
                )
            else:
                cursor = conn.execute(
                    """UPDATE queued_events SET status = ?, last_error = ?, claimed_at = NULL
                       WHERE id = ? AND status = 'processing' AND claimed_at = COALESCE(?, created_at)""",
                    (outcome.queue_status, reason, item_id, claimed_at),
                )
            conn.commit()
            if not cursor.rowcount:
                return None
        state = "queued" if outcome.queue_status == "pending" else "failed"
        return LiveCompletionRetry(event_type, item_id, state, reason)

    def attach_event(self, item_ids: list[int], event_id: str) -> None:
        """Associate queued operations created before their source event was persisted."""
        if not item_ids or not event_id:
            return
        with self._get_connection() as conn:
            conn.executemany(
                "UPDATE queued_events SET event_id = ? WHERE id = ?",
                [(event_id, item_id) for item_id in item_ids],
            )
            conn.commit()

    def attach_prepared_simkl_completion(self, prepared: PreparedSimklCompletion, event_id: str) -> bool:
        """Link the same prepared operation even when the queue has been restored."""
        if not event_id:
            return False
        with self._get_connection() as conn:
            payload = self._prepared_payload(conn, prepared)
            if payload is None:
                return False
            cursor = conn.execute(
                "UPDATE queued_events SET event_id = ? WHERE id = ? AND payload = ?",
                (event_id, prepared.item_id, payload),
            )
            conn.commit()
            return cursor.rowcount == 1

    def get_event_queue_state(
        self,
        event_id: str,
        tracker: Optional[str] = None,
        exclude_ids: Optional[set[int]] = None,
        *,
        empty_state: str = "success",
        exclude_household: bool = False,
    ) -> str:
        """Summarize linked queue items for one source activity event."""
        event_types: tuple[str, ...]
        if tracker in {"simkl", "trakt"}:
            comparison = "IN" if tracker == "simkl" else "NOT IN"
            event_filter = f"AND event_type {comparison} (?, ?)"
            event_types = SIMKL_QUEUE_EVENT_TYPES
        else:
            event_filter = ""
            event_types = ()
        excluded = sorted(exclude_ids or ())
        if excluded:
            event_filter += f" AND id NOT IN ({', '.join('?' for _ in excluded)})"
        with self._get_connection() as conn:
            rows = conn.execute(
                f"SELECT status, payload FROM queued_events WHERE event_id = ? {event_filter}",
                (event_id, *event_types, *excluded),
            ).fetchall()
        statuses: set[str] = set()
        for row in rows:
            if exclude_household:
                _, eligibility = _decode_queue_payload(row["payload"])
                if isinstance(eligibility, dict) and eligibility.get("household") is True:
                    continue
            statuses.add(str(row["status"]))
        if not statuses:
            return empty_state
        has_pending = "pending" in statuses
        has_processing = "processing" in statuses
        has_failed = "failed" in statuses
        has_completed = "completed" in statuses
        if has_failed and (has_pending or has_processing or has_completed):
            return "partial"
        if has_pending or has_processing:
            return "queued"
        if has_failed:
            return "failed"
        return "success"

    def retry_failed_item(
        self,
        item_id: int,
        event_id: str | None,
        confirm_duplicate_history: bool = False,
    ) -> str:
        """Requeue one failed operation linked to an event, with explicit duplicate-risk approval."""
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT event_type, status, event_id, last_error, payload FROM queued_events WHERE id = ?",
                (item_id,),
            ).fetchone()
            if not row or row["event_id"] != event_id:
                return "not_found"
            if row["status"] != "failed":
                return "not_failed"
            event_type = str(row["event_type"])
            if event_type not in {
                "sync_collection",
                "sync_ratings",
                "sync_watchlist",
                *DUPLICATE_SENSITIVE_EVENT_TYPES,
            }:
                return "unsupported"
            last_error = str(row["last_error"] or "").lower()
            _, eligibility = _decode_queue_payload(row["payload"])
            if isinstance(eligibility, dict) and eligibility.get("failure_class") == "identity_repair_required":
                return "repair_required"
            can_retry_after_reauth = _is_live_completion(event_type, eligibility) and (
                re.match(r"^http (401|403)\b", last_error) is not None
                or last_error in {"unauthorized", "forbidden", "authentication failed (token refresh failed)"}
            )
            if not can_retry_after_reauth and any(
                term in last_error
                for term in (
                    "unauthorized",
                    "forbidden",
                    "invalid token",
                    "not authenticated",
                    "http 400",
                    "http 401",
                    "http 403",
                    "http 404",
                )
            ):
                return "not_retryable"
            retryable_hint = any(
                term in last_error
                for term in (
                    "timeout",
                    "network",
                    "connect",
                    "unavailable",
                    "temporarily",
                    "http 429",
                    "http 500",
                    "http 502",
                    "http 503",
                    "http 504",
                    "service busy",
                    "uncertain",
                    "interrupted",
                )
            )
            if not (retryable_hint or can_retry_after_reauth):
                return "not_retryable"
            if event_type in DUPLICATE_SENSITIVE_EVENT_TYPES and not confirm_duplicate_history:
                return "confirmation_required"
            conn.execute(
                "UPDATE queued_events SET status = 'pending', retry_count = 0, "
                "last_error = '', claimed_at = NULL WHERE id = ?",
                (item_id,),
            )
            conn.commit()
        self._notify_change()
        return "queued"

    def repair_failed_item(
        self,
        item_id: int,
        *,
        media: ParsedMedia,
        event_id: str | None = None,
        confirm_unchanged: bool = False,
        confirm_duplicate_history: bool = False,
    ) -> str:
        """Apply a verified canonical identity to a failed completion and requeue it.

        Preserves original ``watched_at`` provenance and converts definitively
        rejected ``scrobble_stop`` entries to ``sync_history`` so Trakt records
        the original watch timestamp safely. Never blind-retries an unchanged
        rejected payload unless ``confirm_unchanged=True``, and requires
        ``confirm_duplicate_history=True`` for non-``identity_repair_required``
        rows (whose prior delivery outcome may be uncertain).
        """
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT event_type, status, event_id, payload, source_context FROM queued_events WHERE id = ?",
                (item_id,),
            ).fetchone()
            if not row or (event_id is not None and row["event_id"] != event_id):
                return "not_found"
            if row["status"] != "failed":
                return "not_failed"
            event_type = str(row["event_type"])
            if event_type not in DUPLICATE_SENSITIVE_EVENT_TYPES:
                return "unsupported"

            old_payload, eligibility = _decode_queue_payload(row["payload"])
            meta_env = dict(eligibility) if isinstance(eligibility, dict) else {}
            if meta_env.get("failure_class") != "identity_repair_required" and not confirm_duplicate_history:
                return "confirmation_required"

            # Resolve original watched_at without inventing a new timestamp.
            original_watched_at: str | None = None
            raw_meta_wa = meta_env.get("watched_at")
            if isinstance(raw_meta_wa, str) and raw_meta_wa.strip():
                original_watched_at = raw_meta_wa.strip()
            if not original_watched_at:
                original_watched_at = _extract_nested_watched_at(old_payload)
            if not original_watched_at and row["source_context"]:
                try:
                    sc = json.loads(row["source_context"])
                except (TypeError, ValueError):
                    sc = None
                if isinstance(sc, dict) and isinstance(sc.get("occurred_at"), str) and sc["occurred_at"].strip():
                    original_watched_at = sc["occurred_at"].strip()
            if not original_watched_at:
                return "missing_watched_at"

            # Build the repaired destination payload.
            if event_type in SIMKL_QUEUE_EVENT_TYPES:
                new_event_type = "simkl_sync_history"
                new_payload = self._simkl_completion_payload(media, original_watched_at)
            else:
                new_event_type = "sync_history"
                new_payload = media.to_trakt_history_payload(watched_at=original_watched_at)

            # Reject blind retries of an identical rejected identity unless explicitly confirmed.
            if not confirm_unchanged and _completion_identity_signature(old_payload) == _completion_identity_signature(
                new_payload
            ):
                return "unchanged_identity"

            meta_env["media_type"] = media.media_type
            meta_env["failure_class"] = "repaired"
            meta_env["retry_disposition"] = "repaired_identity"
            meta_env["identity_repaired"] = True
            meta_env["repaired_from_event_type"] = event_type
            meta_env["watched_at"] = original_watched_at
            meta_env.pop("rejection_reason", None)
            new_payload[ELIGIBILITY_MEDIA_KEY] = meta_env

            conn.execute(
                """UPDATE queued_events
                   SET event_type = ?, payload = ?, status = 'pending',
                       retry_count = 0, last_error = '', claimed_at = NULL
                   WHERE id = ?""",
                (new_event_type, json.dumps(new_payload), item_id),
            )
            conn.commit()
        self._notify_change()
        return "queued"

    def discard_item(self, item_id: int) -> bool:
        """Discard one outstanding item if a delivery worker has not claimed it."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "DELETE FROM queued_events WHERE id = ? AND status IN ('pending', 'failed')",
                (item_id,),
            )
            conn.commit()
            removed = cursor.rowcount == 1
        if removed:
            self._notify_change()
        return removed

    def mark_identity_repair_required(self, item_id: int, reason: str) -> None:
        """Tag a failed completion row as requiring identity repair (Fix Match)."""
        sanitized = self.sanitize_error(reason)
        with self._get_connection() as conn:
            row = conn.execute("SELECT payload FROM queued_events WHERE id = ?", (item_id,)).fetchone()
            if not row:
                return
            raw_payload, eligibility = _decode_queue_payload(row["payload"])
            meta_env = dict(eligibility) if isinstance(eligibility, dict) else {}
            meta_env["failure_class"] = "identity_repair_required"
            meta_env["retry_disposition"] = "repair_identity"
            meta_env["rejection_reason"] = sanitized
            updated = json.dumps({**raw_payload, ELIGIBILITY_MEDIA_KEY: meta_env})
            conn.execute(
                "UPDATE queued_events SET status = 'failed', last_error = ?, payload = ?, claimed_at = NULL "
                "WHERE id = ?",
                (sanitized, updated, item_id),
            )
            conn.commit()
        self._notify_change()

    def resolve_repaired_event_items(
        self,
        event_id: str,
        *,
        trackers: set[str],
        include_household: bool = False,
        household_usernames: set[str] | None = None,
        household_trackers: set[str] | None = None,
    ) -> int:
        """Remove failed ``identity_repair_required`` queue rows superseded by a successful Fix Match delivery."""
        if not event_id or (not trackers and not include_household):
            return 0
        removed_ids: list[int] = []
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT id, username, event_type, payload FROM queued_events WHERE event_id = ? AND status = 'failed'",
                (event_id,),
            ).fetchall()
            for row in rows:
                _, eligibility = _decode_queue_payload(row["payload"])
                if not isinstance(eligibility, dict) or eligibility.get("failure_class") != "identity_repair_required":
                    continue
                is_hh = eligibility.get("household") is True
                event_type = str(row["event_type"])
                is_simkl = event_type in SIMKL_QUEUE_EVENT_TYPES
                tracker_name = "simkl" if is_simkl else "trakt"
                if is_hh:
                    if not include_household:
                        continue
                    if household_trackers is not None and tracker_name not in household_trackers:
                        continue
                    if household_usernames is not None and str(row["username"]) not in household_usernames:
                        continue
                    removed_ids.append(int(row["id"]))
                elif tracker_name in trackers:
                    removed_ids.append(int(row["id"]))
            if removed_ids:
                placeholders = ", ".join("?" for _ in removed_ids)
                conn.execute(f"DELETE FROM queued_events WHERE id IN ({placeholders})", removed_ids)
            conn.commit()
        if removed_ids:
            self._notify_change()
        return len(removed_ids)

    def claim_pending(
        self,
        limit: int = 20,
        lease_seconds: int = QUEUE_CLAIM_LEASE_SECONDS,
        exclude_ids: Optional[set[int]] = None,
        on_expired: Optional[Any] = None,
    ) -> list[dict[str, Any]]:
        """Atomically lease pending work so concurrent workers cannot dispatch it twice."""
        if self.restore_blocks_claims:
            return []
        now = int(self._clock())
        cutoff = now - max(1, int(lease_seconds))
        history_types = sorted(DUPLICATE_SENSITIVE_EVENT_TYPES)
        history_placeholders = ", ".join("?" for _ in history_types)
        excluded = sorted(exclude_ids or ())
        exclusion = f"AND id NOT IN ({', '.join('?' for _ in excluded)})" if excluded else ""
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            expired_history = conn.execute(
                f"""SELECT id, event_id, event_type, retry_count FROM queued_events
                WHERE status = 'processing' AND (claimed_at IS NULL OR claimed_at <= ?)
                    AND event_type IN ({history_placeholders})""",
                (cutoff, *history_types),
            ).fetchall()
            # An interrupted history write may already have reached its tracker. Keep it
            # failed for explicit, duplicate-aware manual recovery. Other queue
            # operations can safely return to pending.
            conn.execute(
                f"""
                UPDATE queued_events
                SET status = CASE WHEN event_type IN ({history_placeholders}) THEN 'failed' ELSE 'pending' END,
                    last_error = CASE WHEN event_type IN ({history_placeholders})
                        THEN 'Outcome uncertain after interrupted delivery; retry may duplicate history.'
                        ELSE last_error END,
                    claimed_at = NULL
                WHERE status = 'processing' AND (claimed_at IS NULL OR claimed_at <= ?)
                """,
                (*history_types, *history_types, cutoff),
            )
            rows = conn.execute(
                f"""
                SELECT id FROM queued_events
                WHERE status = 'pending' AND (claimed_at IS NULL OR claimed_at <= ?) {exclusion}
                ORDER BY created_at ASC, id ASC
                LIMIT ?
                """,
                (cutoff, *excluded, max(0, int(limit))),
            ).fetchall()
            item_ids = [int(row["id"]) for row in rows]
            if item_ids:
                conn.executemany(
                    "UPDATE queued_events SET status = 'processing', claimed_at = ? "
                    "WHERE id = ? AND status = 'pending'",
                    [(now, item_id) for item_id in item_ids],
                )
            conn.commit()
        # Report after committing so Activity sees the recovered queue state.
        if on_expired:
            for item in expired_history:
                if item["event_id"]:
                    try:
                        on_expired(
                            item["event_id"],
                            item["event_type"],
                            item["id"],
                            "failed",
                            "Outcome uncertain after interrupted delivery; retry may duplicate history.",
                            item["retry_count"] + 2,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not record expired queue item %s: %s", item["id"], self.sanitize_error(str(exc))
                        )
        return [
            item
            for item_id in item_ids
            if (item := self.get_item(item_id, include_eligibility=True, include_source_context=True)) is not None
        ]

    def release_claim(self, item_id: int) -> bool:
        """Return an unprocessed leased item to pending."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "UPDATE queued_events SET status = 'pending', claimed_at = NULL WHERE id = ? AND status = 'processing'",
                (item_id,),
            )
            conn.commit()
            return cursor.rowcount == 1

    def get_pending(self, limit: int = 20) -> list[dict[str, Any]]:
        """Retrieve pending events sorted by created_at ascending."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, username, event_type, payload, created_at, retry_count, last_error, status, event_id
                FROM queued_events
                WHERE status = 'pending'
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (limit,),
            )
            rows = cursor.fetchall()

        items = []
        for r in rows:
            p, _ = _decode_queue_payload(r["payload"])
            items.append(
                {
                    "id": r["id"],
                    "username": r["username"] if "username" in r.keys() else "default",
                    "event_type": r["event_type"],
                    "payload": p,
                    "created_at": r["created_at"],
                    "retry_count": r["retry_count"],
                    "last_error": self.sanitize_error(r["last_error"] or ""),
                    "status": r["status"],
                    "event_id": r["event_id"],
                }
            )
        return items

    def mark_success(self, item_id: int) -> None:
        """Mark a successfully processed item as completed in the queue."""
        now = int(self._clock())
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE queued_events SET status = 'completed', completed_at = ?, claimed_at = NULL WHERE id = ?",
                (now, item_id),
            )
            conn.commit()
        self._notify_change()

    def paired_trakt_completion_state(self, item: dict[str, Any]) -> str | None:
        """Find a legacy stop/history companion for the same activity and destination."""
        event_type = item["event_type"]
        event_id = item.get("event_id")
        if not event_id or event_type not in {"scrobble_stop", "sync_history"}:
            return None

        def writes_history(payload: Any) -> bool:
            progress = payload.get("progress") if isinstance(payload, dict) else None
            return isinstance(progress, (int, float)) and progress >= NATIVE_WATCH_THRESHOLD

        if event_type == "scrobble_stop" and not writes_history(item["payload"]):
            return None
        other_type = "scrobble_stop" if event_type == "sync_history" else "sync_history"
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT status, payload, last_error
                FROM queued_events
                WHERE event_id = ? AND username = ? AND event_type = ?
                    AND status IN ('completed', 'processing', 'failed')
                """,
                (event_id, item["username"], other_type),
            ).fetchall()
        states = set()
        for row in rows:
            if other_type == "scrobble_stop" and not writes_history(_decode_queue_payload(row["payload"])[0]):
                continue
            if row["status"] == "failed":
                error = (row["last_error"] or "").lower()
                if "uncertain" in error:
                    states.add("uncertain")
            else:
                states.add(row["status"])
        return next((state for state in ("completed", "processing", "uncertain") if state in states), None)

    def mark_failure(self, item_id: int, error: str = "", max_retries: int = 5) -> str:
        """Increment retry count, and transition to 'failed' if max_retries reached."""
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT retry_count FROM queued_events WHERE id = ?", (item_id,))
            row = cursor.fetchone()
            if not row:
                return "missing"

            new_count = row["retry_count"] + 1
            new_status = "failed" if new_count >= max_retries else "pending"
            conn.execute(
                """
                UPDATE queued_events
                SET retry_count = ?, last_error = ?, status = ?, claimed_at = NULL
                WHERE id = ?
                """,
                (new_count, self.sanitize_error(error), new_status, item_id),
            )
            conn.commit()
        self._notify_change()
        return new_status

    def get_pending_count(self) -> int:
        """Return pending and currently leased queue item count."""
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT COUNT(*) as cnt FROM queued_events WHERE status IN ('pending', 'processing')")
            row = cursor.fetchone()
            return int(row["cnt"]) if row else 0

    def get_item(
        self,
        item_id: int,
        *,
        include_eligibility: bool = False,
        include_source_context: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Return one queue item by ID, independent of its current status."""
        with self._get_connection() as conn:
            row = conn.execute(
                """
                SELECT id, username, event_type, payload, created_at, retry_count, last_error, status, event_id,
                       source_context
                FROM queued_events WHERE id = ?
                """,
                (item_id,),
            ).fetchone()
        if not row:
            return None
        return self._item_from_row(row, include_eligibility, include_source_context)

    def list_inspectable_items(self, status: str, limit: int, offset: int) -> list[dict[str, Any]]:
        """Page through outstanding queue records for the admin inspector."""
        with self._get_connection() as conn:
            if status == "all":
                rows = conn.execute(
                    """
                    SELECT id, username, event_type, payload, created_at, retry_count, last_error, status,
                           event_id, source_context
                    FROM queued_events
                    WHERE status IN ('pending', 'processing', 'failed')
                    ORDER BY id DESC LIMIT ? OFFSET ?
                    """,
                    (limit, offset),
                ).fetchall()
            elif status in {"pending", "processing"}:
                rows = conn.execute(
                    """
                    SELECT id, username, event_type, payload, created_at, retry_count, last_error, status,
                           event_id, source_context
                    FROM queued_events
                    WHERE status = ?
                    ORDER BY id DESC LIMIT ? OFFSET ?
                    """,
                    (status, limit, offset),
                ).fetchall()
            else:
                # Filter derived failed subtypes (failed, confirm_required, repair_required) safely in Python
                # while keeping raw SQLite status='failed' for v4.8.0 rollback compatibility.
                candidates = conn.execute(
                    """
                    SELECT id, username, event_type, payload, created_at, retry_count, last_error, status,
                           event_id, source_context
                    FROM queued_events
                    WHERE status = 'failed'
                    ORDER BY id DESC
                    """
                ).fetchall()
                matched = [r for r in candidates if _derived_failed_status(r["event_type"], r["payload"]) == status]
                rows = matched[offset : offset + limit]
        return [self._item_from_row(row, True, True) for row in rows]

    def _item_from_row(
        self, row: sqlite3.Row, include_eligibility: bool, include_source_context: bool
    ) -> dict[str, Any]:
        payload, eligibility = _decode_queue_payload(row["payload"])
        item = {
            "id": row["id"],
            "username": row["username"],
            "event_type": row["event_type"],
            "payload": payload,
            "created_at": row["created_at"],
            "retry_count": row["retry_count"],
            "last_error": self.sanitize_error(row["last_error"] or ""),
            "status": row["status"],
            "event_id": row["event_id"],
        }
        if include_eligibility and eligibility is not None:
            item[ELIGIBILITY_MEDIA_KEY] = eligibility
        if include_source_context and row["source_context"] is not None:
            try:
                source = json.loads(row["source_context"])
            except (TypeError, ValueError):
                source = None
            if isinstance(source, dict):
                item[_SOURCE_CONTEXT] = source
        return item

    def get_operation(self, item_id: int, *, namespace: str | None = None) -> LegacyQueueOperation | None:
        """Project an existing row without changing its payload, identity or retry state."""
        item = self.get_item(item_id, include_source_context=True, include_eligibility=True)
        if item is None:
            return None
        return from_queue_record(
            item,
            namespace=namespace,
            source_context=item.pop(_SOURCE_CONTEXT, None),
            eligibility=item.pop(ELIGIBILITY_MEDIA_KEY, None),
        )

    def get_all_count(self) -> dict[str, int]:
        """Return total counts by status."""
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT status, COUNT(*) as cnt FROM queued_events GROUP BY status")
            rows = cursor.fetchall()
        counts = {"pending": 0, "processing": 0, "failed": 0, "completed": 0}
        for r in rows:
            status = str(r["status"])
            counts[status] = int(r["cnt"])
            if status == "processing":
                counts["pending"] += int(r["cnt"])
        return counts

    def get_stalled_counts(
        self,
        *,
        stale_pending_minutes: int | None = None,
        item_allowed: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        """Return failed and confirm_required counts, plus stale pending metrics when requested."""
        include_stale = stale_pending_minutes is not None
        if self._future_schema_version is not None:
            empty: dict[str, Any] = {"failed": 0, "confirm_required": 0, "total": 0}
            if include_stale:
                empty.update({"stale_pending": 0, "oldest_pending_age_minutes": 0.0})
            return empty
        now = self._clock()
        stale_pending = 0
        oldest_pending_age_minutes = 0.0
        raw_failed_rows: list[sqlite3.Row] = []
        raw_pending_rows: list[sqlite3.Row] = []
        try:
            with self._get_connection() as conn:
                if item_allowed is None:
                    rows = conn.execute(
                        "SELECT event_type, payload FROM queued_events WHERE status = 'failed'"
                    ).fetchall()
                    if include_stale:
                        oldest_row = conn.execute(
                            "SELECT MIN(created_at) as oldest FROM queued_events "
                            "WHERE status IN ('pending', 'processing')"
                        ).fetchone()
                        if oldest_row and oldest_row["oldest"] is not None:
                            oldest_pending_age_minutes = round(max(0.0, (now - float(oldest_row["oldest"])) / 60.0), 1)
                        if stale_pending_minutes is not None and stale_pending_minutes > 0:
                            cutoff = int(now - stale_pending_minutes * 60)
                            stale_row = conn.execute(
                                "SELECT COUNT(*) as cnt FROM queued_events "
                                "WHERE status IN ('pending', 'processing') AND created_at <= ?",
                                (cutoff,),
                            ).fetchone()
                            stale_pending = int(stale_row["cnt"]) if stale_row else 0
                else:
                    raw_failed_rows = conn.execute(
                        """
                        SELECT id, username, event_type, payload, created_at, retry_count, last_error, status,
                               event_id, source_context
                        FROM queued_events
                        WHERE status = 'failed'
                        """
                    ).fetchall()
                    if include_stale:
                        raw_pending_rows = conn.execute(
                            """
                            SELECT id, username, event_type, payload, created_at, retry_count, last_error, status,
                                   event_id, source_context
                            FROM queued_events
                            WHERE status IN ('pending', 'processing')
                            """
                        ).fetchall()
            if item_allowed is not None:
                rows = [row for row in raw_failed_rows if item_allowed(self._item_from_row(row, True, True))]
                if include_stale:
                    allowed_pending = [
                        row for row in raw_pending_rows if item_allowed(self._item_from_row(row, True, True))
                    ]
                    if allowed_pending:
                        oldest_created_at = min(float(row["created_at"]) for row in allowed_pending)
                        oldest_pending_age_minutes = round(max(0.0, (now - oldest_created_at) / 60.0), 1)
                    if stale_pending_minutes is not None and stale_pending_minutes > 0:
                        cutoff = int(now - stale_pending_minutes * 60)
                        stale_pending = sum(1 for row in allowed_pending if int(row["created_at"]) <= cutoff)
        except (RuntimeError, sqlite3.Error):
            empty = {"failed": 0, "confirm_required": 0, "total": 0}
            if include_stale:
                empty.update({"stale_pending": 0, "oldest_pending_age_minutes": 0.0})
            return empty
        failed = 0
        confirm_required = 0
        repair_required = 0
        for row in rows:
            derived = _derived_failed_status(row["event_type"], row["payload"])
            if derived == "repair_required":
                repair_required += 1
            elif derived == "confirm_required":
                confirm_required += 1
            else:
                failed += 1
        result: dict[str, Any] = {
            "failed": failed,
            "confirm_required": confirm_required,
            "total": failed + confirm_required + repair_required,
        }
        if repair_required > 0:
            result["repair_required"] = repair_required
        if include_stale:
            result.update(
                {
                    "stale_pending": stale_pending,
                    "oldest_pending_age_minutes": oldest_pending_age_minutes,
                }
            )
        return result

    def get_health_summary(
        self,
        *,
        stale_pending_minutes: int = 120,
        failed_limit: int = 20,
        item_allowed: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        """Return a read-only, privacy-safe queue health snapshot for admin diagnostics."""
        if self._future_schema_version is not None:
            return {
                "status": "unsupported",
                "pending": None,
                "pending_count": None,
                "failed_count": None,
                "stale_pending_count": None,
                "oldest_pending_age_minutes": None,
                "failed_items": [],
            }
        from app.services.playback_manager import mask_username_simple

        pending_count = self.get_pending_count()
        stalled = self.get_stalled_counts(stale_pending_minutes=stale_pending_minutes)
        failed_items: list[dict[str, Any]] = []
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, username, event_type, payload, created_at, retry_count, last_error, status,
                       event_id, source_context
                FROM queued_events
                WHERE status = 'failed'
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (max(1, int(failed_limit)),),
            ).fetchall()
        for row in rows:
            item = self._item_from_row(row, True, True)
            if item_allowed is not None and not item_allowed(item):
                failed_items.append(
                    {
                        "id": item["id"],
                        "label": "Held by privacy policy",
                        "status": "held",
                    }
                )
                continue
            error = item["last_error"]
            failure = normalize_result({"error": error}) if error else None
            safe_error = (
                "The tracker limited the request rate."
                if failure and failure.status_code == 429
                else {
                    "transient": "Temporary delivery failure.",
                    "authorization_or_configuration": "Check tracker authentication and configuration.",
                }.get(failure.category, "Delivery failed; inspect the tracker connection.")
                if failure
                else ""
            )
            item_status = "confirm_required" if item["event_type"] in DUPLICATE_SENSITIVE_EVENT_TYPES else "failed"
            failed_items.append(
                {
                    "id": item["id"],
                    "event_type": item["event_type"],
                    "status": item_status,
                    "retry_count": item["retry_count"],
                    "created_at": item["created_at"],
                    "username": mask_username_simple(item["username"]),
                    "last_error": safe_error,
                }
            )
        return {
            "status": "supported",
            "pending": pending_count,
            "pending_count": pending_count,
            "failed_count": stalled["total"],
            "stale_pending_count": stalled["stale_pending"],
            "oldest_pending_age_minutes": stalled["oldest_pending_age_minutes"],
            "failed_items": failed_items,
        }

    @staticmethod
    def _extract_payload_titles(payload: Any) -> list[str]:
        """Collect non-empty media titles embedded in a queue payload for error scrubbing."""
        titles: set[str] = set()

        def collect(obj: Any) -> None:
            if isinstance(obj, dict):
                for key in ("title", "show_title", "grandparent_title", "name"):
                    val = obj.get(key)
                    if isinstance(val, str):
                        cleaned = val.strip()
                        if len(cleaned) >= 3:
                            titles.add(cleaned)
                for nested_key in (
                    "movies",
                    "shows",
                    "seasons",
                    "season",
                    "episodes",
                    "media",
                    "movie",
                    "show",
                    "episode",
                ):
                    if nested_key in obj:
                        collect(obj[nested_key])
            elif isinstance(obj, list):
                for item in obj:
                    collect(item)

        collect(payload)
        return sorted(titles, key=len, reverse=True)

    def get_diagnostic_summary(
        self,
        *,
        max_errors: int = 10,
        item_allowed: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        """Return payload-free queue counts and redacted recent error messages."""
        if self._future_schema_version is not None:
            return {
                "status": "unsupported",
                "counts_by_status": {},
                "counts_by_event_type": {},
                "recent_errors": [],
            }
        try:
            counts_by_status = self.get_all_count()
            counts_by_event_type: dict[str, dict[str, int]] = {}
            recent_errors: list[dict[str, Any]] = []
            with self._get_connection() as conn:
                type_rows = conn.execute(
                    "SELECT event_type, status, COUNT(*) as cnt FROM queued_events GROUP BY event_type, status"
                ).fetchall()
                for row in type_rows:
                    event_type = str(row["event_type"])
                    status = str(row["status"])
                    bucket = counts_by_event_type.setdefault(event_type, {})
                    bucket[status] = int(row["cnt"])
                error_rows = conn.execute(
                    """
                    SELECT id, username, event_type, status, retry_count, last_error, created_at, event_id, payload,
                           source_context
                    FROM queued_events
                    WHERE status IN ('failed', 'pending') AND TRIM(COALESCE(last_error, '')) != ''
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                    """,
                    (max(1, min(int(max_errors) * 3, 50)),),
                ).fetchall()
        except (RuntimeError, sqlite3.Error):
            return {
                "status": "unsupported" if self._future_schema_version is not None else "unavailable",
                "counts_by_status": {},
                "counts_by_event_type": {},
                "recent_errors": [],
            }
        for row in error_rows:
            if len(recent_errors) >= max(0, int(max_errors)):
                break
            error_text = self.sanitize_error(str(row["last_error"] or "")).strip()
            if not error_text:
                continue
            payload, eligibility = _decode_queue_payload(row["payload"])
            if item_allowed is not None:
                candidate = {
                    "id": row["id"],
                    "username": row["username"],
                    "event_type": row["event_type"],
                    "payload": payload,
                    "created_at": row["created_at"],
                    "status": row["status"],
                    "event_id": row["event_id"],
                }
                if eligibility is not None:
                    candidate[ELIGIBILITY_MEDIA_KEY] = eligibility
                if row["source_context"] is not None:
                    try:
                        parsed_ctx = json.loads(row["source_context"])
                    except (TypeError, ValueError):
                        parsed_ctx = None
                    if isinstance(parsed_ctx, dict):
                        candidate[_SOURCE_CONTEXT] = parsed_ctx
                try:
                    allowed = bool(item_allowed(candidate))
                except Exception:
                    allowed = False
                if not allowed:
                    continue
            for title in self._extract_payload_titles(payload):
                error_text = re.sub(re.escape(title), "[redacted-title]", error_text, flags=re.IGNORECASE)
            recent_errors.append(
                {
                    "event_type": str(row["event_type"]),
                    "status": str(row["status"]),
                    "retry_count": int(row["retry_count"] or 0),
                    "last_error": error_text[:240],
                }
            )
        return {
            "status": "supported",
            "counts_by_status": counts_by_status,
            "counts_by_event_type": counts_by_event_type,
            "recent_errors": recent_errors,
        }

    def prune_queue(self, days: int = 90) -> int:
        """Prune completed and failed records older than the specified retention days (default 90)."""
        cutoff = int(self._clock()) - (days * 86400)
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                DELETE FROM queued_events
                WHERE (status = 'completed' AND (completed_at < ? OR (completed_at IS NULL AND created_at < ?)))
                   OR (status = 'failed' AND created_at < ?)
                """,
                (cutoff, cutoff, cutoff),
            )
            conn.commit()
            deleted = cursor.rowcount
        if deleted > 0:
            logger.info(f"Pruned {deleted} offline queue records older than {days} days")
            self._notify_change()
        return deleted

    prune_completed = prune_queue

    def clear_queue(self) -> None:
        """Purge all queued events."""
        with self._get_connection() as conn:
            conn.execute("DELETE FROM queued_events")
            conn.commit()
        self._notify_change()

    def retry_all_failed(self) -> int:
        """Requeue safe idempotent failures; history writes need item-level confirmation."""
        protected_types = sorted(DUPLICATE_SENSITIVE_EVENT_TYPES)
        placeholders = ", ".join("?" for _ in protected_types)
        with self._get_connection() as conn:
            cursor = conn.execute(
                f"""
                UPDATE queued_events SET status = 'pending', retry_count = 0, claimed_at = NULL
                WHERE status = 'failed' AND event_type NOT IN ({placeholders})
                """,
                protected_types,
            )
            conn.commit()
            updated = cursor.rowcount
        if updated > 0:
            self._notify_change()
        return updated


async def process_queue(
    trakt_client: TraktClient,
    queue_mgr: QueueManager,
    max_items: int = 20,
    user_mgr: Optional[Any] = None,
    on_result: Optional[Any] = None,
    simkl_client: Optional[Any] = None,
    eligibility_policy: Optional[Any] = None,
    settings_manager: Optional[Any] = None,
    collection_enabled: bool | Callable[[], bool] | None = None,
    metrics_registry: Optional[Any] = None,
    on_collection_recovered: Optional[Callable[[str, str], None]] = None,
    anilist_client: Optional[Any] = None,
    mal_client: Optional[Any] = None,
    tmdb_client: Optional[Any] = None,
) -> dict[str, int]:
    """Drain pending items from the offline queue and dispatch to their tracker."""
    succeeded = 0
    failed = 0
    processed = 0
    examined_ids: set[int] = set()
    delivery_waits: dict[tuple[str, str], int] = {}

    def is_collection_enabled() -> bool:
        if callable(collection_enabled):
            return bool(collection_enabled())
        if isinstance(collection_enabled, bool):
            return collection_enabled
        if settings_manager is not None:
            return bool(settings_manager.is_sync_collection_enabled())
        if eligibility_policy is not None:
            return bool(eligibility_policy.destination("trakt", "collection", "movie").eligible)
        return False

    def collection_source() -> str:
        if settings_manager is not None:
            try:
                return str(settings_manager.get_sync_collection_info().get("source") or "unknown")
            except Exception:
                return "unknown"
        return "policy" if eligibility_policy is not None else "unknown"

    while processed < max(0, max_items):
        pending = queue_mgr.claim_pending(limit=1, exclude_ids=examined_ids, on_expired=on_result)
        if not pending:
            break
        item = pending[0]
        item_id = item["id"]
        examined_ids.add(item_id)
        username = item.get("username", "default")
        operation = from_queue_record(item, source_context=item.pop(_SOURCE_CONTEXT, None))
        event_type = operation.context.action or ""
        is_simkl = event_type in SIMKL_QUEUE_EVENT_TYPES
        is_secondary = event_type in SECONDARY_TRACKER_EVENT_TYPES
        raw_payload = operation.to_payload()
        payload_is_valid = isinstance(raw_payload, dict)
        payload = cast(dict[str, Any], raw_payload) if payload_is_valid else {}
        eligibility_data = item.get(ELIGIBILITY_MEDIA_KEY)

        if event_type == "sync_collection" and not is_collection_enabled():
            if metrics_registry is not None:
                metrics_registry.record_collection_policy("queue_drain", "blocked", collection_source())
            queue_mgr.release_claim(item_id)
            continue

        def report(state: str, reason: str = "") -> None:
            if on_result is None:
                return
            event_id = item.get("event_id")
            if not event_id and is_simkl:
                # A recovered write can start before its live activity is attached.
                saved = queue_mgr.get_item(item_id)
                event_id = saved.get("event_id") if saved else None
            if event_id:
                try:
                    on_result(
                        event_id,
                        event_type,
                        item_id,
                        state,
                        queue_mgr.sanitize_error(reason),
                        item.get("retry_count", 0) + 2,
                    )
                except Exception as callback_error:
                    logger.warning(
                        "Could not attach queue result to activity event %s: %s",
                        event_id,
                        queue_mgr.sanitize_error(str(callback_error)),
                    )

        if event_type == "simkl_scrobble_stop" and not _is_live_completion(event_type, eligibility_data):
            reason = "Queued Simkl stop lacks verified completion evidence."
            queue_mgr.mark_failure(item_id, reason, max_retries=1)
            report("failed", reason)
            failed += 1
            continue

        if event_type in DUPLICATE_SENSITIVE_EVENT_TYPES and isinstance(eligibility_data, dict) and settings_manager:
            live_completion = eligibility_data.get("live_completion") is True
            progress = eligibility_data.get("progress")
            completion = CompletionPolicy(settings_manager).decide(
                str(eligibility_data.get("media_type") or "movie"),
                progress,
                progress_source="queued_live_event",
                corroborated_plex_watched=eligibility_data.get("corroborated_plex_watched") is True,
            )
            wire_progress = payload.get("progress")
            unsafe_stop = (
                event_type == "scrobble_stop"
                and isinstance(wire_progress, (float, int))
                and completion.native_stop_would_complete_early(wire_progress)
            )
            if (live_completion and not completion.eligible) or unsafe_stop:
                reason = "Queued live completion is below the current completion threshold; manual review required."
                queue_mgr.mark_failure(item_id, reason, max_retries=1)
                report("failed", reason)
                failed += 1
                continue

        is_household = isinstance(eligibility_data, dict) and eligibility_data.get("household") is True
        raw_username = str(username or "").strip()
        is_primary_target = (not is_household) and (
            is_simkl or is_secondary or not raw_username or raw_username.lower() == "default"
        )

        if not is_primary_target:
            if not is_valid_named_profile(raw_username):
                tracker = "Simkl" if is_simkl else "Trakt"
                reason = f"Queued {tracker} delivery requires a valid named destination profile."
                queue_mgr.mark_failure(item_id, reason, max_retries=1)
                report("failed", reason)
                failed += 1
                continue
            if user_mgr is None:
                tracker = "Simkl" if is_simkl else "Trakt"
                reason = f"Queued {tracker} delivery requires its profile resolver; item remains pending."
                queue_mgr.release_claim(item_id)
                report("queued", reason)
                continue

        client = trakt_client
        active_simkl = simkl_client
        if not is_primary_target:
            assert user_mgr is not None
            try:
                if is_simkl:
                    active_simkl = user_mgr.get_tracker_client(raw_username, "simkl")
                    if active_simkl is simkl_client or _shares_primary_tokens(active_simkl, simkl_client):
                        active_simkl = None
                else:
                    client = user_mgr.get_client(raw_username)
            except (ValueError, OSError):
                reason = "The queued destination's token file could not be opened safely. Review its profile."
                queue_mgr.mark_failure(item_id, reason, max_retries=1)
                report("failed", reason)
                failed += 1
                continue
        if not is_simkl and not is_secondary and not is_primary_target and _shares_primary_tokens(client, trakt_client):
            reason = "Queued Trakt delivery for a named profile cannot target the primary client."
            queue_mgr.mark_failure(item_id, reason, max_retries=1)
            report("failed", reason)
            failed += 1
            continue

        if not payload_is_valid:
            reason = "Queued item payload is malformed; manual review required."
            queue_mgr.mark_failure(item_id, reason, max_retries=1)
            report("failed", reason)
            failed += 1
            continue

        # Recheck global tracker pause immediately before replay. Paused work
        # remains pending so an operator can resume the destination later.
        queued_media = None
        tracker = _SECONDARY_TRACKER_MAP[event_type][0] if is_secondary else ("simkl" if is_simkl else "trakt")
        if eligibility_policy is not None:
            capability_by_event = {
                "scrobble_start": "realtime_playback",
                "scrobble_pause": "realtime_playback",
                "scrobble_stop": "realtime_playback",
                "sync_history": "history",
                "simkl_sync_history": "history",
                "simkl_scrobble_stop": "history",
                "sync_ratings": "ratings",
                "sync_collection": "collection",
                "sync_watchlist": "watchlist",
                "anilist_update_progress": "progress",
                "anilist_update_rating": "ratings",
                "mal_update_progress": "progress",
                "mal_update_rating": "ratings",
                "tmdb_sync_rating": "ratings",
                "tmdb_sync_watchlist": "watchlist",
            }
            capability = capability_by_event.get(event_type, "history")
            simkl_media = payload.get("media") if tracker == "simkl" else None
            queued_media_type = eligibility_data.get("media_type") if isinstance(eligibility_data, dict) else None
            simkl_media_type = simkl_media.get("media_type") if isinstance(simkl_media, dict) else None
            media_type = str(queued_media_type or simkl_media_type or "movie")
            decision = eligibility_policy.destination(tracker, capability, media_type)
            if not decision.eligible:
                if decision.code in {"tracker_paused", "collection_disabled"}:
                    if decision.code == "collection_disabled" and metrics_registry is not None:
                        metrics_registry.record_collection_policy("queue_drain", "blocked", collection_source())
                    queue_mgr.release_claim(item_id)
                    continue
                queue_mgr.mark_failure(item_id, decision.reason, max_retries=1)
                report("failed", decision.reason)
                failed += 1
                continue
            if not isinstance(eligibility_data, dict):
                reason = "Queued item lacks media metadata needed to recheck current filters; manual review required."
                queue_mgr.mark_failure(item_id, reason, max_retries=1)
                report("failed", reason)
                failed += 1
                continue
            from app.plex_parser import ParsedMedia as ParsedQueueMedia

            queued_media = ParsedQueueMedia(
                event="queue.retry",
                username=operation.context.provenance.source_profile or "",
                server_type=operation.context.source.service or "",
                media_type=str(eligibility_data.get("media_type") or media_type),
                title="",
                duration_ms=eligibility_data.get("duration_ms"),
                library_section_title=eligibility_data.get("library_section_title"),
                file_path=eligibility_data.get("file_path"),
            )
            queued_media._requires_filter_evidence = eligibility_data.get("require_filter_evidence") is True
            viewing = capability in {"history", "realtime_playback", "progress"}

            def queued_media_decision() -> EligibilityDecision:
                if eligibility_policy is None:
                    return EligibilityDecision(True, "Allowed", "eligible")
                if viewing:
                    return cast(
                        EligibilityDecision, eligibility_policy.saved_viewing(queued_media, context=operation.context)
                    )
                return cast(EligibilityDecision, eligibility_policy.media(queued_media))

            media_decision = queued_media_decision()
            if not media_decision.eligible:
                queue_mgr.release_claim(item_id)
                report("queued", media_decision.reason)
                continue

        # Keep user-specific work pending until that profile is connected and
        # does not require reauthorization. Otherwise rejected credentials
        # burn retries or trigger repeated OAuth failures.
        if is_simkl:
            wait_reason = None
            if active_simkl is None or not active_simkl.is_enabled():
                wait_reason = "unavailable"
            elif not active_simkl.is_authenticated() or getattr(active_simkl, "_reauth_required", False) is True:
                wait_reason = "authentication required"
            if wait_reason is not None:
                key = ("Simkl", wait_reason)
                delivery_waits[key] = delivery_waits.get(key, 0) + 1
                logger.debug("Queued Simkl event %s is waiting: %s.", item_id, wait_reason)
                queue_mgr.release_claim(item_id)
                continue
        if is_secondary:
            sec_tracker, _ = _SECONDARY_TRACKER_MAP[event_type]
            sec_client = {"anilist": anilist_client, "mal": mal_client, "tmdb": tmdb_client}.get(sec_tracker)
            sec_wait = None
            if sec_client is None or (hasattr(sec_client, "is_enabled") and not sec_client.is_enabled()):
                sec_wait = "unavailable"
            elif not sec_client.is_authenticated() or getattr(sec_client, "_reauth_required", False) is True:
                sec_wait = "authentication required"
            if sec_wait is not None:
                key = (sec_tracker.upper() if sec_tracker == "mal" else sec_tracker.capitalize(), sec_wait)
                delivery_waits[key] = delivery_waits.get(key, 0) + 1
                queue_mgr.release_claim(item_id)
                continue
        if (
            not is_simkl
            and not is_secondary
            and ((user_mgr and not client.is_authenticated()) or getattr(client, "_reauth_required", False) is True)
        ):
            key = ("Trakt", "authentication required")
            delivery_waits[key] = delivery_waits.get(key, 0) + 1
            logger.debug(
                "Queued Trakt event %s (%s) is waiting for authentication or reauthorization.", item_id, event_type
            )
            queue_mgr.release_claim(item_id)
            continue

        paired_state = queue_mgr.paired_trakt_completion_state(item)
        if paired_state == "completed":
            queue_mgr.mark_success(item_id)
            report("skipped", "The paired Trakt operation already completed this watch.")
            continue
        if paired_state == "processing":
            queue_mgr.release_claim(item_id)
            continue
        if paired_state == "uncertain":
            reason = "The paired Trakt operation may already have written this watch. Verify tracker history."
            queue_mgr.mark_failure(item_id, reason, max_retries=1)
            report("failed", reason)
            failed += 1
            continue

        processed += 1
        queue_mgr._active_deliveries += 1
        try:
            res: dict[str, Any] = {}
            if is_simkl:
                assert active_simkl is not None
                media = ParsedMedia.model_validate(payload.get("media") or {})
                if event_type == "simkl_scrobble_stop":
                    if not NATIVE_WATCH_THRESHOLD <= media.progress <= 100:
                        reason = "Queued Simkl stop lacks qualifying playback progress."
                        queue_mgr.mark_failure(item_id, reason, max_retries=1)
                        report("failed", reason)
                        failed += 1
                        continue
                    request = active_simkl.scrobble_stop(media, progress=media.progress)
                else:
                    request = active_simkl.sync_history(media, watched_at=payload.get("watched_at"))
            elif event_type == "anilist_update_progress":
                assert anilist_client is not None
                if "media_id" not in payload or "episode" not in payload:
                    reason = "Queued AniList progress payload is missing required fields."
                    queue_mgr.mark_failure(item_id, reason, max_retries=1)
                    report("failed", reason)
                    failed += 1
                    continue
                request = anilist_client.update_progress(
                    media_id=payload["media_id"],
                    episode=payload["episode"],
                    total_episodes=payload.get("total_episodes"),
                )
            elif event_type == "anilist_update_rating":
                assert anilist_client is not None
                if "media_id" not in payload or "rating" not in payload:
                    reason = "Queued AniList rating payload is missing required fields."
                    queue_mgr.mark_failure(item_id, reason, max_retries=1)
                    report("failed", reason)
                    failed += 1
                    continue
                request = anilist_client.update_rating(
                    media_id=payload["media_id"],
                    rating=float(payload["rating"]),
                )
            elif event_type == "mal_update_progress":
                assert mal_client is not None
                if "anime_id" not in payload or "episode" not in payload:
                    reason = "Queued MyAnimeList progress payload is missing required fields."
                    queue_mgr.mark_failure(item_id, reason, max_retries=1)
                    report("failed", reason)
                    failed += 1
                    continue
                request = mal_client.update_progress(
                    anime_id=payload["anime_id"],
                    episode=payload["episode"],
                    total_episodes=payload.get("total_episodes"),
                )
            elif event_type == "mal_update_rating":
                assert mal_client is not None
                if "anime_id" not in payload or "rating" not in payload:
                    reason = "Queued MyAnimeList rating payload is missing required fields."
                    queue_mgr.mark_failure(item_id, reason, max_retries=1)
                    report("failed", reason)
                    failed += 1
                    continue
                request = mal_client.update_rating(
                    anime_id=payload["anime_id"],
                    rating=payload["rating"],
                )
            elif event_type == "tmdb_sync_rating":
                assert tmdb_client is not None
                if "media_type" not in payload or "tmdb_id" not in payload or "rating" not in payload:
                    reason = "Queued TMDb rating payload is missing required fields."
                    queue_mgr.mark_failure(item_id, reason, max_retries=1)
                    report("failed", reason)
                    failed += 1
                    continue
                request = tmdb_client.sync_rating(
                    media_type=payload["media_type"],
                    tmdb_id=payload["tmdb_id"],
                    rating=payload["rating"],
                )
            elif event_type == "tmdb_sync_watchlist":
                assert tmdb_client is not None
                if "media_type" not in payload or "tmdb_id" not in payload:
                    reason = "Queued TMDb watchlist payload is missing required fields."
                    queue_mgr.mark_failure(item_id, reason, max_retries=1)
                    report("failed", reason)
                    failed += 1
                    continue
                request = tmdb_client.sync_watchlist(
                    media_type=payload["media_type"],
                    tmdb_id=payload["tmdb_id"],
                    watchlist=bool(payload.get("watchlist", True)),
                )
            elif event_type == "scrobble_stop":
                request = client.scrobble_stop(payload)
            elif event_type == "sync_history":
                request = client.sync_history(payload)
            elif event_type == "sync_ratings":
                request = client.sync_ratings(payload)
            elif event_type == "sync_collection":
                request = client.sync_collection(payload)
            elif event_type == "sync_watchlist":
                request = client.sync_watchlist(payload)
            elif event_type == "scrobble_start":
                request = client.scrobble_start(payload)
            elif event_type == "scrobble_pause":
                request = client.scrobble_pause(payload)
            else:
                logger.warning(f"Unknown queued event type: {event_type}")
                reason = f"Unknown event type: {event_type}"
                queue_mgr.mark_failure(item_id, reason, max_retries=1)
                report("failed", reason)
                failed += 1
                continue

            if queued_media is not None:

                def recheck_queue_delivery() -> EligibilityDecision:
                    decision = queued_media_decision()
                    if not decision.eligible:
                        return decision
                    if event_type == "sync_collection" and not is_collection_enabled():
                        return EligibilityDecision(False, "Collection sync is disabled.", "collection_disabled")
                    if eligibility_policy is None:
                        return EligibilityDecision(True, "Allowed", "eligible")
                    return cast(
                        EligibilityDecision,
                        eligibility_policy.destination(tracker, capability, queued_media.media_type),
                    )

                res = await send_with_eligibility(recheck_queue_delivery, request)
            elif event_type == "sync_collection":

                def recheck_collection_delivery() -> EligibilityDecision:
                    if not is_collection_enabled():
                        return EligibilityDecision(False, "Collection sync is disabled.", "collection_disabled")
                    if eligibility_policy is not None:
                        return cast(EligibilityDecision, eligibility_policy.destination("trakt", "collection", "movie"))
                    return EligibilityDecision(True, "Allowed", "eligible")

                res = await send_with_eligibility(recheck_collection_delivery, request)
            else:
                res = await request
            if event_type == "sync_history":
                res = trakt_history_result(res)
            elif event_type == "sync_ratings":
                res = trakt_rating_result(res)
            if res.get("send_blocked") is True:
                if event_type == "sync_collection" and metrics_registry is not None:
                    metrics_registry.record_collection_policy("queue_drain", "blocked", collection_source())
                queue_mgr.release_claim(item_id)
                report("queued", str(res.get("reason") or "Queued delivery is no longer eligible."))
                processed -= 1
                continue
            if event_type == "sync_collection" and metrics_registry is not None:
                metrics_registry.record_collection_policy("queue_drain", "attempted", collection_source())

            outcome = delivery_outcome(res, duplicate_sensitive=event_type in DUPLICATE_SENSITIVE_EVENT_TYPES)
            require_confirmation = (
                isinstance(eligibility_data, dict) and eligibility_data.get("require_item_confirmation") is True
            )
            if require_confirmation and outcome.legacy_state == "success":
                if event_type == "sync_history" and trakt_history_confirmed(res) is not True:
                    reason = "Trakt returned 2xx without confirming the watched item; check history before retrying."
                    queue_mgr.mark_failure(item_id, reason, max_retries=1)
                    report("failed", reason)
                    failed += 1
                    continue
                if event_type == "simkl_sync_history" and not (
                    isinstance(res, dict) and res.get("item_confirmed") is True
                ):
                    reason = "Simkl returned 2xx without confirming the watched item; check history before retrying."
                    queue_mgr.mark_failure(item_id, reason, max_retries=1)
                    report("failed", reason)
                    failed += 1
                    continue
            status = res.get("status")
            error_val = res.get("error")
            if outcome.legacy_state == "failed":
                if event_type == "sync_collection" and metrics_registry is not None:
                    metrics_registry.record_collection_policy("queue_drain", "failed", collection_source())
                reason = str(error_val or res)
                if outcome.retry != RetryDisposition.NONE:
                    if res.get("retry_blocked") and event_type == "sync_collection":
                        queue_mgr.release_claim(item_id)
                        report("queued", str(res.get("retry_blocked")))
                        processed -= 1
                        continue
                    if outcome.retry == RetryDisposition.CONFIRM_HISTORY:
                        logger.warning(
                            "Queued event %s (%s) requires history confirmation: %s",
                            item_id,
                            event_type,
                            queue_mgr.sanitize_error(reason),
                        )
                        reason = "Outcome uncertain after transient tracker failure; retry may duplicate watch history."
                        queue_mgr.mark_failure(item_id, reason, max_retries=1)
                        report("failed", reason)
                        failed += 1
                        break
                    queue_status = queue_mgr.mark_failure(item_id, reason, max_retries=5)
                    report("queued" if queue_status == "pending" else "failed", reason)
                    failed += 1
                    logger.warning(
                        "Queued event %s (%s) returned a temporary error; queue status is %s: %s",
                        item_id,
                        event_type,
                        queue_status,
                        queue_mgr.sanitize_error(reason),
                    )
                    break
                logger.warning(
                    "Queued event %s (%s) returned an error: %s", item_id, event_type, queue_mgr.sanitize_error(reason)
                )
                if event_type in DUPLICATE_SENSITIVE_EVENT_TYPES and is_definite_identity_rejection(res):
                    provider = "Simkl" if event_type in SIMKL_QUEUE_EVENT_TYPES else "Trakt"
                    code_part = f"HTTP {outcome.status_code}: " if outcome.status_code is not None else ""
                    repair_reason = f"{code_part}{provider} did not match the media item. Fix Match required."
                    queue_mgr.mark_identity_repair_required(item_id, repair_reason)
                    report("failed", repair_reason)
                    failed += 1
                    continue
                stored_error = (
                    f"HTTP {outcome.status_code}: {reason}"
                    if outcome.status_code in {401, 403} and _is_live_completion(event_type, eligibility_data)
                    else reason
                )
                queue_mgr.mark_failure(item_id, stored_error, max_retries=1)
                report("failed", reason)
                failed += 1
                continue

            if outcome.legacy_state == "queued":
                report("queued", str(error_val or "Saved for retry."))
                queue_mgr.release_claim(item_id)
                failed += 1
                continue

            # A 409 is an idempotent conflict from Trakt and counts as delivered.
            if not outcome.legacy_state == "success" and status != 409:
                reason = str(error_val or "The tracker did not confirm this operation.")
                queue_mgr.mark_failure(item_id, reason, max_retries=1)
                report("failed", reason)
                failed += 1
                continue
            else:
                # Success or idempotent response.
                queue_mgr.mark_success(item_id)
                report("success")
                succeeded += 1
                if event_type == "sync_collection":
                    if metrics_registry is not None:
                        metrics_registry.record_collection_policy("queue_drain", "succeeded", collection_source())
                    if on_collection_recovered is not None:
                        on_collection_recovered("trakt", "primary" if is_primary_target else raw_username)
                logger.debug("Successfully processed queued event %s (%s)", item_id, event_type)

        except Exception as e:
            logger.error("Error processing queued event %s: %s", item_id, queue_mgr.sanitize_error(str(e)))
            outcome = delivery_outcome(
                duplicate_sensitive=event_type in DUPLICATE_SENSITIVE_EVENT_TYPES, interrupted=True
            )
            if outcome.retry == RetryDisposition.CONFIRM_HISTORY:
                reason = "Outcome uncertain after interrupted tracker delivery; retry may duplicate watch history."
                queue_mgr.mark_failure(item_id, reason, max_retries=1)
                report("failed", reason)
            else:
                reason = str(e)
                queue_status = queue_mgr.mark_failure(item_id, reason)
                report("queued" if queue_status == "pending" else "failed", reason)
            failed += 1
            break
        finally:
            queue_mgr._active_deliveries -= 1

    queue_mgr._log_delivery_waits(delivery_waits)
    if succeeded:
        logger.info("Offline queue delivered %d item(s).", succeeded)
    return {"processed": processed, "succeeded": succeeded, "failed": failed}
