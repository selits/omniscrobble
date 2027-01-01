"""Typed Incognito pause and sticky viewing-decision domain operations."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import secrets
import sqlite3
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.clocks import Clock, resolve_clock
from app.media_identity import positive_number
from app.operations import MediaIdentity, OperationContext, OperationOrigin
from app.plex_parser import ParsedMedia
from app.services.eligibility import is_viewing_observation
from app.services.incognito_store import (
    ALLOWED_CANONICAL_PROVIDERS,
    NONEMPTY_PAUSE_SQL,
    IncognitoStore,
    IncognitoStoreError,
    confirmed_session_key,
)
from app.services.operation_conversion import (
    normalize_iso_timestamp,
    saved_observation_context,
    source_facts_from_media,
)
from app.services.retained_activity import ACTIVITY_SESSION_KEY, LogTimeFilter

PauseScope = Literal["global", "personal"]
ActiveSource = Literal["manual", "schedule"]
MIN_PAUSE_DURATION_MINUTES = 5
MAX_PAUSE_DURATION_MINUTES = 1440
ProtectionCoverage = Literal["complete", "incomplete", "unavailable"]
DecisionState = Literal["allowed", "private", "ambiguous"]
IdentityConfidence = Literal["confirmed", "possible", "unknown"]
IncognitoMediaType = Literal["movie", "episode", "series"]
_ANIME_CATALOG_KEYS = {"anilist": "anilist_id", "mal": "mal_id", "kitsu": "kitsu_id"}
_START_CLOCK_TOLERANCE_SECONDS = 1.0
_MAX_LOG_SESSION_SPAN_SECONDS = 21600.0
_DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")
_CATALOG_PROVIDERS = {"imdb", "tmdb", "tvdb", "trakt", "simkl"} | _ANIME_CATALOG_KEYS.keys()
_TIME_BOUNDED_AMBIGUOUS_REASONS = frozenset(
    {
        "ambiguous_pause_overlap",
        "ambiguous_schedule_overlap",
        "ambiguous_session_during_pause",
        "ambiguous_session_during_schedule",
    }
)
logger = logging.getLogger("omniscrobble.incognito")


@dataclass(frozen=True)
class PlaybackSessionIdentity:
    """Upstream session identity, separate from local owner and media identity."""

    source_service: str
    server_instance_id: str | None = None
    upstream_account_id: str | None = None
    playback_session_id: str | None = None
    player_id: str | None = None
    native_item_id: str | None = None
    upstream_event_id: str | None = None

    @staticmethod
    def _clean(value: str | None) -> str | None:
        normalized = str(value or "").strip()
        if not normalized or len(normalized) > 512 or any(char.isspace() or char in "/\\?#" for char in normalized):
            return None
        return normalized

    def fields(self) -> dict[str, str | None]:
        """Return bounded identity fields without titles, paths, or payloads."""
        source_service = self._clean(self.source_service)
        return {
            "source_service": source_service.lower() if source_service else None,
            "server_instance_id": self._clean(self.server_instance_id),
            "upstream_account_id": self._clean(self.upstream_account_id),
            "playback_session_id": self._clean(self.playback_session_id),
            "player_id": self._clean(self.player_id),
            "native_item_id": self._clean(self.native_item_id),
            "upstream_event_id": self._clean(self.upstream_event_id),
        }

    def key_and_confidence(self) -> tuple[str | None, IdentityConfidence]:
        fields = self.fields()
        service = fields["source_service"]
        server = fields["server_instance_id"]
        account = fields["upstream_account_id"]
        session = fields["playback_session_id"]
        player = fields["player_id"]
        native_item = fields["native_item_id"]
        event = fields["upstream_event_id"]
        if not service or not server or not account:
            return None, "unknown"
        if session:
            return confirmed_session_key(service, server, account, session), "confirmed"
        if event:
            values: tuple[str, ...] = ("event", service, server, account, event)
        elif native_item and player:
            values = ("candidate", service, server, account, player, native_item)
        else:
            return None, "unknown"
        digest = hashlib.sha256("\x1f".join(values).encode("utf-8")).hexdigest()
        return digest, "possible"


@dataclass(frozen=True)
class IncognitoPause:
    pause_id: str
    scope: PauseScope
    owner_id: str | None
    started_at: float
    expires_at: float | None
    resumed_at: float | None
    updated_at: float

    def active_at(self, timestamp: float) -> bool:
        end = (
            min(value for value in (self.resumed_at, self.expires_at) if value is not None)
            if (self.resumed_at is not None or self.expires_at is not None)
            else None
        )
        return self.started_at <= timestamp and (end is None or timestamp < end)


@dataclass(frozen=True)
class ActiveScheduleWindow:
    schedule_id: str
    scope: PauseScope
    owner_id: str | None
    name: str
    timezone: str
    started_at: float
    expires_at: float


def _resolve_local_boundary(day: date, minute_of_day: int, tz: ZoneInfo, *, is_end: bool) -> float:
    """Resolve a local date + minute-of-day to a UTC epoch timestamp safely across DST transitions."""
    hour, minute = divmod(minute_of_day, 60)
    naive = datetime(day.year, day.month, day.day, hour, minute)
    dt0 = naive.replace(tzinfo=tz, fold=0)
    dt1 = naive.replace(tzinfo=tz, fold=1)
    utc0 = dt0.astimezone(timezone.utc)
    utc1 = dt1.astimezone(timezone.utc)
    if utc0 == utc1:
        return utc0.timestamp()
    if utc0 < utc1:
        # Fall-back repeated hour: widen the quiet window fail-closed (earliest start, latest end).
        return utc1.timestamp() if is_end else utc0.timestamp()
    # Spring-forward nonexistent hour: find the exact DST transition instant in [utc1, utc0].
    low = int(utc1.timestamp())
    high = int(utc0.timestamp())
    target_offset = dt1.utcoffset()
    while low < high:
        mid = (low + high) // 2
        if datetime.fromtimestamp(mid, timezone.utc).astimezone(tz).utcoffset() == target_offset:
            high = mid
        else:
            low = mid + 1
    return float(low)


def evaluate_schedule_window(schedule: Mapping[str, Any], now_utc: float) -> ActiveScheduleWindow | None:
    """Return the active window covering now_utc for a schedule row, or None if inactive."""
    if not schedule.get("active"):
        return None
    tz_name = str(schedule["timezone"])
    tz = ZoneInfo(tz_name)
    days_mask = int(schedule["days_mask"])
    start_minute = int(schedule["start_minute"])
    end_minute = int(schedule["end_minute"])
    now_local = datetime.fromtimestamp(now_utc, timezone.utc).astimezone(tz)
    today = now_local.date()
    scope_raw = str(schedule["scope"])
    scope: PauseScope = "personal" if scope_raw == "personal" else "global"
    owner_raw = str(schedule.get("owner_username") or "")
    owner_id: str | None = owner_raw if scope == "personal" else None

    for day in (today - timedelta(days=1), today):
        if (days_mask & (1 << day.weekday())) == 0:
            continue
        end_day = day + timedelta(days=1) if end_minute < start_minute else day
        start_utc = _resolve_local_boundary(day, start_minute, tz, is_end=False)
        end_utc = _resolve_local_boundary(end_day, end_minute, tz, is_end=True)
        if start_utc <= now_utc < end_utc:
            return ActiveScheduleWindow(
                schedule_id=str(schedule["schedule_id"]),
                scope=scope,
                owner_id=owner_id,
                name=str(schedule["name"]),
                timezone=tz_name,
                started_at=start_utc,
                expires_at=end_utc,
            )
    return None


def schedule_overlaps_interval(
    schedule: Mapping[str, Any],
    start_utc: float,
    end_utc: float | None,
    *,
    fallback_now: float,
) -> ActiveScheduleWindow | None:
    """Return the first active window overlapping [start_utc, end_utc) (or open to fallback_now)."""
    if not schedule.get("active"):
        return None
    tz_name = str(schedule["timezone"])
    tz = ZoneInfo(tz_name)
    days_mask = int(schedule["days_mask"])
    start_minute = int(schedule["start_minute"])
    end_minute = int(schedule["end_minute"])
    upper = end_utc if end_utc is not None else max(start_utc, fallback_now)
    if upper < start_utc:
        upper = start_utc
    start_day = datetime.fromtimestamp(start_utc, timezone.utc).astimezone(tz).date() - timedelta(days=1)
    end_day_limit = datetime.fromtimestamp(upper, timezone.utc).astimezone(tz).date()
    max_day = min(end_day_limit, start_day + timedelta(days=8))
    scope_raw = str(schedule["scope"])
    scope: PauseScope = "personal" if scope_raw == "personal" else "global"
    owner_raw = str(schedule.get("owner_username") or "")
    owner_id: str | None = owner_raw if scope == "personal" else None

    day = start_day
    while day <= max_day:
        if (days_mask & (1 << day.weekday())) != 0:
            win_end_day = day + timedelta(days=1) if end_minute < start_minute else day
            win_start = _resolve_local_boundary(day, start_minute, tz, is_end=False)
            win_end = _resolve_local_boundary(win_end_day, end_minute, tz, is_end=True)
            if end_utc is None:
                overlaps = (
                    (start_utc < win_end and win_start <= upper)
                    if upper > start_utc
                    else (win_start <= start_utc < win_end)
                )
            else:
                overlaps = IncognitoManager._overlaps(start_utc, end_utc, win_start, win_end)
            if overlaps:
                return ActiveScheduleWindow(
                    schedule_id=str(schedule["schedule_id"]),
                    scope=scope,
                    owner_id=owner_id,
                    name=str(schedule["name"]),
                    timezone=tz_name,
                    started_at=win_start,
                    expires_at=win_end,
                )
        day += timedelta(days=1)
    return None


@dataclass(frozen=True)
class IncognitoStatus:
    coverage: ProtectionCoverage
    pause: IncognitoPause | None = None
    unattributed_hold: bool = False
    personal_pause: IncognitoPause | None = None
    active_schedule: ActiveScheduleWindow | None = None
    personal_schedule: ActiveScheduleWindow | None = None
    active_rule_count: int = 0

    @property
    def viewing_held(self) -> bool:
        return self.coverage != "complete" or bool(
            self.pause
            or self.personal_pause
            or self.active_schedule
            or self.personal_schedule
            or self.unattributed_hold
        )

    @property
    def global_active_source(self) -> ActiveSource | None:
        if self.pause is not None:
            return "manual"
        if self.active_schedule is not None:
            return "schedule"
        return None

    @property
    def personal_active_source(self) -> ActiveSource | None:
        if self.personal_pause is not None:
            return "manual"
        if self.personal_schedule is not None:
            return "schedule"
        return None


@dataclass(frozen=True)
class IncognitoSessionDecision:
    decision_id: str
    identity: PlaybackSessionIdentity
    owner_id: str | None
    identity_confidence: IdentityConfidence
    media_type: str | None
    canonical_ids: tuple[tuple[str, str], ...]
    season_number: int | None
    episode_number: int | None
    started_at: float | None
    ended_at: float | None
    decision: DecisionState
    reason_code: str
    source_event_ids: tuple[str, ...]
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class IncognitoExclusion:
    """Minimal historical protection evidence for one viewing decision."""

    owner_id: str | None
    source_service: str
    server_instance_id: str | None
    upstream_account_id: str | None
    playback_session_id: str | None
    player_id: str | None
    identity_confidence: IdentityConfidence
    media_type: str | None
    canonical_ids: tuple[tuple[str, str], ...]
    season_number: int | None
    episode_number: int | None
    started_at: float | None
    ended_at: float | None
    reason_code: str


@dataclass(frozen=True)
class IncognitoRule:
    """Typed V2 media rule shape; I1 does not create persistent rules."""

    rule_id: str
    scope: PauseScope
    owner_id: str | None
    media_type: IncognitoMediaType
    canonical_ids: tuple[tuple[str, str], ...]
    season_number: int | None
    episode_number: int | None
    created_at: float
    removed_at: float | None = None


class IncognitoManager:
    """Persist UTC pause intervals and conservative, sticky session decisions."""

    def __init__(
        self,
        store: IncognitoStore,
        *,
        clock: Clock | None = None,
        owner_resolver: Callable[[str, str, str], str | None] | None = None,
    ):
        self.store = store
        self._clock = resolve_clock(clock)
        self._owner_resolver = owner_resolver

    def _owner_for_context(self, context: OperationContext) -> str | None:
        source = context.playback.source if context.playback is not None else context.source
        return self._resolve_owner(source.service, source.instance, source.account)

    def _resolve_owner(self, service: str | None, instance: str | None, account: str | None) -> str | None:
        if self._owner_resolver is None or not service or not instance or not account:
            return None
        try:
            return self._owner_resolver(service, instance, account)
        except Exception:
            # An uncertain account link must never relax an active personal hold.
            return None

    @staticmethod
    def _timestamp(value: float | None, name: str) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (float, int)):
            raise ValueError(f"{name} must be a numeric UTC timestamp.")
        result = float(value)
        if not math.isfinite(result) or result < 0:
            raise ValueError(f"{name} must be a finite, non-negative UTC timestamp.")
        return result

    @staticmethod
    def _scope(scope: PauseScope, owner_id: str | None) -> str | None:
        if scope == "global":
            if owner_id is not None:
                raise ValueError("Global pauses cannot have an owner ID.")
            return None
        if scope == "personal":
            owner = str(owner_id or "").strip()
            if not owner or len(owner) > 256:
                raise ValueError("Personal pauses require a bounded stable owner ID.")
            return owner
        raise ValueError("Pause scope must be global or personal.")

    @staticmethod
    def _pause(row: sqlite3.Row) -> IncognitoPause:
        return IncognitoPause(
            pause_id=row["pause_id"],
            scope=row["scope"],
            owner_id=row["owner_id"],
            started_at=float(row["started_at"]),
            expires_at=float(row["expires_at"]) if row["expires_at"] is not None else None,
            resumed_at=float(row["resumed_at"]) if row["resumed_at"] is not None else None,
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _decision(row: sqlite3.Row) -> IncognitoSessionDecision:
        fields = PlaybackSessionIdentity(
            source_service=row["source_service"],
            server_instance_id=row["server_instance_id"],
            upstream_account_id=row["upstream_account_id"],
            playback_session_id=row["playback_session_id"],
            player_id=row["player_id"],
            native_item_id=row["native_item_id"],
            upstream_event_id=row["upstream_event_id"],
        )
        return IncognitoSessionDecision(
            decision_id=row["decision_id"],
            identity=fields,
            owner_id=row["owner_id"],
            identity_confidence=row["identity_confidence"],
            media_type=row["media_type"],
            canonical_ids=tuple(sorted((str(k), str(v)) for k, v in json.loads(row["canonical_ids"]).items())),
            season_number=row["season_number"],
            episode_number=row["episode_number"],
            started_at=float(row["started_at"]) if row["started_at"] is not None else None,
            ended_at=float(row["ended_at"]) if row["ended_at"] is not None else None,
            decision=row["decision"],
            reason_code=row["reason_code"],
            source_event_ids=tuple(json.loads(row["source_event_ids"])),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _pause_end(row: sqlite3.Row) -> float | None:
        values = [value for value in (row["expires_at"], row["resumed_at"]) if value is not None]
        return min(float(value) for value in values) if values else None

    @staticmethod
    def _overlaps(start: float, end: float | None, pause_start: float, pause_end: float | None) -> bool:
        return (pause_end is None or start < pause_end) and (end is None or pause_start < end)

    def _applicable_pause_rows(self, connection: sqlite3.Connection, owner_id: str | None) -> list[sqlite3.Row]:
        rows: list[sqlite3.Row] = connection.execute(
            f"SELECT * FROM pauses AS pause WHERE {NONEMPTY_PAUSE_SQL} ORDER BY started_at, pause_id"
        ).fetchall()
        personal_pauses_exist = owner_id is None and any(row["scope"] == "personal" for row in rows)
        if personal_pauses_exist:
            # Without a verified owner binding we cannot safely rule out that a
            # personal pause belongs to this viewing.
            return rows
        return [
            row
            for row in rows
            if row["scope"] == "global" or (row["scope"] == "personal" and row["owner_id"] == owner_id)
        ]

    @staticmethod
    def _applicable_schedule_rows(connection: sqlite3.Connection, owner_id: str | None) -> list[sqlite3.Row]:
        rows: list[sqlite3.Row] = connection.execute(
            "SELECT * FROM pause_schedules WHERE active=1 ORDER BY created_at, schedule_id"
        ).fetchall()
        if owner_id is None:
            if any(row["scope"] == "personal" for row in rows):
                return rows
            return [row for row in rows if row["scope"] == "global"]
        owner_key = owner_id.strip().lower()
        return [
            row
            for row in rows
            if row["scope"] == "global" or (row["scope"] == "personal" and row["owner_username"] == owner_key)
        ]

    @staticmethod
    def _applicable_exclusion_rules(connection: sqlite3.Connection, owner_id: str | None) -> list[sqlite3.Row]:
        rows: list[sqlite3.Row] = connection.execute(
            "SELECT * FROM exclusion_rules WHERE active=1 ORDER BY created_at, rule_id"
        ).fetchall()
        if owner_id is None:
            if any(row["scope"] == "personal" for row in rows):
                return rows
            return [row for row in rows if row["scope"] == "global"]
        owner_key = owner_id.strip().lower()
        return [
            row
            for row in rows
            if row["scope"] == "global" or (row["scope"] == "personal" and row["owner_username"] == owner_key)
        ]

    @staticmethod
    def _extract_rule_id_pairs(
        raw: Mapping[str, Any] | Iterable[Any] | None,
    ) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        item_pairs: set[tuple[str, str]] = set()
        series_pairs: set[tuple[str, str]] = set()
        if raw is None:
            return item_pairs, series_pairs
        entries: Iterable[tuple[object, object]]
        if isinstance(raw, Mapping):
            entries = raw.items()
        elif isinstance(raw, (list, tuple, set, frozenset)):
            entries = ((getattr(item, "provider", None), getattr(item, "value", None)) for item in raw)
        else:
            return item_pairs, series_pairs
        for raw_key, raw_value in entries:
            if not isinstance(raw_key, str) or raw_value is None or isinstance(raw_value, bool):
                continue
            value = str(raw_value) if isinstance(raw_value, int) else str(raw_value).strip()
            if not value:
                continue
            key = raw_key.strip().lower()
            if key.startswith("series:"):
                provider = key.removeprefix("series:")
                if provider in ALLOWED_CANONICAL_PROVIDERS:
                    series_pairs.add((provider, value))
            elif key in ALLOWED_CANONICAL_PROVIDERS:
                item_pairs.add((key, value))
        return item_pairs, series_pairs

    @classmethod
    def _extract_media_rule_inputs(
        cls, media: object
    ) -> tuple[str, set[tuple[str, str]], set[tuple[str, str]], int | None, int | None]:
        media_kind = cls._saved_media_type(getattr(media, "media_type", None))
        item_pairs, ids_series_pairs = cls._extract_rule_id_pairs(getattr(media, "ids", ()))
        raw_series = getattr(media, "series_ids", None) or getattr(media, "show_ids", ())
        extra_series_item, extra_series_prefixed = cls._extract_rule_id_pairs(raw_series)
        series_pairs = ids_series_pairs | extra_series_item | extra_series_prefixed
        if media_kind == "episode" and not series_pairs and getattr(media, "ids_scope", None) == "show":
            series_pairs = set(item_pairs)
        season_raw = getattr(media, "season", None)
        episode_raw = getattr(media, "episode", None)
        season = season_raw if isinstance(season_raw, int) and not isinstance(season_raw, bool) else None
        episode = episode_raw if isinstance(episode_raw, int) and not isinstance(episode_raw, bool) else None
        return media_kind, item_pairs, series_pairs, season, episode

    @classmethod
    def _match_exclusion_rule_rows(
        cls,
        rows: Iterable[sqlite3.Row],
        media_kind: str | None,
        item_pairs: set[tuple[str, str]],
        series_pairs: set[tuple[str, str]],
        season: int | None,
        episode: int | None,
    ) -> sqlite3.Row | None:
        kind = cls._saved_media_type(media_kind)
        if kind not in {"movie", "series", "episode"}:
            return None
        for row in rows:
            try:
                rule_ids = json.loads(row["canonical_ids_json"])
            except (TypeError, ValueError):
                return row
            if not isinstance(rule_ids, dict):
                return row
            rule_pairs = {
                (str(k).strip().lower(), str(v).strip())
                for k, v in rule_ids.items()
                if str(k).strip().lower() in ALLOWED_CANONICAL_PROVIDERS and str(v).strip()
            }
            if not rule_pairs:
                return row
            rule_kind = row["media_kind"]
            if rule_kind == "movie":
                if kind == "movie" and (item_pairs & rule_pairs):
                    return row
            elif rule_kind == "series":
                if (kind == "series" and ((item_pairs | series_pairs) & rule_pairs)) or (
                    kind == "episode" and (series_pairs & rule_pairs)
                ):
                    return row
            elif rule_kind == "episode":
                if (
                    kind == "episode"
                    and season is not None
                    and episode is not None
                    and row["season"] == season
                    and row["episode"] == episode
                    and ((item_pairs | series_pairs) & rule_pairs)
                ):
                    return row
        return None

    def _matching_exclusion_rule_in_conn(
        self, connection: sqlite3.Connection, media: object, owner_id: str | None
    ) -> sqlite3.Row | None:
        if media is None:
            return None
        media_kind, item_pairs, series_pairs, season, episode = self._extract_media_rule_inputs(media)
        if not item_pairs and not series_pairs:
            return None
        rows = self._applicable_exclusion_rules(connection, owner_id)
        return self._match_exclusion_rule_rows(rows, media_kind, item_pairs, series_pairs, season, episode)

    def matching_exclusion_rule(
        self,
        canonical_ids: Mapping[str, Any] | Iterable[Any],
        media_kind: str | None,
        season: int | None = None,
        episode: int | None = None,
        owner_id: str | None = None,
        *,
        series_ids: Mapping[str, Any] | Iterable[Any] | None = None,
    ) -> dict[str, Any] | None:
        """Return the first active exclusion rule matching the given canonical IDs and scope."""
        item_pairs, ids_series_pairs = self._extract_rule_id_pairs(canonical_ids)
        extra_series_item, extra_series_prefixed = self._extract_rule_id_pairs(series_ids)
        series_pairs = ids_series_pairs | extra_series_item | extra_series_prefixed
        if not item_pairs and not series_pairs:
            return None
        with self.store.read_transaction() as connection:
            rows = self._applicable_exclusion_rules(connection, owner_id)
            matched = self._match_exclusion_rule_rows(rows, media_kind, item_pairs, series_pairs, season, episode)
        if matched is None:
            return None
        data = dict(matched)
        try:
            parsed_ids = json.loads(data["canonical_ids_json"])
            data["canonical_ids"] = parsed_ids if isinstance(parsed_ids, dict) else {}
        except (TypeError, ValueError):
            data["canonical_ids"] = {}
        data["active"] = bool(data["active"])
        return data

    def activate_pause(
        self,
        scope: PauseScope,
        owner_id: str | None = None,
        *,
        duration_seconds: float | None = None,
    ) -> IncognitoPause:
        """Start a new pause and mark already active matching sessions sticky."""
        owner = self._scope(scope, owner_id)
        if duration_seconds is not None and (
            isinstance(duration_seconds, bool) or not isinstance(duration_seconds, (float, int))
        ):
            raise ValueError("Pause duration must be a finite positive number of seconds.")
        duration = None if duration_seconds is None else float(duration_seconds)
        if duration is not None and (not math.isfinite(duration) or duration <= 0):
            raise ValueError("Pause duration must be a finite positive number of seconds.")
        pause_id = secrets.token_urlsafe(18)
        with self.store.transaction() as connection:
            now = self._timestamp(self._clock(), "current time")
            assert now is not None
            expires_at = now + duration if duration is not None else None
            if expires_at is not None and not math.isfinite(expires_at):
                raise ValueError("Pause expiry must be a finite UTC timestamp.")
            pauses = connection.execute("SELECT * FROM pauses WHERE resumed_at IS NULL ORDER BY started_at").fetchall()
            for previous in pauses:
                matches = previous["scope"] == scope and previous["owner_id"] == owner
                previous_end = self._pause_end(previous)
                if matches and (previous_end is None or now < previous_end):
                    connection.execute(
                        "UPDATE pauses SET resumed_at=?, updated_at=? WHERE pause_id=?",
                        (now, now, previous["pause_id"]),
                    )
            connection.execute(
                """INSERT INTO pauses
                   (pause_id, scope, owner_id, started_at, expires_at, resumed_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, NULL, ?)""",
                (pause_id, scope, owner, now, expires_at, now),
            )
            candidates = connection.execute(
                "SELECT * FROM session_decisions WHERE decision IN ('allowed', 'ambiguous')"
            ).fetchall()
            for candidate in candidates:
                applies = (
                    candidate["owner_id"] == owner or candidate["owner_id"] is None if scope == "personal" else True
                )
                if not applies and self._owner_resolver is not None:
                    current_owner = self._resolve_owner(
                        candidate["source_service"], candidate["server_instance_id"], candidate["upstream_account_id"]
                    )
                    applies = current_owner is None or current_owner == owner
                if not applies:
                    continue
                if candidate["ended_at"] is not None:
                    ended = float(candidate["ended_at"])
                    scoped_item = (
                        candidate["identity_confidence"] in {"confirmed", "possible"}
                        and candidate["native_item_id"] is not None
                    )
                    if ended < now or (ended == now and (candidate["started_at"] is not None or scoped_item)):
                        continue
                state: DecisionState = (
                    "private"
                    if candidate["identity_confidence"] == "confirmed" and candidate["started_at"] is not None
                    else "ambiguous"
                )
                reason = "pause_activated_during_session" if state == "private" else "ambiguous_session_during_pause"
                connection.execute(
                    "UPDATE session_decisions SET decision=?, reason_code=?, updated_at=? WHERE decision_id=?",
                    (state, reason, now, candidate["decision_id"]),
                )
        return IncognitoPause(pause_id, scope, owner, now, expires_at, None, now)

    def resume_pause(self, scope: PauseScope, owner_id: str | None = None) -> bool:
        """Close matching pauses at now while preserving expired intervals."""
        owner = self._scope(scope, owner_id)
        with self.store.transaction() as connection:
            now = self._timestamp(self._clock(), "current time")
            assert now is not None
            rows = connection.execute("SELECT * FROM pauses WHERE resumed_at IS NULL").fetchall()
            active = [
                row
                for row in rows
                if row["scope"] == scope and row["owner_id"] == owner and self._pause(row).active_at(now)
            ]
            for row in active:
                connection.execute(
                    "UPDATE pauses SET resumed_at=?, updated_at=? WHERE pause_id=?",
                    (now, now, row["pause_id"]),
                )
        return bool(active)

    def active_pauses(self, owner_id: str | None = None) -> tuple[IncognitoPause, ...]:
        now = self._timestamp(self._clock(), "current time")
        assert now is not None
        with self.store.read_transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM pauses WHERE scope='global' OR (scope='personal' AND owner_id=?) ORDER BY started_at",
                (owner_id,),
            ).fetchall()
            return tuple(self._pause(row) for row in rows if self._pause(row).active_at(now))

    def active_schedule_window(
        self,
        now_utc: float | None = None,
        *,
        scope: PauseScope = "global",
        owner_id: str | None = None,
    ) -> ActiveScheduleWindow | None:
        """Return the active recurring pause schedule window with the latest expiry for the given scope."""
        normalized_owner = self._scope(scope, owner_id)
        ts = self._timestamp(self._clock() if now_utc is None else now_utc, "current time")
        assert ts is not None
        owner_key = "" if normalized_owner is None else normalized_owner.strip().lower()
        with self.store.read_transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM pause_schedules WHERE active=1 AND scope=? AND owner_username=?",
                (scope, owner_key),
            ).fetchall()
        best: ActiveScheduleWindow | None = None
        for row in rows:
            window = evaluate_schedule_window(dict(row), ts)
            if window is not None and (best is None or window.expires_at > best.expires_at):
                best = window
        return best

    def global_status(self) -> IncognitoStatus:
        """Report global pause and restore coverage from the same committed snapshot."""
        return self._status()

    def personal_status(self, owner_id: str) -> IncognitoStatus:
        """Read coverage, the global pause, and this owner's pause together."""
        return self._status(self._scope("personal", owner_id))

    def _status(self, owner_id: str | None = None) -> IncognitoStatus:
        try:
            now = self._clock()
            with self.store.read_transaction() as connection:
                row = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
                if row is None or row["value"] not in {"complete", "incomplete"}:
                    return IncognitoStatus("unavailable")
                connection.execute("SELECT 1 FROM session_decisions LIMIT 1").fetchone()
                pause = None
                personal_pause = None
                unattributed_hold = False
                for pause_row in connection.execute("SELECT * FROM pauses ORDER BY started_at, pause_id"):
                    candidate = self._pause(pause_row)
                    if not candidate.active_at(now):
                        continue
                    if candidate.scope == "global" and pause is None:
                        pause = candidate
                    elif candidate.scope == "personal":
                        if owner_id is None:
                            unattributed_hold = True
                        elif candidate.owner_id == owner_id:
                            personal_pause = candidate
                active_schedule: ActiveScheduleWindow | None = None
                personal_schedule: ActiveScheduleWindow | None = None
                owner_key = owner_id.strip().lower() if owner_id is not None else None
                for sched_row in connection.execute("SELECT * FROM pause_schedules WHERE active=1"):
                    window = evaluate_schedule_window(dict(sched_row), now)
                    if window is None:
                        continue
                    if window.scope == "global":
                        if active_schedule is None or window.expires_at > active_schedule.expires_at:
                            active_schedule = window
                    elif window.scope == "personal":
                        if owner_key is None:
                            unattributed_hold = True
                        elif window.owner_id == owner_key and (
                            personal_schedule is None or window.expires_at > personal_schedule.expires_at
                        ):
                            personal_schedule = window
                if owner_key is None:
                    rule_count_row = connection.execute(
                        "SELECT COUNT(*) FROM exclusion_rules WHERE scope='global' AND active=1"
                    ).fetchone()
                else:
                    rule_count_row = connection.execute(
                        "SELECT COUNT(*) FROM exclusion_rules WHERE scope='personal' AND owner_username=? AND active=1",
                        (owner_key,),
                    ).fetchone()
                active_rule_count = int(rule_count_row[0]) if rule_count_row is not None else 0
                for selected in (pause, personal_pause):
                    if selected is not None:
                        datetime.fromtimestamp(selected.started_at, timezone.utc)
                        if selected.expires_at is not None:
                            datetime.fromtimestamp(selected.expires_at, timezone.utc)
                return IncognitoStatus(
                    coverage=row["value"],
                    pause=pause,
                    unattributed_hold=unattributed_hold,
                    personal_pause=personal_pause,
                    active_schedule=active_schedule,
                    personal_schedule=personal_schedule,
                    active_rule_count=active_rule_count,
                )
        except (
            IncognitoStoreError,
            OSError,
            sqlite3.Error,
            OverflowError,
            TypeError,
            ValueError,
            ZoneInfoNotFoundError,
        ):
            return IncognitoStatus("unavailable")

    def next_pause_expiry(self) -> float | None:
        """Return the earliest future UTC expiry among currently active timed pauses and schedules."""
        try:
            now = self._timestamp(self._clock(), "current time")
            assert now is not None
            with self.store.read_transaction() as connection:
                expiries = [
                    pause.expires_at
                    for row in connection.execute("SELECT * FROM pauses WHERE expires_at IS NOT NULL")
                    if (pause := self._pause(row)).active_at(now) and pause.expires_at is not None
                ]
                for sched_row in connection.execute("SELECT * FROM pause_schedules WHERE active=1"):
                    window = evaluate_schedule_window(dict(sched_row), now)
                    if window is not None:
                        expiries.append(window.expires_at)
            return min(expiries) if expiries else None
        except (
            IncognitoStoreError,
            OSError,
            sqlite3.Error,
            OverflowError,
            TypeError,
            ValueError,
            ZoneInfoNotFoundError,
        ):
            return None

    def decide_viewing(
        self,
        identity: PlaybackSessionIdentity,
        *,
        owner_id: str | None,
        started_at: float | None,
        ended_at: float | None = None,
        media_type: str | None = None,
        canonical_ids: dict[str, str | int] | None = None,
        season_number: int | None = None,
        episode_number: int | None = None,
        source_event_ids: tuple[str, ...] = (),
        identity_key_override: str | None = None,
        explicit_start: bool = False,
        explicit_end: float | None = None,
        observed_start: MediaIdentity | None = None,
    ) -> IncognitoSessionDecision:
        """Persist an allow/private/ambiguous result before callers may dispatch."""
        start = self._timestamp(started_at, "session start")
        end = self._timestamp(ended_at, "session end")
        now = self._timestamp(self._clock(), "current time")
        assert now is not None
        if start is not None and end is not None and end < start:
            raise ValueError("Session end cannot precede session start.")
        owner = str(owner_id).strip() if owner_id is not None and str(owner_id).strip() else None
        if owner is not None and len(owner) > 256:
            raise ValueError("Owner ID must be at most 256 characters.")
        key, confidence = identity.key_and_confidence()
        if key is None and identity_key_override:
            if not re.fullmatch(r"[0-9a-f]{64}", identity_key_override):
                raise ValueError("Fallback decision identity must be a SHA-256 digest.")
            key = identity_key_override
        fields = identity.fields()
        canonical = {
            provider: value
            for key_name, raw_value in (canonical_ids or {}).items()
            if (provider := str(key_name).strip().lower()).removeprefix("series:") in _CATALOG_PROVIDERS
            and re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", value := str(raw_value).strip())
        }
        if media_type is not None:
            media_type = str(media_type).strip().lower()[:32] or None
            if media_type not in {"movie", "episode", "series"}:
                raise ValueError("Media type must be movie, episode, or series.")
        for coordinate in (season_number, episode_number):
            if coordinate is not None and (
                isinstance(coordinate, bool) or not isinstance(coordinate, int) or coordinate < 0
            ):
                raise ValueError("Episode coordinates must be non-negative integers.")
        event_ids = tuple(
            dict.fromkeys(
                str(value).strip()[:256]
                for value in source_event_ids[:16]
                if re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", str(value).strip())
            )
        )
        decision_id = secrets.token_urlsafe(18)
        with self.store.transaction() as connection:
            coverage = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
            coverage_complete = bool(coverage and coverage["value"] == "complete")
            rule_item_pairs, rule_series_pairs = self._extract_rule_id_pairs(canonical)
            if observed_start is not None:
                obs_item, obs_series = self._extract_rule_id_pairs(observed_start.ids)
                obs_extra, obs_extra_prefixed = self._extract_rule_id_pairs(observed_start.series_ids)
                rule_item_pairs |= obs_item
                rule_series_pairs |= obs_series | obs_extra | obs_extra_prefixed
            matched_rule = (
                self._match_exclusion_rule_rows(
                    self._applicable_exclusion_rules(connection, owner),
                    media_type,
                    rule_item_pairs,
                    rule_series_pairs,
                    season_number,
                    episode_number,
                )
                if coverage_complete and (rule_item_pairs or rule_series_pairs)
                else None
            )
            schedules = self._applicable_schedule_rows(connection, owner) if coverage_complete else []
            if key:
                key, existing = self._lookup_decision(connection, identity, key)
                if existing:
                    if existing["decision"] == "allowed" and self._unverified_reused_session_item(
                        connection, identity, existing
                    ):
                        return replace(
                            self._decision(existing), decision="ambiguous", reason_code="unverified_session_item"
                        )
                    if existing["decision"] == "allowed" and existing["identity_confidence"] == "possible":
                        updated = self._update_possible_allowed_decision(
                            connection,
                            existing,
                            decision_id=decision_id,
                            owner=owner,
                            start=start,
                            end=end,
                            now=now,
                            coverage_complete=coverage_complete,
                            same_item=(
                                fields["native_item_id"] is not None
                                and fields["native_item_id"] == existing["native_item_id"]
                            ),
                            observed_start=observed_start,
                            canonical=canonical,
                            schedules=schedules,
                            matched_rule=matched_rule,
                        )
                        return self._decision(updated)
                    if (
                        existing["decision"] == "allowed"
                        and existing["identity_confidence"] == "confirmed"
                        and existing["ended_at"] is not None
                    ):
                        previous_end = float(existing["ended_at"])
                        reused_start = (start is not None and start >= previous_end) or (
                            explicit_start and start is None
                        )
                        explicit_stop_end = self._timestamp(explicit_end, "explicit session end")
                        later_stop_across_pause = (
                            not reused_start
                            and start is None
                            and explicit_stop_end is not None
                            and explicit_stop_end > previous_end
                            and (
                                not coverage_complete
                                or any(
                                    float(row["started_at"]) <= explicit_stop_end
                                    and ((pause_end := self._pause_end(row)) is None or pause_end > previous_end)
                                    for row in self._applicable_pause_rows(connection, owner)
                                )
                                or any(
                                    schedule_overlaps_interval(
                                        dict(sched), previous_end, explicit_stop_end, fallback_now=now
                                    )
                                    is not None
                                    for sched in schedules
                                )
                            )
                        )
                        if reused_start or later_stop_across_pause:
                            updated = self._reopen_closed_confirmed_decision(
                                connection,
                                existing,
                                decision_id=decision_id,
                                owner=owner,
                                start=start,
                                end=end,
                                explicit_end=explicit_stop_end,
                                now=now,
                                coverage_complete=coverage_complete,
                                observed_start=observed_start,
                                canonical=canonical,
                                schedules=schedules,
                                matched_rule=matched_rule,
                            )
                            return self._decision(updated)
                    hold_reason = None
                    hold_state: DecisionState = "ambiguous"
                    if existing["decision"] == "allowed":
                        if not coverage_complete:
                            hold_reason = "restore_coverage_incomplete"
                        elif matched_rule is not None:
                            uncertain_rule = owner is None and matched_rule["scope"] == "personal"
                            merged_canonical = self._merged_canonical_json(existing["canonical_ids"], canonical)
                            connection.execute(
                                """UPDATE session_decisions
                                   SET canonical_ids=?, decision=?, reason_code=?, updated_at=? WHERE decision_id=?""",
                                (
                                    merged_canonical,
                                    "ambiguous" if uncertain_rule else "private",
                                    "ambiguous_exclusion_rule_match" if uncertain_rule else "exclusion_rule_match",
                                    now,
                                    existing["decision_id"],
                                ),
                            )
                            existing = connection.execute(
                                "SELECT * FROM session_decisions WHERE decision_id=?", (existing["decision_id"],)
                            ).fetchone()
                            return self._decision(existing)
                        elif owner != existing["owner_id"] and self._owner_resolver is not None:
                            existing_start = (
                                existing["created_at"]
                                if existing["reason_code"] == "observed_live_start"
                                else existing["started_at"]
                            )
                            existing_end = existing["ended_at"]
                            if any(
                                (
                                    existing_start is None
                                    or (pause_end := self._pause_end(row)) is None
                                    or existing_start < pause_end
                                )
                                and (existing_end is None or row["started_at"] < existing_end)
                                for row in self._applicable_pause_rows(connection, owner)
                            ) or (
                                existing_start is not None
                                and any(
                                    schedule_overlaps_interval(
                                        dict(sched), float(existing_start), existing_end, fallback_now=now
                                    )
                                    is not None
                                    for sched in schedules
                                )
                            ):
                                hold_reason = "owner_binding_pause_overlap"
                        elif existing["ended_at"] is None and schedules:
                            existing_start = (
                                existing["created_at"]
                                if existing["reason_code"] == "observed_live_start"
                                else existing["started_at"]
                            )
                            overlapping_scheds = [
                                w
                                for sched in schedules
                                if (
                                    w := (
                                        schedule_overlaps_interval(
                                            dict(sched), float(existing_start), None, fallback_now=now
                                        )
                                        if existing_start is not None
                                        else evaluate_schedule_window(dict(sched), now)
                                    )
                                )
                                is not None
                            ]
                            if overlapping_scheds:
                                uncertain_sched = owner is None and any(
                                    w.scope == "personal" for w in overlapping_scheds
                                )
                                if existing["identity_confidence"] == "confirmed" and not uncertain_sched:
                                    hold_state = "private"
                                    hold_reason = "schedule_activated_during_session"
                                else:
                                    hold_state = "ambiguous"
                                    hold_reason = "ambiguous_session_during_schedule"
                    same_item = (
                        fields["native_item_id"] is not None and fields["native_item_id"] == existing["native_item_id"]
                    )
                    closes_session = (
                        end is not None
                        and existing["ended_at"] is None
                        and confidence == "confirmed"
                        and same_item
                        and (existing["started_at"] is None or end >= existing["started_at"])
                    )
                    if hold_reason or closes_session:
                        connection.execute(
                            """UPDATE session_decisions
                               SET decision=?, reason_code=?, ended_at=?, updated_at=? WHERE decision_id=?""",
                            (
                                hold_state if hold_reason else existing["decision"],
                                hold_reason or existing["reason_code"],
                                end if closes_session else existing["ended_at"],
                                now,
                                existing["decision_id"],
                            ),
                        )
                        existing = connection.execute(
                            "SELECT * FROM session_decisions WHERE decision_id=?", (existing["decision_id"],)
                        ).fetchone()
                    return self._decision(existing)
            pauses = self._applicable_pause_rows(connection, owner) if coverage_complete else []
            relevant_pauses = []
            relevant_schedules: list[ActiveScheduleWindow] = []
            uncertain_overlap = False
            fresh_start = False
            if not coverage_complete:
                state: DecisionState = "ambiguous"
                reason = "restore_coverage_incomplete"
            elif matched_rule is not None:
                uncertain_rule = owner is None and matched_rule["scope"] == "personal"
                state = "ambiguous" if uncertain_rule else "private"
                reason = "ambiguous_exclusion_rule_match" if uncertain_rule else "exclusion_rule_match"
            elif start is None:
                latest_possible = end if end is not None else now
                relevant_pauses = [row for row in pauses if float(row["started_at"]) <= latest_possible]
                relevant_schedules = [
                    w
                    for sched in schedules
                    if (w := evaluate_schedule_window(dict(sched), latest_possible)) is not None
                ]
                if not relevant_schedules and latest_possible != now:
                    relevant_schedules = [
                        w for sched in schedules if (w := evaluate_schedule_window(dict(sched), now)) is not None
                    ]
                if (
                    observed_start is not None
                    and (relevant_pauses or relevant_schedules)
                    and not any(self._pause(row).active_at(now) for row in relevant_pauses)
                    and not any(evaluate_schedule_window(dict(sched), now) is not None for sched in schedules)
                ):
                    unidentified = [row for row in self._saved_exclusions(connection) if row["identity_key"] is None]
                    fresh_start = self._saved_media_allowed(observed_start, None, unidentified)
                if fresh_start:
                    relevant_pauses = []
                    relevant_schedules = []
                uncertain_overlap = bool(relevant_pauses or relevant_schedules)
            else:
                # An open session has no exclusive end yet; treating its end as
                # the observation instant would make a session starting now a
                # zero-length interval and miss an active pause.
                view_end = end
                for pause in pauses:
                    pause_end = self._pause_end(pause)
                    if self._overlaps(start, view_end, float(pause["started_at"]), pause_end):
                        relevant_pauses.append(pause)
                for sched in schedules:
                    window = schedule_overlaps_interval(dict(sched), start, view_end, fallback_now=now)
                    if window is not None:
                        relevant_schedules.append(window)
                if owner is None and (
                    any(row["scope"] == "personal" for row in relevant_pauses)
                    or any(w.scope == "personal" for w in relevant_schedules)
                ):
                    uncertain_overlap = True
            if coverage_complete and matched_rule is None:
                if relevant_pauses or relevant_schedules:
                    state = "private" if confidence == "confirmed" and not uncertain_overlap else "ambiguous"
                    if state == "private":
                        reason = "pause_overlap" if relevant_pauses else "schedule_overlap"
                    else:
                        reason = "ambiguous_pause_overlap" if relevant_pauses else "ambiguous_schedule_overlap"
                else:
                    state = "allowed"
                    reason = "observed_live_start" if fresh_start else "no_matching_pause"
            connection.execute(
                """INSERT INTO session_decisions
                   (decision_id, identity_key, owner_id, source_service, server_instance_id,
                    upstream_account_id, playback_session_id, player_id, native_item_id, upstream_event_id,
                    identity_confidence, media_type, canonical_ids, season_number, episode_number,
                    started_at, ended_at, decision, reason_code, source_event_ids, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    decision_id,
                    key,
                    owner,
                    fields["source_service"] or "unknown",
                    fields["server_instance_id"],
                    fields["upstream_account_id"],
                    fields["playback_session_id"],
                    fields["player_id"],
                    fields["native_item_id"],
                    fields["upstream_event_id"],
                    confidence,
                    media_type,
                    json.dumps(canonical, sort_keys=True, separators=(",", ":")),
                    season_number,
                    episode_number,
                    start,
                    end,
                    state,
                    reason,
                    json.dumps(event_ids, separators=(",", ":")),
                    now,
                    now,
                ),
            )
            row = connection.execute("SELECT * FROM session_decisions WHERE decision_id=?", (decision_id,)).fetchone()
            return self._decision(row)

    @staticmethod
    def _merged_canonical_json(existing_json: str | None, canonical: dict[str, str]) -> str:
        try:
            existing = json.loads(existing_json) if existing_json else {}
        except (TypeError, ValueError):
            existing = {}
        merged = dict(existing) if isinstance(existing, dict) else {}
        if canonical:
            merged.update(canonical)
        return json.dumps(merged, sort_keys=True, separators=(",", ":"))

    def _update_possible_allowed_decision(
        self,
        connection: sqlite3.Connection,
        existing: sqlite3.Row,
        *,
        decision_id: str,
        owner: str | None,
        start: float | None,
        end: float | None,
        now: float,
        coverage_complete: bool,
        same_item: bool,
        observed_start: MediaIdentity | None,
        canonical: dict[str, str],
        schedules: Iterable[sqlite3.Row] = (),
        matched_rule: sqlite3.Row | None = None,
    ) -> sqlite3.Row:
        """Re-evaluate reusable player/item matches across stops, pauses, and replays."""
        if not coverage_complete:
            connection.execute(
                """UPDATE session_decisions
                   SET decision='ambiguous', reason_code='restore_coverage_incomplete',
                       ended_at=NULL, updated_at=? WHERE decision_id=?""",
                (now, existing["decision_id"]),
            )
            return cast(
                sqlite3.Row,
                connection.execute(
                    "SELECT * FROM session_decisions WHERE decision_id=?", (existing["decision_id"],)
                ).fetchone(),
            )
        pauses = self._applicable_pause_rows(connection, owner)
        active_now = any(self._pause(row).active_at(now) for row in pauses) or any(
            evaluate_schedule_window(dict(sched), now) is not None for sched in schedules
        )
        if existing["ended_at"] is not None:
            # A new occurrence gets a new Skip selection, even on the same player and item.
            previous_end = float(existing["ended_at"])
            merged_canonical = self._merged_canonical_json(existing["canonical_ids"], canonical)
            if matched_rule is not None:
                uncertain_rule = owner is None and matched_rule["scope"] == "personal"
                connection.execute(
                    """UPDATE session_decisions
                       SET decision_id=?, owner_id=?, canonical_ids=?, decision=?,
                           reason_code=?, started_at=?, ended_at=NULL,
                           created_at=?, updated_at=? WHERE decision_id=?""",
                    (
                        decision_id,
                        owner,
                        merged_canonical,
                        "ambiguous" if uncertain_rule else "private",
                        "ambiguous_exclusion_rule_match" if uncertain_rule else "exclusion_rule_match",
                        start if start is not None else now,
                        now,
                        now,
                        existing["decision_id"],
                    ),
                )
                return cast(
                    sqlite3.Row,
                    connection.execute(
                        "SELECT * FROM session_decisions WHERE decision_id=?", (decision_id,)
                    ).fetchone(),
                )
            pause_since_close = [
                row
                for row in pauses
                if float(row["started_at"]) <= now
                and ((pause_end := self._pause_end(row)) is None or pause_end > previous_end)
            ]
            sched_since_close = [
                w
                for sched in schedules
                if (w := schedule_overlaps_interval(dict(sched), previous_end, now, fallback_now=now)) is not None
            ]
            if active_now:
                earliest_candidates = [float(row["started_at"]) for row in pause_since_close] + [
                    w.started_at for w in sched_since_close
                ]
                earliest_pause = min(earliest_candidates, default=now)
                recorded_start = start if start is not None else max(previous_end, earliest_pause)
                reason = (
                    "ambiguous_pause_overlap"
                    if pause_since_close or not sched_since_close
                    else "ambiguous_schedule_overlap"
                )
                connection.execute(
                    """UPDATE session_decisions
                       SET decision_id=?, owner_id=?, canonical_ids=?, decision='ambiguous',
                           reason_code=?, started_at=?, ended_at=NULL,
                           created_at=?, updated_at=? WHERE decision_id=?""",
                    (decision_id, owner, merged_canonical, reason, recorded_start, now, now, existing["decision_id"]),
                )
            elif pause_since_close or sched_since_close:
                unidentified = [row for row in self._saved_exclusions(connection) if row["identity_key"] is None]
                if observed_start is not None and self._saved_media_allowed(observed_start, None, unidentified):
                    connection.execute(
                        """UPDATE session_decisions
                           SET decision_id=?, owner_id=?, canonical_ids=?, decision='allowed',
                               reason_code='observed_live_start', started_at=NULL, ended_at=NULL,
                               created_at=?, updated_at=? WHERE decision_id=?""",
                        (decision_id, owner, merged_canonical, now, now, existing["decision_id"]),
                    )
                else:
                    earliest_candidates = [float(row["started_at"]) for row in pause_since_close] + [
                        w.started_at for w in sched_since_close
                    ]
                    earliest_pause = min(earliest_candidates)
                    recorded_start = start if start is not None else max(previous_end, earliest_pause)
                    reason = "ambiguous_pause_overlap" if pause_since_close else "ambiguous_schedule_overlap"
                    connection.execute(
                        """UPDATE session_decisions
                           SET decision_id=?, owner_id=?, canonical_ids=?, decision='ambiguous',
                               reason_code=?, started_at=?, ended_at=NULL,
                               created_at=?, updated_at=? WHERE decision_id=?""",
                        (
                            decision_id,
                            owner,
                            merged_canonical,
                            reason,
                            recorded_start,
                            now,
                            now,
                            existing["decision_id"],
                        ),
                    )
            elif observed_start is not None or end is None:
                connection.execute(
                    """UPDATE session_decisions
                       SET decision_id=?, owner_id=?, canonical_ids=?, decision='allowed',
                           reason_code='no_matching_pause', started_at=?, ended_at=NULL,
                           created_at=?, updated_at=? WHERE decision_id=?""",
                    (decision_id, owner, merged_canonical, start, now, now, existing["decision_id"]),
                )
            else:
                return existing
            return cast(
                sqlite3.Row,
                connection.execute("SELECT * FROM session_decisions WHERE decision_id=?", (decision_id,)).fetchone(),
            )

        hold_reason = None
        hold_state: DecisionState = "ambiguous"
        existing_start = (
            existing["created_at"] if existing["reason_code"] == "observed_live_start" else existing["started_at"]
        )
        schedule_start = existing_start if existing_start is not None else existing["created_at"]
        if matched_rule is not None:
            uncertain_rule = owner is None and matched_rule["scope"] == "personal"
            merged_canonical = self._merged_canonical_json(existing["canonical_ids"], canonical)
            connection.execute(
                """UPDATE session_decisions
                   SET canonical_ids=?, decision=?, reason_code=?, updated_at=? WHERE decision_id=?""",
                (
                    merged_canonical,
                    "ambiguous" if uncertain_rule else "private",
                    "ambiguous_exclusion_rule_match" if uncertain_rule else "exclusion_rule_match",
                    now,
                    existing["decision_id"],
                ),
            )
            return cast(
                sqlite3.Row,
                connection.execute(
                    "SELECT * FROM session_decisions WHERE decision_id=?", (existing["decision_id"],)
                ).fetchone(),
            )
        if active_now:
            hold_reason = (
                "ambiguous_pause_overlap"
                if any(self._pause(row).active_at(now) for row in pauses)
                else "ambiguous_schedule_overlap"
            )
        elif (
            schedules
            and schedule_start is not None
            and any(
                schedule_overlaps_interval(dict(sched), float(schedule_start), None, fallback_now=now) is not None
                for sched in schedules
            )
        ):
            hold_reason = "ambiguous_schedule_overlap"
        elif owner != existing["owner_id"] and self._owner_resolver is not None:
            if any(
                existing_start is None or (pause_end := self._pause_end(row)) is None or existing_start < pause_end
                for row in pauses
            ) or (
                existing_start is not None
                and any(
                    schedule_overlaps_interval(dict(sched), float(existing_start), None, fallback_now=now) is not None
                    for sched in schedules
                )
            ):
                hold_reason = "owner_binding_pause_overlap"
        closes_session = (
            hold_reason is None
            and end is not None
            and same_item
            and (existing["started_at"] is None or end >= existing["started_at"])
        )
        if hold_reason or closes_session:
            connection.execute(
                """UPDATE session_decisions
                   SET decision=?, reason_code=?, ended_at=?, updated_at=? WHERE decision_id=?""",
                (
                    hold_state if hold_reason else existing["decision"],
                    hold_reason or existing["reason_code"],
                    end if closes_session else existing["ended_at"],
                    now,
                    existing["decision_id"],
                ),
            )
            return cast(
                sqlite3.Row,
                connection.execute(
                    "SELECT * FROM session_decisions WHERE decision_id=?", (existing["decision_id"],)
                ).fetchone(),
            )
        return existing

    def _reopen_closed_confirmed_decision(
        self,
        connection: sqlite3.Connection,
        existing: sqlite3.Row,
        *,
        decision_id: str,
        owner: str | None,
        start: float | None,
        end: float | None,
        explicit_end: float | None,
        now: float,
        coverage_complete: bool,
        observed_start: MediaIdentity | None,
        canonical: dict[str, str],
        schedules: Iterable[sqlite3.Row] = (),
        matched_rule: sqlite3.Row | None = None,
    ) -> sqlite3.Row:
        """Re-evaluate reused provider IDs and invalidate the previous Skip selection."""
        merged_canonical = self._merged_canonical_json(existing["canonical_ids"], canonical)
        if not coverage_complete:
            connection.execute(
                """UPDATE session_decisions
                   SET decision_id=?, owner_id=?, canonical_ids=?, decision='ambiguous',
                       reason_code='restore_coverage_incomplete', started_at=?, ended_at=NULL,
                       created_at=?, updated_at=? WHERE decision_id=?""",
                (decision_id, owner, merged_canonical, start, now, now, existing["decision_id"]),
            )
            return cast(
                sqlite3.Row,
                connection.execute("SELECT * FROM session_decisions WHERE decision_id=?", (decision_id,)).fetchone(),
            )
        pauses = self._applicable_pause_rows(connection, owner)
        state: DecisionState
        recorded_start: float | None = start
        recorded_end: float | None = (
            max(end, explicit_end)
            if end is not None and explicit_end is not None
            else (end if end is not None else explicit_end)
        )
        if matched_rule is not None:
            uncertain_rule = owner is None and matched_rule["scope"] == "personal"
            state = "ambiguous" if uncertain_rule else "private"
            reason = "ambiguous_exclusion_rule_match" if uncertain_rule else "exclusion_rule_match"
        elif start is not None:
            relevant = [
                pause
                for pause in pauses
                if self._overlaps(start, recorded_end, float(pause["started_at"]), self._pause_end(pause))
            ]
            relevant_scheds = [
                w
                for sched in schedules
                if (w := schedule_overlaps_interval(dict(sched), start, recorded_end, fallback_now=now)) is not None
            ]
            if relevant or relevant_scheds:
                uncertain = owner is None and (
                    any(row["scope"] == "personal" for row in relevant)
                    or any(w.scope == "personal" for w in relevant_scheds)
                )
                state = "ambiguous" if uncertain else "private"
                if state == "private":
                    reason = "pause_overlap" if relevant else "schedule_overlap"
                else:
                    reason = "ambiguous_pause_overlap" if relevant else "ambiguous_schedule_overlap"
            else:
                state = "allowed"
                reason = "no_matching_pause"
        else:
            previous_end = float(existing["ended_at"])
            latest = recorded_end if recorded_end is not None else now
            active_now = any(self._pause(row).active_at(now) for row in pauses) or any(
                evaluate_schedule_window(dict(sched), now) is not None for sched in schedules
            )
            pause_since_close = [
                row
                for row in pauses
                if float(row["started_at"]) <= latest
                and ((pause_end := self._pause_end(row)) is None or pause_end > previous_end)
            ]
            sched_since_close = [
                w
                for sched in schedules
                if (w := schedule_overlaps_interval(dict(sched), previous_end, latest, fallback_now=now)) is not None
            ]
            earliest_candidates = [float(row["started_at"]) for row in pause_since_close] + [
                w.started_at for w in sched_since_close
            ]
            earliest_pause = min(earliest_candidates, default=now)
            recorded_start = now if observed_start is not None else max(previous_end, earliest_pause)
            if active_now:
                state = "ambiguous"
                reason = (
                    "ambiguous_pause_overlap"
                    if any(self._pause(row).active_at(now) for row in pauses)
                    else "ambiguous_schedule_overlap"
                )
            elif pause_since_close or sched_since_close:
                unidentified = [row for row in self._saved_exclusions(connection) if row["identity_key"] is None]
                if observed_start is not None and self._saved_media_allowed(observed_start, None, unidentified):
                    state = "allowed"
                    reason = "observed_live_start"
                else:
                    state = "ambiguous"
                    reason = "ambiguous_pause_overlap" if pause_since_close else "ambiguous_schedule_overlap"
            else:
                state = "allowed"
                reason = "no_matching_pause"
        if recorded_end is not None and recorded_start is not None and recorded_start > recorded_end:
            recorded_start = recorded_end
        connection.execute(
            """UPDATE session_decisions
               SET decision_id=?, owner_id=?, canonical_ids=?, decision=?, reason_code=?, started_at=?, ended_at=?,
                   created_at=?, updated_at=?
               WHERE decision_id=?""",
            (
                decision_id,
                owner,
                merged_canonical,
                state,
                reason,
                recorded_start,
                recorded_end,
                now,
                now,
                existing["decision_id"],
            ),
        )
        return cast(
            sqlite3.Row,
            connection.execute("SELECT * FROM session_decisions WHERE decision_id=?", (decision_id,)).fetchone(),
        )

    @staticmethod
    def _lookup_decision(
        connection: sqlite3.Connection, identity: PlaybackSessionIdentity, key: str
    ) -> tuple[str, sqlite3.Row | None]:
        return IncognitoStore.lookup_decision(connection, key, identity.fields()["native_item_id"])

    @staticmethod
    def _unverified_reused_session_item(
        connection: sqlite3.Connection, identity: PlaybackSessionIdentity, decision: sqlite3.Row
    ) -> bool:
        if decision["identity_confidence"] != "confirmed" or identity.fields()["native_item_id"] is not None:
            return False
        return (
            connection.execute(
                """SELECT 1 FROM session_decisions
               WHERE source_service=? AND server_instance_id=? AND upstream_account_id=?
                 AND playback_session_id=? AND identity_confidence='confirmed' AND decision_id<>?
               LIMIT 1""",
                (
                    decision["source_service"],
                    decision["server_instance_id"],
                    decision["upstream_account_id"],
                    decision["playback_session_id"],
                    decision["decision_id"],
                ),
            ).fetchone()
            is not None
        )

    def close_viewing(self, identity: PlaybackSessionIdentity, ended_at: float | None = None) -> bool:
        """Record closure without changing an allow/private/ambiguous decision."""
        key, _ = identity.key_and_confidence()
        if not key:
            return False
        ended = self._timestamp(ended_at if ended_at is not None else self._clock(), "session end")
        assert ended is not None
        with self.store.transaction() as connection:
            _, row = self._lookup_decision(connection, identity, key)
            if not row:
                return False
            if row["started_at"] is not None and ended < float(row["started_at"]):
                raise ValueError("Session end cannot precede session start.")
            if row["ended_at"] is None or ended < float(row["ended_at"]):
                connection.execute(
                    "UPDATE session_decisions SET ended_at=?, updated_at=? WHERE decision_id=?",
                    (ended, self._clock(), row["decision_id"]),
                )
        return True

    def get_decision(self, identity: PlaybackSessionIdentity) -> IncognitoSessionDecision | None:
        key, _ = identity.key_and_confidence()
        if not key:
            return None
        with self.store.read_transaction() as connection:
            _, row = self._lookup_decision(connection, identity, key)
            return self._decision(row) if row else None

    def skip_session(self, decision_id: str, *, allow_possible_plex_match: bool = False) -> bool:
        """Protect an open confirmed session or explicitly selected possible Plex match."""
        with self.store.transaction() as connection:
            decision = connection.execute(
                "SELECT * FROM session_decisions WHERE decision_id=?", (decision_id,)
            ).fetchone()
            if decision is None or decision["ended_at"] is not None or decision["decision"] != "allowed":
                return False
            confirmed = decision["identity_confidence"] == "confirmed"
            possible_plex = (
                allow_possible_plex_match
                and decision["identity_confidence"] == "possible"
                and decision["source_service"] == "plex"
                and decision["player_id"] is not None
                and decision["native_item_id"] is not None
            )
            if not (confirmed or possible_plex):
                return False
            result = connection.execute(
                """UPDATE session_decisions SET decision='private', reason_code='session_skipped', updated_at=?
                   WHERE decision_id=? AND ended_at IS NULL AND decision='allowed'""",
                (self._clock(), decision_id),
            )
            return result.rowcount == 1

    def allows_active_playback(self, media: ParsedMedia, first_observed_at: float) -> bool:
        """Check privacy before exposing or sending a heartbeat for a live snapshot."""
        return self._allows_playback_snapshot(media, first_observed_at, allow_confirmed_end=False)

    def allows_finished_playback(self, media: ParsedMedia, first_observed_at: float) -> bool:
        """Check privacy before exposing a recently finished playback card."""
        return self._allows_playback_snapshot(media, first_observed_at, allow_confirmed_end=True)

    def _allows_playback_snapshot(
        self, media: ParsedMedia, first_observed_at: float, *, allow_confirmed_end: bool
    ) -> bool:
        context = saved_observation_context(media, source_facts_from_media(media))
        identity, _, _ = self._operation_identity(context)
        owner_id = self._owner_for_context(context)
        key, _ = identity.key_and_confidence()
        now = self._clock()
        confirmed_end: float | None = None
        try:
            with self.store.read_transaction() as connection:
                coverage = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
                if not coverage or coverage["value"] != "complete":
                    return False
                if self._matching_exclusion_rule_in_conn(connection, media, owner_id) is not None:
                    return False
                if key:
                    _, decision = self._lookup_decision(connection, identity, key)
                    if decision:
                        if decision["decision"] != "allowed" or self._unverified_reused_session_item(
                            connection, identity, decision
                        ):
                            return False
                        same_scoped_item = (
                            decision["native_item_id"] is not None
                            and decision["native_item_id"] == identity.fields()["native_item_id"]
                        )
                        if (
                            allow_confirmed_end
                            and decision["ended_at"] is not None
                            and (
                                decision["identity_confidence"] == "confirmed"
                                or (decision["identity_confidence"] == "possible" and same_scoped_item)
                            )
                        ):
                            confirmed_end = float(decision["ended_at"])
                pauses = self._applicable_pause_rows(connection, owner_id)
                schedules = self._applicable_schedule_rows(connection, owner_id)
                if confirmed_end is not None:
                    if any(
                        float(row["started_at"]) < confirmed_end
                        and ((end := self._pause_end(row)) is None or first_observed_at < end)
                        for row in pauses
                    ):
                        return False
                    return not any(
                        schedule_overlaps_interval(dict(sched), first_observed_at, confirmed_end, fallback_now=now)
                        is not None
                        for sched in schedules
                    )
                # This is a local playback snapshot, not evidence for a provider
                # history write. Keep it hidden after a pause it may have overlapped.
                if any(
                    float(row["started_at"]) <= now
                    and ((end := self._pause_end(row)) is None or first_observed_at < end)
                    for row in pauses
                ):
                    return False
                return not any(
                    schedule_overlaps_interval(dict(sched), first_observed_at, None, fallback_now=now) is not None
                    for sched in schedules
                )
        except (
            IncognitoStoreError,
            OSError,
            sqlite3.Error,
            ValueError,
            TypeError,
            OverflowError,
            ZoneInfoNotFoundError,
        ):
            return False

    def list_exclusions(self, owner_id: str | None = None) -> tuple[IncognitoExclusion, ...]:
        """Return private/ambiguous evidence without presentation or payload data."""
        with self.store.read_transaction() as connection:
            if owner_id is None:
                rows = connection.execute(
                    "SELECT * FROM session_decisions WHERE decision IN ('private', 'ambiguous') ORDER BY created_at"
                ).fetchall()
            else:
                rows = connection.execute(
                    """SELECT * FROM session_decisions
                       WHERE decision IN ('private', 'ambiguous') AND owner_id=? ORDER BY created_at""",
                    (owner_id,),
                ).fetchall()
            return tuple(
                IncognitoExclusion(
                    owner_id=row["owner_id"],
                    source_service=row["source_service"],
                    server_instance_id=row["server_instance_id"],
                    upstream_account_id=row["upstream_account_id"],
                    playback_session_id=row["playback_session_id"],
                    player_id=row["player_id"],
                    identity_confidence=row["identity_confidence"],
                    media_type=row["media_type"],
                    canonical_ids=tuple(sorted((str(k), str(v)) for k, v in json.loads(row["canonical_ids"]).items())),
                    season_number=row["season_number"],
                    episode_number=row["episode_number"],
                    started_at=float(row["started_at"]) if row["started_at"] is not None else None,
                    ended_at=float(row["ended_at"]) if row["ended_at"] is not None else None,
                    reason_code=row["reason_code"],
                )
                for row in rows
            )

    @property
    def available(self) -> bool:
        return self.store.available

    @property
    def coverage_complete(self) -> bool:
        return self.store.coverage_complete

    def mark_restore_incomplete(self) -> None:
        """Hold all prior allows when restored history cannot prove coverage."""
        now = self._timestamp(self._clock(), "current time")
        assert now is not None
        with self.store.transaction() as connection:
            connection.execute(
                """INSERT INTO store_meta(key, value) VALUES ('protection_coverage', 'incomplete')
                   ON CONFLICT(key) DO UPDATE SET value='incomplete'"""
            )
            connection.execute(
                """UPDATE session_decisions SET decision='ambiguous',
                   reason_code='restore_coverage_incomplete', updated_at=? WHERE decision='allowed'""",
                (now,),
            )

    @staticmethod
    def _operation_timestamp(value: object) -> float | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value) if math.isfinite(float(value)) and value >= 0 else None
        if isinstance(value, str) and value.strip():
            try:
                parsed = datetime.fromisoformat(normalize_iso_timestamp(value))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone.utc).timestamp()
            except (ValueError, OverflowError):
                return None
        return None

    @staticmethod
    def _operation_identity(
        context: OperationContext,
    ) -> tuple[PlaybackSessionIdentity, dict[str, str | int], MediaIdentity | None]:
        media = context.media[0] if context.media else None
        playback = context.playback
        native = media.native if media else None
        playback_source = playback.source if playback else None
        source = playback_source or context.source
        identity = PlaybackSessionIdentity(
            source_service=source.service or "unknown",
            server_instance_id=source.instance,
            upstream_account_id=source.account,
            playback_session_id=playback.session_id if playback else None,
            player_id=playback.player_id if playback else None,
            native_item_id=(playback.native_item_id if playback else None) or (native.item_id if native else None),
            upstream_event_id=context.identity.event_id,
        )
        canonical_ids: dict[str, str | int] = {item.provider: item.value for item in media.ids} if media else {}
        if media and media.media_type == "episode":
            canonical_ids.update({f"series:{item.provider}": item.value for item in media.series_ids})
        return identity, canonical_ids, media

    def _active_protection_exists(self, connection: sqlite3.Connection) -> bool:
        coverage = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
        if not coverage or coverage["value"] != "complete":
            return True
        now = self._timestamp(self._clock(), "current time")
        assert now is not None
        rows = connection.execute("SELECT * FROM pauses").fetchall()
        if any(self._pause(row).active_at(now) for row in rows):
            return True
        sched_rows = connection.execute("SELECT * FROM pause_schedules WHERE active=1").fetchall()
        return any(evaluate_schedule_window(dict(row), now) is not None for row in sched_rows)

    def _saved_watch_overlaps_pause(self, timestamp: float, occurred_at: object, pauses: list[sqlite3.Row]) -> bool:
        if isinstance(occurred_at, str) and _DATE_ONLY.fullmatch(occurred_at.strip()):
            return any(
                self._overlaps(timestamp, timestamp + 86_400, float(row["started_at"]), self._pause_end(row))
                for row in pauses
            )
        return any(self._pause(row).active_at(timestamp) for row in pauses)

    @staticmethod
    def _saved_watch_overlaps_schedule(
        timestamp: float, occurred_at: object, schedules: list[sqlite3.Row], now: float
    ) -> bool:
        if not schedules:
            return False
        if isinstance(occurred_at, str) and _DATE_ONLY.fullmatch(occurred_at.strip()):
            return any(
                schedule_overlaps_interval(dict(row), timestamp, timestamp + 86_400, fallback_now=now) is not None
                for row in schedules
            )
        return any(evaluate_schedule_window(dict(row), timestamp) is not None for row in schedules)

    def allows_operation(self, context: OperationContext | None) -> bool:
        """Apply Incognito only when identity or active protection requires it."""
        if context is None:
            try:
                with self.store.read_transaction() as connection:
                    return not self._active_protection_exists(connection)
            except (IncognitoStoreError, OSError, sqlite3.Error, ZoneInfoNotFoundError):
                return False
        identity, _, media = self._operation_identity(context)
        key, _ = identity.key_and_confidence()
        fallback_key = self._operation_key(context) if key is None else None
        if key is None and fallback_key is None:
            try:
                now = self._timestamp(self._clock(), "current time")
                assert now is not None
                with self.store.read_transaction() as connection:
                    if not self._active_protection_exists(connection):
                        if context.provenance.origin is OperationOrigin.MANUAL:
                            # Manual actions have a separate exclusion and override check.
                            return True
                        owner = self._owner_for_context(context)
                        if self._matching_exclusion_rule_in_conn(connection, media, owner) is not None:
                            return False
                        pauses = self._applicable_pause_rows(connection, owner)
                        schedules = self._applicable_schedule_rows(connection, owner)
                        occurred_at = context.timing.occurred_at
                        timestamp = self._operation_timestamp(occurred_at)
                        coarse_day = isinstance(occurred_at, str) and bool(_DATE_ONLY.fullmatch(occurred_at.strip()))
                        if timestamp is not None and not coarse_day and timestamp > now:
                            timestamp = (
                                timestamp - _START_CLOCK_TOLERANCE_SECONDS
                                if timestamp - now <= _START_CLOCK_TOLERANCE_SECONDS
                                else None
                            )
                        if timestamp is None:
                            if any(float(row["started_at"]) <= now for row in pauses) or any(
                                evaluate_schedule_window(dict(row), now) is not None for row in schedules
                            ):
                                return False
                        elif self._saved_watch_overlaps_pause(
                            timestamp, occurred_at, pauses
                        ) or self._saved_watch_overlaps_schedule(timestamp, occurred_at, schedules, now):
                            return False
                        rows = self._saved_exclusions(connection)
                        effective_occurred_at = occurred_at if coarse_day else timestamp
                        return self._saved_media_allowed(media, effective_occurred_at, rows)
            except (IncognitoStoreError, OSError, sqlite3.Error, ZoneInfoNotFoundError):
                return False
        return self.decide_operation(context).decision == "allowed"

    def permits_operation_readonly(self, context: OperationContext | None, saved_at: object | None = None) -> bool:
        """Evaluate operation privacy for read-only disclosure without persisting new rows."""
        try:
            now = self._timestamp(self._clock(), "current time")
            assert now is not None
            with self.store.read_transaction() as connection:
                coverage = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
                if not coverage or coverage["value"] != "complete":
                    return False
                if context is None:
                    return not self._active_protection_exists(connection)
                identity, _, media = self._operation_identity(context)
                owner = self._owner_for_context(context)
                if self._matching_exclusion_rule_in_conn(connection, media, owner) is not None:
                    return False
                key, _ = identity.key_and_confidence()
                fallback_key = self._operation_key(context) if key is None else None
                effective_key = key or fallback_key
                pauses = self._applicable_pause_rows(connection, owner)
                schedules = self._applicable_schedule_rows(connection, owner)
                if effective_key:
                    _, existing = self._lookup_decision(connection, identity, effective_key)
                    if existing is not None:
                        if existing["decision"] != "allowed" or self._unverified_reused_session_item(
                            connection, identity, existing
                        ):
                            return False
                        if owner != existing["owner_id"] and self._owner_resolver is not None:
                            existing_start = (
                                existing["created_at"]
                                if existing["reason_code"] == "observed_live_start"
                                else existing["started_at"]
                            )
                            existing_end = existing["ended_at"]
                            if any(
                                (
                                    existing_start is None
                                    or (pause_end := self._pause_end(row)) is None
                                    or existing_start < pause_end
                                )
                                and (existing_end is None or row["started_at"] < existing_end)
                                for row in pauses
                            ) or (
                                existing_start is not None
                                and any(
                                    schedule_overlaps_interval(
                                        dict(sched), float(existing_start), existing_end, fallback_now=now
                                    )
                                    is not None
                                    for sched in schedules
                                )
                            ):
                                return False
                        if existing["identity_confidence"] == "possible":
                            if existing["ended_at"] is None and (
                                any(self._pause(row).active_at(now) for row in pauses)
                                or any(evaluate_schedule_window(dict(sched), now) is not None for sched in schedules)
                            ):
                                return False
                            occurred_at = (
                                context.timing.occurred_at if context.timing.occurred_at is not None else saved_at
                            )
                            timestamp = self._operation_timestamp(occurred_at)
                            if timestamp is not None and (
                                self._saved_watch_overlaps_pause(timestamp, occurred_at, pauses)
                                or self._saved_watch_overlaps_schedule(timestamp, occurred_at, schedules, now)
                            ):
                                return False
                            return self._saved_media_allowed(media, occurred_at, self._saved_exclusions(connection))
                        if existing["identity_confidence"] == "confirmed" and existing["ended_at"] is not None:
                            previous_end = float(existing["ended_at"])
                            explicit_start_ts = self._operation_timestamp(context.timing.occurred_at)
                            explicit_end_ts = self._operation_timestamp(context.provenance.explicit_playback_end)
                            reused_after_close = (
                                explicit_start_ts is not None and explicit_start_ts >= previous_end
                            ) or (explicit_end_ts is not None and explicit_end_ts > previous_end)
                            if not reused_after_close:
                                return True
                        else:
                            return True
                occurred_at = (
                    context.timing.occurred_at
                    if context.timing.occurred_at is not None
                    else (
                        context.provenance.explicit_playback_end
                        if context.provenance.explicit_playback_end is not None
                        else saved_at
                    )
                )
                timestamp = self._operation_timestamp(occurred_at)
                if timestamp is None:
                    if any(float(row["started_at"]) <= now for row in pauses) or any(
                        evaluate_schedule_window(dict(sched), now) is not None for sched in schedules
                    ):
                        return False
                elif self._saved_watch_overlaps_pause(
                    timestamp, occurred_at, pauses
                ) or self._saved_watch_overlaps_schedule(timestamp, occurred_at, schedules, now):
                    return False
                rows = self._saved_exclusions(connection)
                return self._saved_media_allowed(media, occurred_at, rows)
        except (IncognitoStoreError, OSError, sqlite3.Error, ZoneInfoNotFoundError):
            return False

    def allows_saved_media(self, media: object, occurred_at: object | None = None) -> bool:
        """Hold saved history that could represent a previously excluded session.

        Tracker snapshots often lack a source session ID. Canonical identity and
        source watch time are therefore used when available; if time is missing,
        any matching private/ambiguous record stays held rather than being
        backfilled after a pause expires.
        """
        try:
            now = self._timestamp(self._clock(), "current time")
            assert now is not None
            with self.store.read_transaction() as connection:
                if self._active_protection_exists(connection):
                    return False
                if self._matching_exclusion_rule_in_conn(connection, media, None) is not None:
                    return False
                timestamp = self._operation_timestamp(occurred_at)
                if timestamp is not None and (
                    self._saved_watch_overlaps_pause(
                        timestamp, occurred_at, self._applicable_pause_rows(connection, None)
                    )
                    or self._saved_watch_overlaps_schedule(
                        timestamp, occurred_at, self._applicable_schedule_rows(connection, None), now
                    )
                ):
                    return False
                rows = self._saved_exclusions(connection)
        except (IncognitoStoreError, OSError, sqlite3.Error, ZoneInfoNotFoundError):
            return False
        return self._saved_media_allowed(media, occurred_at, rows)

    def allows_manual_history_override(self, media: object) -> bool:
        """Expose confirmation only for a known saved exclusion after resume."""
        try:
            with self.store.read_transaction() as connection:
                if self._active_protection_exists(connection):
                    return False
                if self._matching_exclusion_rule_in_conn(connection, media, None) is not None:
                    return False
                rows = self._saved_exclusions(connection)
            return bool(rows) and not self._saved_media_allowed(media, None, rows, has_occurrence_evidence=False)
        except Exception:
            return False

    @staticmethod
    def _saved_exclusions(connection: sqlite3.Connection) -> list[sqlite3.Row]:
        return connection.execute(
            "SELECT identity_key, canonical_ids, media_type, season_number, episode_number, "
            "started_at, ended_at, decision, reason_code "
            "FROM session_decisions WHERE decision IN ('private', 'ambiguous')"
        ).fetchall()

    def allows_anime_progress(self, media: ParsedMedia, resolved: Mapping[str, Any]) -> bool:
        """Hold cumulative counts that could cover an excluded episode."""
        if media.media_type == "movie":
            return True
        progress = resolved.get("episode_number") or media.episode or 1
        total = positive_number(resolved.get("episodes"))
        completed = total is not None and progress >= total
        series_ids_raw = getattr(media, "series_ids", None)
        series_ids_map: dict[str, Any] = dict(series_ids_raw) if isinstance(series_ids_raw, Mapping) else {}
        if not series_ids_map and isinstance(media, ParsedMedia):
            context = saved_observation_context(media, source_facts_from_media(media))
            if context.media:
                series_ids_map = {item.provider: item.value for item in context.media[0].series_ids}
        comparable_ids: set[tuple[str, str]] = {
            (provider, str(value))
            for provider, key in _ANIME_CATALOG_KEYS.items()
            if (
                value := positive_number(resolved.get(key))
                or positive_number(series_ids_map.get(provider))
                or positive_number(media.ids.get(provider))
            )
        }
        comparable_ids |= self._catalog_identifiers(series_ids_map or series_ids_raw or ())
        if media.media_type in {"show", "series"}:
            comparable_ids |= self._catalog_identifiers(media.ids)
        with self.store.read_transaction() as connection:
            coverage = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
            if not coverage or coverage["value"] != "complete":
                return False
            rows = connection.execute(
                "SELECT canonical_ids, media_type, season_number, episode_number FROM session_decisions "
                "WHERE decision IN ('private', 'ambiguous') "
                "AND (media_type IS NULL OR media_type IN ('episode', 'series'))"
            ).fetchall()
            rule_rows = connection.execute(
                "SELECT media_kind, canonical_ids_json, season, episode FROM exclusion_rules "
                "WHERE active=1 AND media_kind IN ('series', 'episode')"
            ).fetchall()
        for rule_row in rule_rows:
            try:
                rule_ids = json.loads(rule_row["canonical_ids_json"])
            except (TypeError, ValueError):
                return False
            if not isinstance(rule_ids, dict):
                return False
            rule_pairs = {
                (str(k).strip().lower(), str(v).strip())
                for k, v in rule_ids.items()
                if str(k).strip().lower() in ALLOWED_CANONICAL_PROVIDERS and str(v).strip()
            }
            if not rule_pairs:
                return False
            if not any(pair in rule_pairs for pair in comparable_ids):
                continue
            if rule_row["media_kind"] == "series":
                return False
            if (
                not completed
                and media.season is not None
                and rule_row["season"] == media.season
                and rule_row["episode"] is not None
                and rule_row["episode"] > progress
            ):
                continue
            return False
        for row in rows:
            saved = json.loads(row["canonical_ids"])
            if not isinstance(saved, dict):
                return False
            saved_series = self._saved_anime_series_identifiers(saved, row["media_type"])
            shared_providers = {provider for provider, _ in comparable_ids} & {provider for provider, _ in saved_series}
            if shared_providers and not any(identifier in saved_series for identifier in comparable_ids):
                continue
            # Coordinates only establish an upper episode bound within a known
            # season. Old records may lack comparable catalog identifiers.
            if (
                not completed
                and media.season is not None
                and row["season_number"] == media.season
                and row["episode_number"] is not None
                and row["episode_number"] > progress
            ):
                continue
            return False
        return True

    @classmethod
    def _saved_anime_series_identifiers(cls, saved: dict[str, Any], media_type: object) -> set[tuple[str, str]]:
        """Extract series-scoped and anime-catalog identifiers without comparing episode IDs."""
        identifiers: set[tuple[str, str]] = set()
        if cls._saved_media_type(media_type) == "series":
            identifiers |= cls._catalog_identifiers(saved)
        for key, raw_value in saved.items():
            provider = str(key).strip().lower()
            value = str(raw_value).strip()
            if not value:
                continue
            if provider.startswith("series:"):
                stripped = provider.removeprefix("series:")
                if stripped in _CATALOG_PROVIDERS:
                    identifiers.add((stripped, value))
            elif provider in _ANIME_CATALOG_KEYS:
                if (numeric := positive_number(raw_value)) is not None:
                    identifiers.add((provider, str(numeric)))
        return identifiers

    def _saved_media_allowed(
        self,
        media: object,
        occurred_at: object,
        rows: list[sqlite3.Row],
        *,
        has_occurrence_evidence: bool = True,
    ) -> bool:
        if not rows:
            return True
        timestamp = self._operation_timestamp(occurred_at)
        coarse_day = isinstance(occurred_at, str) and bool(_DATE_ONLY.fullmatch(occurred_at.strip()))
        media_type = self._saved_media_type(getattr(media, "media_type", None))
        identifiers = self._catalog_identifiers(getattr(media, "ids", ()))
        series_identifiers = self._catalog_identifiers(
            getattr(media, "series_ids", None) or getattr(media, "show_ids", ())
        )
        season = getattr(media, "season", None)
        episode = getattr(media, "episode", None)
        for row in rows:
            saved_type = self._saved_media_type(row["media_type"])
            if {media_type, saved_type} & {"episode", "series"} and "movie" in {media_type, saved_type}:
                continue
            start = float(row["started_at"]) if row["started_at"] is not None else None
            end = float(row["ended_at"]) if row["ended_at"] is not None else None
            if (
                timestamp is not None
                and start is not None
                and ((timestamp + 86_400 <= start) if coarse_day else timestamp < start)
            ):
                # An older viewing that ended before this private session began
                # cannot match it, even when catalog namespaces are disjoint.
                continue
            try:
                saved_ids = json.loads(row["canonical_ids"])
            except (TypeError, ValueError):
                return False
            if not isinstance(saved_ids, dict):
                return False
            ended_time_bounded_ambiguous = (
                row["decision"] == "ambiguous"
                and row["reason_code"] in _TIME_BOUNDED_AMBIGUOUS_REASONS
                and end is not None
                and timestamp is not None
                and not coarse_day
                and timestamp > end
            )
            if not saved_ids:
                if ended_time_bounded_ambiguous:
                    continue
                return False
            if ended_time_bounded_ambiguous and has_occurrence_evidence:
                # An ended time-bounded ambiguous session cannot match a later
                # viewing with an exact occurrence timestamp after it closed.
                continue
            saved_identifiers = self._catalog_identifiers(saved_ids)
            comparable_identifiers = identifiers
            if media_type == "episode" and saved_type == "series":
                comparable_identifiers = series_identifiers
            elif media_type == "series" and saved_type == "episode":
                saved_identifiers = self._catalog_identifiers(
                    {
                        provider.removeprefix("series:"): value
                        for provider, value in saved_ids.items()
                        if provider.startswith("series:")
                    }
                )
            elif media_type == "episode" and saved_type == "episode":
                saved_series_identifiers = self._catalog_identifiers(
                    {
                        provider.removeprefix("series:"): value
                        for provider, value in saved_ids.items()
                        if isinstance(provider, str) and provider.startswith("series:")
                    }
                )
                if saved_series_identifiers:
                    saved_identifiers = saved_identifiers | {
                        (f"series:{provider}", value) for provider, value in saved_series_identifiers
                    }
                if series_identifiers:
                    comparable_identifiers = identifiers | {
                        (f"series:{provider}", value) for provider, value in series_identifiers
                    }
            shared_providers = {provider for provider, _ in comparable_identifiers} & {
                provider for provider, _ in saved_identifiers
            }
            if shared_providers:
                # A comparable catalog namespace can distinguish a different
                # item. Prefer any exact shared ID when providers disagree.
                if not any(identifier in saved_identifiers for identifier in comparable_identifiers):
                    continue
            else:
                # Disjoint namespaces cannot establish that the media differs.
                # Keep it private until a comparable ID or occurrence arrives.
                return False
            if media_type == saved_type == "episode" and (
                (season is not None and row["season_number"] is not None and season != row["season_number"])
                or (episode is not None and row["episode_number"] is not None and episode != row["episode_number"])
            ):
                continue
            matches_window = (
                timestamp is not None
                and start is not None
                and (
                    (start < timestamp + 86_400 and (end is None or timestamp <= end))
                    if coarse_day
                    else timestamp >= start and (not has_occurrence_evidence or end is None or timestamp <= end)
                )
            )
            if timestamp is None or start is None or matches_window:
                return False
        return True

    @staticmethod
    def _saved_media_type(value: object) -> str:
        media_type = str(value or "").strip().lower()
        return "series" if media_type == "show" else media_type

    @staticmethod
    def _catalog_identifiers(ids: object) -> set[tuple[str, str]]:
        pairs: Iterable[tuple[object, object]]
        if isinstance(ids, dict):
            pairs = ids.items()
        elif isinstance(ids, (list, tuple)):
            pairs = ((getattr(item, "provider", None), getattr(item, "value", None)) for item in ids)
        else:
            return set()
        return {
            (str(provider).strip().lower(), str(value).strip())
            for provider, value in pairs
            if provider and value and str(provider).strip().lower() in _CATALOG_PROVIDERS
        }

    def visible_activity(self, events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        """Project activity against one protection snapshot for the entire disclosure."""
        events = list(events)
        if not events:
            return []
        keys = {value for event in events if isinstance(value := event.get(ACTIVITY_SESSION_KEY), str)}
        try:
            with self.store.read_transaction() as connection:
                coverage = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
                pauses = [
                    self._pause(row)
                    for row in connection.execute(f"SELECT * FROM pauses AS pause WHERE {NONEMPTY_PAUSE_SQL}")
                ]
                active_schedules = [
                    dict(row) for row in connection.execute("SELECT * FROM pause_schedules WHERE active=1").fetchall()
                ]
                active_rules = connection.execute("SELECT * FROM exclusion_rules WHERE active=1").fetchall()
                exclusions = self._saved_exclusions(connection)
                decisions = {}
                for key in keys:
                    decision = connection.execute(
                        "SELECT decision FROM session_decisions WHERE identity_key=? "
                        "AND identity_confidence='confirmed'",
                        (key,),
                    ).fetchone()
                    if decision:
                        decisions[key] = decision["decision"]
            if coverage and coverage["value"] == "complete":
                return [
                    event
                    for event in events
                    if not self._is_viewing_activity(event)
                    or self._activity_visible(event, pauses, active_schedules, active_rules, exclusions, decisions)
                ]
            logger.debug("Incognito visible_activity hiding viewing rows because protection coverage is incomplete")
        except (
            IncognitoStoreError,
            OSError,
            sqlite3.Error,
            TypeError,
            ValueError,
            OverflowError,
            ZoneInfoNotFoundError,
        ) as exc:
            # Avoid leaking record contents through a diagnostic on this path.
            logger.debug("Incognito visible_activity fallback triggered (%s)", type(exc).__name__)
        return [event for event in events if not self._is_viewing_activity(event)]

    @staticmethod
    def _is_viewing_activity(event: dict[str, Any]) -> bool:
        if event.get("event"):
            return is_viewing_observation(event["event"])
        action = str(event.get("action") or "").lower().split(" (", 1)[0]
        return action not in {"rate", "rating", "collection", "unscrobble"}

    def _activity_visible(
        self,
        event: dict[str, Any],
        pauses: list[IncognitoPause],
        active_schedules: list[dict[str, Any]],
        active_rules: list[sqlite3.Row],
        exclusions: list[sqlite3.Row],
        decisions: dict[str, str],
    ) -> bool:
        payload = event.get("media_payload")
        details = payload if isinstance(payload, dict) else {}
        media = SimpleNamespace(
            ids=details.get("ids") or event.get("ids") or {},
            series_ids=details.get("series_ids") or event.get("series_ids") or details.get("show_ids") or {},
            ids_scope=details.get("ids_scope") or event.get("ids_scope") or "auto",
            media_type=details.get("media_type") or event.get("type") or "",
            season=details.get("season"),
            episode=details.get("episode"),
        )
        if active_rules:
            media_kind, item_pairs, series_pairs, season, episode = self._extract_media_rule_inputs(media)
            if (item_pairs or series_pairs) and self._match_exclusion_rule_rows(
                active_rules, media_kind, item_pairs, series_pairs, season, episode
            ) is not None:
                return False
        key = event.get(ACTIVITY_SESSION_KEY)
        if isinstance(key, str) and key in decisions:
            return decisions[key] == "allowed"
        if not pauses and not active_schedules and not exclusions:
            return True
        timestamp = event.get("timestamp")
        if isinstance(timestamp, str):
            try:
                # Retained dashboard rows with no offset record local wall time.
                value = timestamp.strip()
                timestamp = (
                    None
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)
                    else datetime.fromisoformat(normalize_iso_timestamp(value)).timestamp()
                )
            except (ValueError, OverflowError, OSError):
                timestamp = None
        timestamp = self._operation_timestamp(timestamp)
        if pauses and (timestamp is None or any(pause.active_at(timestamp) for pause in pauses)):
            return False
        if active_schedules and (
            timestamp is None
            or any(evaluate_schedule_window(sched, timestamp) is not None for sched in active_schedules)
        ):
            return False
        # Arrival after a private session ended cannot establish a distinct watch.
        return self._saved_media_allowed(media, timestamp, exclusions, has_occurrence_evidence=False)

    def activity_session_key(self, context: OperationContext) -> str | None:
        identity, _, _ = self._operation_identity(context)
        key, confidence = identity.key_and_confidence()
        if not key or confidence != "confirmed":
            return None
        try:
            with self.store.read_transaction() as connection:
                key, row = self._lookup_decision(connection, identity, key)
                if row is not None and self._unverified_reused_session_item(connection, identity, row):
                    return None
                return key
        except (IncognitoStoreError, OSError, sqlite3.Error):
            return None

    def log_disclosure(self) -> LogTimeFilter:
        """Build a log timestamp check from one snapshot of protection evidence."""
        try:
            with self.store.read_transaction() as connection:
                coverage = connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone()
                if not coverage or coverage["value"] != "complete":
                    return lambda _: False
                windows = []
                for row in connection.execute("SELECT * FROM pauses"):
                    start = float(row["started_at"])
                    end = self._pause_end(row)
                    if end is None or end > start:
                        windows.append((math.floor(start), math.ceil(end) if end is not None else math.inf))
                for row in connection.execute(
                    "SELECT started_at, ended_at, created_at, updated_at, reason_code FROM session_decisions "
                    "WHERE decision IN ('private', 'ambiguous')"
                ):
                    start = min(value for value in (row["started_at"], row["created_at"]) if value is not None)
                    if row["ended_at"] is None and row["reason_code"] in {
                        "pause_activated_during_session",
                        "ambiguous_session_during_pause",
                    }:
                        # The pause table covers the pause interval itself. Cap
                        # unclosed sessions swept later so dormant rows cannot
                        # blank out weeks of unrelated diagnostics.
                        end = min(float(row["updated_at"]), float(start) + _MAX_LOG_SESSION_SPAN_SECONDS)
                    else:
                        end = max(value for value in (row["ended_at"], row["updated_at"]) if value is not None)
                    # Derive a bounded range from the observed session. An open
                    # pause separately covers time for which its end is unknown.
                    windows.append((math.floor(start), math.floor(end) + 1))
                active_schedules = [
                    dict(row) for row in connection.execute("SELECT * FROM pause_schedules WHERE active=1").fetchall()
                ]
                for sched in active_schedules:
                    ZoneInfo(str(sched["timezone"]))
        except (
            IncognitoStoreError,
            OSError,
            sqlite3.Error,
            TypeError,
            ValueError,
            OverflowError,
            ZoneInfoNotFoundError,
        ):
            return lambda _: False
        if not windows and not active_schedules:
            return lambda _: True

        starts: list[int] = []
        ends: list[float] = []
        for start, end in sorted(windows):
            if ends and start <= ends[-1]:
                ends[-1] = max(ends[-1], end)
            else:
                starts.append(start)
                ends.append(end)

        def permits_time(value: str | None) -> bool:
            timestamp = self._operation_timestamp(value)
            if timestamp is None:
                return False
            index = bisect_right(starts, timestamp) - 1
            if index >= 0 and timestamp < ends[index]:
                return False
            if active_schedules and any(
                evaluate_schedule_window(sched, timestamp) is not None for sched in active_schedules
            ):
                return False
            return True

        return permits_time

    @staticmethod
    def _operation_key(context: OperationContext) -> str | None:
        """Give saved operations a stable hold key when source session IDs are absent."""
        identity = context.identity
        reference = identity.operation_id or identity.event_id
        record = identity.record
        if reference is None and record is None:
            return None
        media = context.media[0] if context.media else None
        media_ids = sorted((item.provider, item.value) for item in media.ids) if media else []
        record_facts = (
            (
                record.collection,
                record.namespace,
                record.key,
                context.timing.queued_at,
            )
            if record
            else None
        )
        material = json.dumps(
            (
                "operation",
                context.provenance.origin.value,
                context.source.service,
                reference,
                record_facts,
                media_ids,
            ),
            separators=(",", ":"),
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def decide_operation(self, context: OperationContext) -> IncognitoSessionDecision:
        """Persist the shared policy decision from source and occurrence facts."""
        identity, canonical_ids, media = self._operation_identity(context)
        source_key, confidence = identity.key_and_confidence()
        fallback_key = self._operation_key(context) if source_key is None else None
        started_at = self._operation_timestamp(context.timing.occurred_at)
        now = self._clock()
        if started_at is not None and started_at > now:
            # Use the early edge of the tolerance so a start close to the
            # end of a pause cannot be mistaken for a distinct rewatch.
            started_at = (
                started_at - _START_CLOCK_TOLERANCE_SECONDS
                if started_at - now <= _START_CLOCK_TOLERANCE_SECONDS
                else None
            )
        ended_at = None
        if (
            context.provenance.playback_ended
            and confidence in {"confirmed", "possible"}
            and identity.fields()["native_item_id"] is not None
        ):
            # Receipt bounds a stop without becoming source watch time.
            ended_at = now
        media_type = media.media_type if media else None
        if media_type == "show":
            media_type = "series"
        return self.decide_viewing(
            identity,
            owner_id=self._owner_for_context(context),
            started_at=started_at,
            ended_at=ended_at,
            media_type=media_type,
            canonical_ids=canonical_ids,
            season_number=media.season if media else None,
            episode_number=media.episode if media else None,
            source_event_ids=(context.identity.event_id,) if context.identity.event_id else (),
            identity_key_override=fallback_key,
            explicit_start=context.provenance.explicit_playback_start,
            explicit_end=self._operation_timestamp(context.provenance.explicit_playback_end),
            observed_start=(
                media if context.provenance.observed_playback_start and source_key and identity.native_item_id else None
            ),
        )
